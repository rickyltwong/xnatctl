"""Experiment label normalization service.

Recomputes each experiment's label in a project to the standardized
``{SUBJECT_LABEL}_{VISIT:02d}_SE{SESSION:02d}_{MODALITY}`` convention and
either previews or applies the renames. Backs ``xnatctl session
normalize-labels``.

Ported from the standalone ``scripts/apply_label_fixes.py`` maintenance
script, which combined this with a subject-rename pass. That pass is not
ported: it duplicated ``xnatctl subject rename`` (patterns-file/mapping/
regex renames, including merge-on-collision), which already covers it. The
experiment-label computation here -- grouping by subject and modality,
ordering by session date/time, and deriving the modality code from
``xsiType`` -- was the script's only capability with no CLI equivalent.

One behavioral change from the script: it only computed a subject's
experiment labels once that subject's *effective* (post-rename) label
already carried the project's ``{project}_`` prefix, because it ran the
subject-rename pass and this pass together and needed to skip subjects the
first pass had not gotten to yet. Run standalone, that gate would silently
skip every subject in a project that does not happen to use a
``{project}_`` naming convention, which is not a general property of XNAT
subject labels. It is dropped here; run ``subject rename`` first if a
project's subjects still need normalizing.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, time
from typing import Any

from xnatctl.core.exceptions import InvalidIdentifierError, SessionExpiredError
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.core.validation import quote_path_segment, validate_xnat_label

from .base import BaseService
from .experiment_history import UnconfirmedChangeError, change_and_confirm
from .hierarchy import HierarchyService

logger = logging.getLogger(__name__)

RENAME_WORKFLOW_APPEAR_SECONDS = 120.0
RENAME_TIMEOUT_SECONDS = 4 * 60 * 60.0
# The action XNAT gives the workflow of a label change.
RENAME_ACTION = "Renamed"
RENAME_POLL_INTERVAL_SECONDS = 30.0


XSI_MODALITY_MAP: dict[str, str] = {
    "xnat:mrsessiondata": "MR",
    "xnat:petsessiondata": "PET",
    "xnat:ctsessiondata": "CT",
    "xnat:crsessiondata": "CR",
    "xnat:dxsessiondata": "DX",
    "xnat:dx3dsessiondata": "DX3D",
    "xnat:mgsessiondata": "MG",
    "xnat:nmsessiondata": "NM",
    "xnat:ussessiondata": "US",
    "xnat:megsessiondata": "MEG",
    "xnat:eegsessiondata": "EEG",
}

_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d")
_TIME_FORMATS = ("%H:%M:%S", "%H:%M")
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y/%m/%d %H:%M:%S",
)

_EXPERIMENT_COLUMNS = "ID,label,subject_label,xsiType,date,time,insert_date,insert_time"


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_date(value: str) -> date | None:
    if not value:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    dt = _parse_datetime(value)
    return dt.date() if dt else None


def _parse_time(value: str) -> time | None:
    if not value:
        return None
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    dt = _parse_datetime(value)
    return dt.time() if dt else None


def _modality_from_xsi(xsi_type: str) -> str | None:
    return XSI_MODALITY_MAP.get((xsi_type or "").strip().lower())


def build_experiment_label(
    subject_label: str, visit_index: int, session_index: int, modality: str
) -> str:
    """Build the standardized target label for one experiment."""
    return f"{subject_label}_{visit_index:02d}_SE{session_index:02d}_{modality}"


class SessionLabelService(BaseService):
    """Compute and apply standardized experiment-label renames for a project."""

    def plan_label_normalization(
        self,
        project: str,
        *,
        subjects: Sequence[str] | None = None,
        subject_pattern: str | None = None,
        modalities: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Compute the experiment-label rename plan for a project.

        Pure read: issues no writes. ``apply_label_normalization`` executes
        exactly the plan this returns, so there is a single code path
        computing renames for both a dry run and a real one -- they cannot
        diverge because dry-run IS this call, with the write step skipped.

        Per subject, experiments are grouped by modality, then ordered by
        session date (assigning ``VISIT``) and, within a date, by
        time-of-day -- falling back to ``insert_date``/``insert_time`` when
        the session has no time of its own -- to break ties and assign
        ``SESSION``. Two same-day experiments in one modality with no
        time-of-day information at all cannot be ordered and are both
        skipped rather than assigned an arbitrary order.

        Args:
            project: Project ID.
            subjects: Optional subject-label allowlist. Default: every
                subject in the project.
            subject_pattern: Optional regex a subject label must match
                (checked in addition to *subjects*, not instead of it).
            modalities: Optional modality-code allowlist (e.g. ``["MR"]``).
                Default: every modality in :data:`XSI_MODALITY_MAP`.

        Returns:
            Dict with:

            - ``"renames"``: list of ``{"id", "subject", "old_label",
              "new_label"}`` rows to apply -- already filtered of no-ops,
              genuine label collisions, and same-target collisions, and
              ordered so a rename that vacates a label runs before the
              rename that takes it.
            - ``"skipped"``: list of ``{"id", "label", "reason"}`` rows
              explaining why an experiment was left alone.
        """
        modality_filter = (
            {m.upper() for m in modalities} if modalities else set(XSI_MODALITY_MAP.values())
        )
        subject_re = re.compile(subject_pattern) if subject_pattern else None
        wanted = set(subjects) if subjects else None

        path = HierarchyService.build_experiment_collection_path(project)
        rows = HierarchyService.extract_rows_strict(
            self.client.get_json(path, params={"columns": _EXPERIMENT_COLUMNS}),
            f"listing experiments for project {project!r}",
        )

        label_counts = Counter(str(row.get("label") or "") for row in rows)
        all_labels = {label for label in label_counts if label}
        contested_labels = {label for label, count in label_counts.items() if label and count > 1}

        by_subject: dict[str, list[dict[str, Any]]] = {}
        skipped: list[dict[str, Any]] = []
        for row in rows:
            subject_label = row.get("subject_label")
            if not isinstance(subject_label, str) or not subject_label:
                skipped.append(
                    {
                        "id": str(row.get("ID") or ""),
                        "label": str(row.get("label") or ""),
                        "reason": "row missing subject_label",
                    }
                )
                continue
            if wanted and subject_label not in wanted:
                continue
            if subject_re and not subject_re.search(subject_label):
                continue
            by_subject.setdefault(subject_label, []).append(row)

        seen_targets: dict[str, str] = {}
        tentative: list[dict[str, Any]] = []
        for subject_label in sorted(by_subject):
            self._plan_subject(
                subject_label,
                by_subject[subject_label],
                modality_filter=modality_filter,
                seen_targets=seen_targets,
                tentative=tentative,
                skipped=skipped,
            )

        renames = self._resolve_collisions(tentative, all_labels, contested_labels, skipped)
        return {"renames": renames, "skipped": skipped}

    def _plan_subject(
        self,
        subject_label: str,
        experiments: list[dict[str, Any]],
        *,
        modality_filter: set[str],
        seen_targets: dict[str, str],
        tentative: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> None:
        by_modality_date: dict[str, dict[date, list[dict[str, Any]]]] = {}
        for exp in experiments:
            exp_id = str(exp.get("ID") or "")
            exp_label = str(exp.get("label") or "")
            modality = _modality_from_xsi(exp.get("xsiType", ""))

            if not exp_id:
                skipped.append({"id": "", "label": exp_label, "reason": "missing experiment ID"})
                continue
            if not modality:
                skipped.append(
                    {"id": exp_id, "label": exp_label, "reason": "unknown modality from xsiType"}
                )
                continue
            if modality not in modality_filter:
                skipped.append(
                    {
                        "id": exp_id,
                        "label": exp_label,
                        "reason": f"modality {modality} not in filter",
                    }
                )
                continue

            session_date = _parse_date(str(exp.get("date", "")))
            if not session_date:
                skipped.append({"id": exp_id, "label": exp_label, "reason": "missing session date"})
                continue

            session_time = _parse_time(str(exp.get("time", "")))
            insert_dt = _parse_datetime(str(exp.get("insert_date", "")))
            if not insert_dt:
                insert_date = _parse_date(str(exp.get("insert_date", "")))
                insert_time = _parse_time(str(exp.get("insert_time", "")))
                if insert_date and insert_time:
                    insert_dt = datetime.combine(insert_date, insert_time)

            order_time = session_time or (insert_dt.time() if insert_dt else None)
            by_modality_date.setdefault(modality, {}).setdefault(session_date, []).append(
                {
                    "id": exp_id,
                    "label": exp_label,
                    "modality": modality,
                    "order_time": order_time,
                    "insert_dt": insert_dt,
                }
            )

        for modality in sorted(by_modality_date):
            by_date = by_modality_date[modality]
            for visit_idx, session_date in enumerate(sorted(by_date), start=1):
                self._plan_visit(
                    subject_label,
                    by_date[session_date],
                    visit_idx=visit_idx,
                    seen_targets=seen_targets,
                    tentative=tentative,
                    skipped=skipped,
                )

    def _plan_visit(
        self,
        subject_label: str,
        group: list[dict[str, Any]],
        *,
        visit_idx: int,
        seen_targets: dict[str, str],
        tentative: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> None:
        if len(group) > 1 and any(g["order_time"] is None for g in group):
            for g in group:
                skipped.append(
                    {
                        "id": g["id"],
                        "label": g["label"],
                        "reason": "missing time for same-day experiments; cannot assign SE order",
                    }
                )
            return

        group_sorted = sorted(
            group,
            key=lambda g: (
                g["order_time"] or time.min,
                g["insert_dt"] or datetime.min,
                g["label"],
                g["id"],
            ),
        )

        for session_idx, g in enumerate(group_sorted, start=1):
            target = build_experiment_label(subject_label, visit_idx, session_idx, g["modality"])
            if target == g["label"]:
                continue

            try:
                validate_xnat_label(target, "experiment label")
            except InvalidIdentifierError as e:
                skipped.append(
                    {"id": g["id"], "label": g["label"], "reason": f"invalid target label: {e}"}
                )
                continue

            prior = seen_targets.get(target)
            if prior and prior != g["id"]:
                skipped.append(
                    {
                        "id": g["id"],
                        "label": g["label"],
                        "reason": f"target label conflict: {target}",
                    }
                )
                continue

            seen_targets[target] = g["id"]
            tentative.append(
                {
                    "id": g["id"],
                    "subject": subject_label,
                    "old_label": g["label"],
                    "new_label": target,
                }
            )

    @staticmethod
    def _resolve_collisions(
        tentative: list[dict[str, Any]],
        existing_labels: set[str],
        contested_labels: set[str],
        skipped: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        by_old = {item["old_label"]: item for item in tentative if item["old_label"]}
        ordered: list[dict[str, Any]] = []
        state: dict[str, bool] = {}

        def refuse(item: dict[str, Any], reason: str) -> None:
            state[str(item["id"])] = False
            skipped.append({"id": str(item["id"]), "label": item["old_label"], "reason": reason})

        def accept(item: dict[str, Any]) -> None:
            state[str(item["id"])] = True
            ordered.append(item)

        def blocker_of(item: dict[str, Any]) -> dict[str, Any] | None:
            blocker = by_old.get(item["new_label"])
            if blocker is not None and str(blocker["id"]) == str(item["id"]):
                return None
            return blocker

        for root in tentative:
            if str(root["id"]) in state:
                continue
            stack = [root]
            on_stack = {str(root["id"])}
            while stack:
                item = stack[-1]
                exp_id = str(item["id"])
                if exp_id in state:
                    stack.pop()
                    on_stack.discard(exp_id)
                    continue
                target = item["new_label"]
                if target not in existing_labels:
                    accept(item)
                    continue
                if target in contested_labels:
                    refuse(item, f"target label exists: {target} (held by multiple experiments)")
                    continue
                blocker = blocker_of(item)
                if blocker is None:
                    refuse(item, f"target label exists: {target}")
                    continue
                blocker_id = str(blocker["id"])
                if blocker_id in state:
                    if state[blocker_id]:
                        accept(item)
                    else:
                        refuse(item, f"target label exists: {target}")
                    continue
                if blocker_id in on_stack:
                    refuse(item, f"target label exists: {target} (rename cycle)")
                    continue
                stack.append(blocker)
                on_stack.add(blocker_id)
        return ordered

    def apply_label_normalization(
        self,
        plan: dict[str, Any],
        *,
        rename_timeout: float = RENAME_TIMEOUT_SECONDS,
        poll_interval: float = RENAME_POLL_INTERVAL_SECONDS,
    ) -> dict[str, Any]:
        """Execute a rename plan produced by :meth:`plan_label_normalization`.

        Renames are applied one experiment at a time IN PLAN ORDER -- the
        plan places a label-vacating rename before the rename that reuses
        that label, so reordering would reintroduce the collision the
        planner resolved. Each rename is confirmed by its server-side
        workflow, not by the HTTP reply (see :meth:`_rename_experiment`),
        and the next rename does not start until the previous one has
        finished moving the archive. A failure on one does not stop the
        rest -- it is collected in ``"failed"`` instead, the same per-item
        isolation the ported script used. A session expiry aborts the whole
        run rather than being counted as a per-item failure, since XNAT
        would otherwise reject every remaining rename in a way
        indistinguishable from a real per-experiment error.

        A rename that cannot be confirmed finished within ``rename_timeout``
        also stops the run: XNAT may yet finish it, and a later rename in
        the plan may reuse the label it is vacating. The renames after it
        are returned as not started.

        Args:
            plan: The dict returned by :meth:`plan_label_normalization`.
                Only its ``"renames"`` key is used.
            rename_timeout: Seconds one rename gets, from its request to
                its workflow's terminal status.
            poll_interval: Seconds between workflow status polls.

        Returns:
            Dict with ``"renamed"`` (count successfully applied), and three
            lists of ``{"id", "old_label", "new_label"}`` rows:
            ``"failed"`` (renames that raised, each with an ``"error"``),
            ``"unconfirmed"`` (at most one, the rename that stopped the
            run, with an ``"error"``) and ``"not_started"``.
        """
        renames = plan["renames"]
        renamed = 0
        failed: list[dict[str, Any]] = []
        unconfirmed: list[dict[str, Any]] = []
        not_started: list[dict[str, Any]] = []
        for index, item in enumerate(renames):
            try:
                self._rename_experiment(
                    item["id"],
                    item["new_label"],
                    rename_timeout=rename_timeout,
                    poll_interval=poll_interval,
                )
                renamed += 1
            except SessionExpiredError:
                raise
            except UnconfirmedChangeError as exc:
                unconfirmed.append(_result_row(item, str(exc)))
                not_started = [_result_row(rest) for rest in renames[index + 1 :]]
                break
            except Exception as exc:
                logger.exception("Experiment rename failed", extra={FILE_ONLY_ATTR: True})
                failed.append(_result_row(item, str(exc)))
        return {
            "renamed": renamed,
            "failed": failed,
            "unconfirmed": unconfirmed,
            "not_started": not_started,
        }

    def _rename_experiment(
        self,
        exp_id: str,
        new_label: str,
        *,
        rename_timeout: float,
        poll_interval: float,
    ) -> None:
        path = f"/data/experiments/{quote_path_segment(exp_id)}"
        change_and_confirm(
            self.client,
            exp_id,
            lambda reason, read_timeout: self.client.put(
                path,
                params={"label": new_label, "event_reason": reason},
                timeout=read_timeout,
                max_retries=0,
            ),
            operation="rename",
            what=f"rename of {exp_id} -> {new_label}",
            action=RENAME_ACTION,
            timeout=rename_timeout,
            appear=RENAME_WORKFLOW_APPEAR_SECONDS,
            poll=poll_interval,
        )


def _result_row(item: dict[str, Any], error: str | None = None) -> dict[str, Any]:
    row = {"id": item["id"], "old_label": item["old_label"], "new_label": item["new_label"]}
    if error is not None:
        row["error"] = error
    return row
