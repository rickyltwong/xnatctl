"""Subject service for XNAT subject operations."""

from __future__ import annotations

import builtins
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from xnatctl.core.exceptions import (
    InputValidationError,
    InvalidIdentifierError,
    OperationError,
    ResourceNotFoundError,
    XNATCtlError,
)
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.core.validation import quote_path_segment, validate_xnat_label
from xnatctl.models.subject import Subject

from .experiment_history import (
    UnconfirmedChangeError,
    change_and_confirm,
    unconfirmed_earlier_changes,
)
from .hierarchy import HierarchyService
from .subjects_sharing import _SubjectSharingMixin

logger = logging.getLogger(__name__)

_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]+")

SUBJECT_CHANGE_APPEAR_SECONDS = 120.0
SUBJECT_CHANGE_TIMEOUT_SECONDS = 4 * 60 * 60.0
SUBJECT_CHANGE_POLL_SECONDS = 30.0
SUBJECT_CHANGE_ACTION = "Modified subject"
# The workflow XNAT runs after an image session's subject change when the
# site setting rerunProjectAnonOnRename is on. XNAT records it only when it
# ends.
ANONYMIZATION_AFTER_SUBJECT_CHANGE = "Anonymization post subject change"


def _validate_field_name(name: str) -> str:
    if not name or not _FIELD_NAME_RE.fullmatch(name):
        raise InputValidationError(
            "custom variable name must be a non-empty string of letters, digits, '.', '_' or '-'",
            field="name",
            value=name,
        )
    return name


class SubjectService(_SubjectSharingMixin):
    """Service for XNAT subject operations."""

    def list(
        self,
        project: str | None = None,
        limit: int | None = None,
        columns: builtins.list[str] | None = None,
    ) -> builtins.list[Subject]:
        """List subjects.

        Args:
            project: Filter by project ID
            limit: Maximum number of results
            columns: Specific columns to retrieve

        Returns:
            List of Subject objects
        """
        if project is not None:
            path = f"/data/projects/{quote_path_segment(project)}/subjects"
        else:
            path = "/data/subjects"

        params: dict[str, Any] = {"format": "json"}
        if columns:
            params["columns"] = ",".join(columns)
        if limit is not None:
            params["limit"] = str(limit)

        data = self._get(path, params=params)
        results = HierarchyService.extract_rows(data)

        if limit is not None:
            results = results[:limit]

        return [Subject(**r) for r in results]

    def get(
        self,
        subject_id: str,
        project: str | None = None,
    ) -> Subject:
        """Get subject details.

        Args:
            subject_id: Subject ID or label
            project: Project ID (required if using label)

        Returns:
            Subject object

        Raises:
            ResourceNotFoundError: If subject not found
        """
        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}"

        params = {"format": "json"}

        try:
            data = self._get(path, params=params)
        except ResourceNotFoundError as e:
            raise ResourceNotFoundError("subject", subject_id) from e

        item = HierarchyService.extract_first_item(data) if isinstance(data, dict) else None
        if item is not None:
            fields, _meta = item
            return Subject.model_validate(fields)

        results = HierarchyService.extract_rows(data)
        if results:
            return Subject.model_validate(results[0])
        raise ResourceNotFoundError("subject", subject_id)

    def create(
        self,
        project: str,
        label: str,
        group: str | None = None,
        gender: str | None = None,
        yob: int | None = None,
    ) -> Subject:
        """Create a new subject.

        Args:
            project: Project ID
            label: Subject label
            group: Subject group
            gender: Gender (male, female, other, unknown)
            yob: Year of birth

        Returns:
            Created Subject object
        """
        path = f"/data/projects/{quote_path_segment(project)}/subjects/{quote_path_segment(label)}"
        params: dict[str, Any] = {}

        if group:
            params["group"] = group
        if gender:
            params["gender"] = gender
        if yob:
            params["yob"] = str(yob)

        self._put(path, params=params)
        return self.get(label, project=project)

    def delete(
        self,
        subject_id: str,
        project: str | None = None,
        remove_files: bool = False,
        force: bool = False,
    ) -> bool:
        """Delete a subject.

        By default, refuses to delete a subject that still has experiments
        attached (XNAT would cascade-delete the experiments). Pass
        ``force=True`` to override this safety check — but only do so after
        explicitly reassigning or archiving the experiments yourself.

        Args:
            subject_id: Subject ID or label.
            project: Project ID (required when using a label).
            remove_files: Also remove files from filesystem.
            force: Skip the "subject has experiments" safety check. Use with
                extreme caution; cascade-deletes all attached experiments.

        Returns:
            True if successful.

        Raises:
            RuntimeError: If the subject has attached experiments and
                ``force=False``.
        """
        if not force and project:
            try:
                sessions = self.get_sessions(subject_id, project=project)
            except ResourceNotFoundError:
                sessions = []
            if sessions:
                raise RuntimeError(
                    f"Refusing to delete subject '{subject_id}' in project "
                    f"'{project}': {len(sessions)} experiment(s) still attached "
                    f"(IDs: {[e.get('ID') for e in sessions]}). "
                    "Reassign or archive experiments first, or pass force=True "
                    "to cascade-delete them."
                )

        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}"

        params: dict[str, Any] = {}
        if remove_files:
            params["removeFiles"] = "true"

        return self._delete(path, params=params)

    def rename(
        self,
        subject_id: str,
        new_label: str,
        project: str | None = None,
    ) -> Subject:
        """Rename a subject.

        Args:
            subject_id: Current subject ID or label
            new_label: New label
            project: Project ID

        Returns:
            Updated Subject object
        """
        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}"

        params = {"label": new_label}
        self._put(path, params=params)

        return self.get(new_label, project=project)

    def rename_run(self, project: str, *, dry_run: bool = False) -> SubjectRenameRun:
        """Start a :class:`SubjectRenameRun` over the project's subjects as XNAT lists them now.

        :meth:`rename_batch` and :meth:`rename_pattern` run one; use this
        directly to apply your own pairs, or to read what a run did before
        it raised.
        """
        labels = (row.get("label") for row in self.list_rows(project))
        # dict.fromkeys drops a repeated label and keeps XNAT's order.
        unique = dict.fromkeys(label for label in labels if isinstance(label, str) and label)
        return SubjectRenameRun(
            service=self, project=project, subject_labels=tuple(unique), dry_run=dry_run
        )

    def rename_batch(
        self,
        project: str,
        mapping: Mapping[str, str],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Rename subjects by a mapping, as ``subject rename --mapping`` does.

        A new label that another subject already has merges the subject into
        that one. :class:`SubjectRenameRun` says what is skipped, what fails
        and when the run stops. To keep the record of a run that raises, use
        :meth:`rename_run` and read the run.

        Args:
            project: Project ID
            mapping: Old label -> new label, applied in order. Keys are
                subject labels; an accession ID is skipped as not found.
            dry_run: Preview changes without applying

        Returns:
            A dict with five keys. ``renamed`` and ``merged`` are lists of
            ``{"from", "to"}`` dicts. ``skipped`` is a list of
            ``{"label", "reason"}`` dicts. ``errors`` is a list of
            ``{"label", "error"}`` dicts, one per merge that failed.
            ``dry_run`` is the argument of the same name.

        Raises:
            UnconfirmedChangeError: A merge could not be confirmed finished.
            XNATCtlError: XNAT refused a relabel; the run ends there.
        """
        run = self.rename_run(project, dry_run=dry_run)
        for label, target in mapping.items():
            run.apply(label, target)
        return run.summary()

    def rename_pattern(
        self,
        project: str,
        match_pattern: str,
        to_template: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Rename subjects whose whole label matches a pattern, as ``subject rename --pattern`` does.

        A new label that another subject already has merges the subject into
        that one. :class:`SubjectRenameRun` says what is skipped, what fails
        and when the run stops.

        Args:
            project: Project ID
            match_pattern: Regex that must match the whole label
            to_template: New label; ``{1}``, ``{2}``... are the capture groups
                and ``{project}`` is the project ID
            dry_run: Preview changes without applying

        Returns:
            The same dict as :meth:`rename_batch`.

        Raises:
            InputValidationError: ``match_pattern`` is not a valid regex.
            UnconfirmedChangeError: A merge could not be confirmed finished.
            XNATCtlError: XNAT refused a relabel; the run ends there.
        """
        try:
            pattern = re.compile(match_pattern)
        except re.error as e:
            raise InputValidationError(f"Invalid regex pattern: {e}") from e

        run = self.rename_run(project, dry_run=dry_run)
        for label, target, _ in plan_pattern_renames(
            run.subject_labels, [(pattern, to_template, None)], project
        ):
            run.apply(label, target)
        return run.summary()

    def get_sessions(
        self,
        subject_id: str,
        project: str | None = None,
    ) -> builtins.list[dict[str, Any]]:
        """Get sessions for a subject.

        Args:
            subject_id: Subject ID
            project: Project ID

        Returns:
            List of session data dicts
        """
        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}/experiments"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}/experiments"

        params = {"format": "json"}
        data = self._get(path, params=params)
        return HierarchyService.extract_rows(data)

    def merge_subjects(
        self,
        project: str,
        source_label: str,
        target_label: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Merge source subject into target subject.

        This moves all experiments/sessions from the source subject to the
        target subject, then deletes the empty source subject. It first
        checks that XNAT shows every move an earlier merge made off the
        source finished (see :meth:`_check_earlier_moves`), and changes
        nothing if not.

        Use this when renaming would result in a duplicate - the experiments
        are consolidated under the target subject.

        Args:
            project: Project ID
            source_label: Source subject label (will be deleted)
            target_label: Target subject label (will receive experiments)
            dry_run: Preview changes without applying

        Returns:
            Summary dict with:
            - experiments_moved: number of experiments moved
            - source_deleted: whether source was deleted
            - experiments: list of moved experiment IDs

        Raises:
            ResourceNotFoundError: If source or target not found
            UnconfirmedChangeError: If a subject change, or the
                anonymization it started, is not confirmed finished within
                about 4 hours. The source subject is kept, and XNAT may
                still be working on the experiment.
            OperationError: If a subject change or its anonymization
                failed, or XNAT does not show that an earlier merge's move
                off the source finished. The source subject is kept.
        """
        source = self.get(source_label, project=project)
        target = self.get(target_label, project=project)

        experiments = self.get_sessions(source_label, project=project)

        result: dict[str, Any] = {
            "source": source_label,
            "target": target_label,
            "experiments_moved": 0,
            "source_deleted": False,
            "experiments": [],
            "dry_run": dry_run,
        }

        if dry_run:
            result["experiments_moved"] = len(experiments)
            result["experiments"] = [e.get("ID") for e in experiments]
            result["source_deleted"] = True
            return result

        target_id = target.id
        if not target_id:
            raise InputValidationError(
                f"Could not resolve internal subject ID for target '{target_label}'. "
                "Refusing to merge without a resolved target subject ID."
            )
        source_id = source.id
        if not source_id:
            raise InputValidationError(
                f"Could not resolve internal subject ID for source '{source_label}'. "
                "Refusing to merge without a resolved source subject ID."
            )
        self._check_earlier_moves(project, source_label, source_id, target_label)
        for exp in experiments:
            exp_id = exp.get("ID")
            if not exp_id:
                continue

            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(target_id)}"
                f"/experiments/{quote_path_segment(exp_id)}"
            )
            self._move_experiment(exp_id, path, source_id)

            verify = self._get(
                f"/data/experiments/{quote_path_segment(exp_id)}", params={"format": "json"}
            )
            item = HierarchyService.extract_first_item(verify) if isinstance(verify, dict) else None
            if item is None:
                raise RuntimeError(
                    f"Reassignment of experiment '{exp_id}' could not be verified: "
                    "experiment not returned by GET. Aborting merge before source delete."
                )
            fields, _meta = item
            actual_subject = fields.get("subject_ID")
            if actual_subject != target_id:
                raise RuntimeError(
                    f"Reassignment of experiment '{exp_id}' did not take effect: "
                    f"subject_ID is '{actual_subject}', expected '{target_id}'. "
                    "Aborting merge before source delete to prevent data loss."
                )

            result["experiments"].append(exp_id)
            result["experiments_moved"] += 1

        remaining = self.get_sessions(source_label, project=project)
        if remaining:
            raise RuntimeError(
                f"Merge of '{source_label}' -> '{target_label}' left "
                f"{len(remaining)} experiment(s) still attached to source "
                f"(IDs: {[e.get('ID') for e in remaining]}). "
                "Refusing to delete source subject to prevent data loss."
            )

        self.delete(source_label, project=project)
        result["source_deleted"] = True

        return result

    def _check_earlier_moves(
        self,
        project: str,
        source_label: str,
        source_id: str,
        target_label: str,
    ) -> None:
        """Refuse to merge unless XNAT shows the earlier moves off the source finished.

        A merge that stops after moving sessions keeps the source, and a
        later run, maybe from a new process, can find it empty. Each move's
        event reason names the subject it moved the session off, so the
        target's sessions show which an earlier run moved off this source.
        Each of those moves must show finished in its session's history,
        with the anonymization XNAT re-runs after it: whether its reply was
        lost is not recorded, so where XNAT re-runs none, nothing shows the
        move finished. This runs before the merge moves anything, so a check
        that fails leaves the source as it was; a session this run moved
        would face the same check in the next run.

        Raises:
            OperationError: Naming each earlier move XNAT does not show
                finished, and each listing or history that could not be
                read.
        """
        path = (
            f"/data/projects/{quote_path_segment(project)}"
            f"/subjects/{quote_path_segment(target_label)}/experiments"
        )
        problems: builtins.list[str] = []
        try:
            sessions = HierarchyService.extract_rows_strict(
                self._get(path, params={"format": "json"}), f"listing '{target_label}' sessions"
            )
        except (XNATCtlError, ValueError) as exc:
            sessions = []
            problems.append(f"the sessions of '{target_label}' could not be listed ({exc})")
        for exp in sessions:
            exp_id = exp.get("ID")
            if not exp_id:
                problems.append(f"a session of '{target_label}' is listed without an ID")
                continue
            try:
                problems += unconfirmed_earlier_changes(
                    self.client,
                    exp_id,
                    operation="merge",
                    detail=f"from {source_id}",
                    action=SUBJECT_CHANGE_ACTION,
                    follow_up=ANONYMIZATION_AFTER_SUBJECT_CHANGE,
                )
            except (XNATCtlError, ValueError) as exc:
                problems.append(f"{exp_id}: its history could not be read ({exc})")
        if problems:
            raise OperationError(
                "merge",
                f"kept the source subject '{source_label}': XNAT does not show that an "
                f"earlier move of its sessions into '{target_label}' finished: "
                + "; ".join(problems),
            )

    def _move_experiment(self, exp_id: str, path: str, source_id: str) -> None:
        """Send one experiment's subject change, and confirm it from history.

        XNAT can hold the request open while it re-runs the project's
        anonymization over the session, which can take most of an hour, and
        can answer 200 even when that anonymization failed. So the change
        is not resent after a timeout or server error, and this returns
        only after the experiment's history shows the subject change, and
        any anonymization it started, complete. XNAT records that
        anonymization only when it ends, and decides whether to run it
        during the request, so after a reply that was lost it must show
        complete too: where XNAT does not run it (an experiment that is not
        an image session, or the site setting that turns it on is off), a
        lost reply is never confirmed. The change's event reason names the
        source subject, for :meth:`_check_earlier_moves` in a later run.

        Raises:
            UnconfirmedChangeError: If the change, or the anonymization it
                started, is not confirmed finished in time. XNAT may still
                be working on the experiment.
            OperationError: If either ended in a failure.
        """
        change_and_confirm(
            self.client,
            exp_id,
            lambda reason, read_timeout: self.client.put(
                path,
                params={
                    "format": "json",
                    "event_type": "WEB_FORM",
                    "event_action": SUBJECT_CHANGE_ACTION,
                    "event_reason": reason,
                },
                timeout=read_timeout,
                max_retries=0,
            ),
            operation="merge",
            what=f"subject change of {exp_id}",
            action=SUBJECT_CHANGE_ACTION,
            timeout=SUBJECT_CHANGE_TIMEOUT_SECONDS,
            appear=SUBJECT_CHANGE_APPEAR_SECONDS,
            poll=SUBJECT_CHANGE_POLL_SECONDS,
            follow_up=ANONYMIZATION_AFTER_SUBJECT_CHANGE,
            detail=f"from {source_id}",
        )

    def list_rows(
        self, project: str | None, columns: str | None = None
    ) -> builtins.list[dict[str, Any]]:
        """Return raw subject rows for a project."""
        path = HierarchyService.build_subject_collection_path(project)
        if columns:
            data = self.client.get_json(path, params={"columns": columns})
        else:
            data = self.client.get_json(path)
        return HierarchyService.extract_rows(data)

    def experiment_rows(self, project: str | None, subject: str) -> builtins.list[dict[str, Any]]:
        """Return raw experiment rows for a subject."""
        path = HierarchyService.build_experiment_collection_path(project, subject)
        return HierarchyService.extract_rows(self.client.get_json(path))

    def delete_raw(self, project: str, subject_id: str) -> httpx.Response:
        """DELETE a subject and return the raw response for status inspection."""
        return self.client.delete(
            f"/data/projects/{quote_path_segment(project)}"
            f"/subjects/{quote_path_segment(subject_id)}"
        )

    def rename_raw(self, project: str, label: str, new_label: str) -> httpx.Response:
        """PUT a new label on a subject and return the raw response.

        ``new_label`` is validated by the caller (see
        :meth:`SubjectRenameRun.apply`) before it reaches here -- it is
        CLI/patterns-file-derived text (regex substitution, template
        expansion), not a value XNAT has already round-tripped.
        """
        return self.client.put(
            f"/data/projects/{quote_path_segment(project)}/subjects/{quote_path_segment(label)}",
            params={"label": new_label},
        )

    def list_vars(
        self, subject_id: str, project: str | None = None
    ) -> builtins.list[dict[str, str]]:
        """List a subject's custom variables.

        Args:
            subject_id: Subject ID or label (project required for a label).
            project: Project ID (required when ``subject_id`` is a label).

        Returns:
            One dict per variable, each shaped ``{"name": ..., "value": ...}``.
        """
        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}"

        try:
            data = self._get(path, params={"format": "json"})
        except ResourceNotFoundError as e:
            raise ResourceNotFoundError("subject", subject_id) from e
        children = HierarchyService.extract_item_children(data, "fields/field")
        return [
            {
                "name": HierarchyService.stringify_field(c.get("name")),
                "value": HierarchyService.stringify_field(c.get("field")),
            }
            for c in children
        ]

    def set_vars(
        self,
        subject_id: str,
        fields: dict[str, str],
        project: str | None = None,
    ) -> httpx.Response:
        """Set one or more custom variables on a subject in a single request.

        Each name is validated against a plain-identifier shape before
        building the request -- see :func:`_validate_field_name`.

        Args:
            subject_id: Subject ID or label (project required for a label).
            fields: Mapping of variable name -> value; creates a variable
                that doesn't exist yet, overwrites one that does.
            project: Project ID (required when ``subject_id`` is a label).

        Returns:
            The raw PUT response.

        Raises:
            InputValidationError: A field name is empty or contains a
                character (``[``, ``]``, ``=``, ``/``, ...) outside the
                allowed identifier shape.
            ResourceNotFoundError: ``subject_id`` does not exist.
        """
        if project is not None:
            path = (
                f"/data/projects/{quote_path_segment(project)}"
                f"/subjects/{quote_path_segment(subject_id)}"
            )
        else:
            path = f"/data/subjects/{quote_path_segment(subject_id)}"

        params = {
            f"xnat:subjectData/fields/field[name={_validate_field_name(name)}]/field": value
            for name, value in fields.items()
        }

        # Existence preflight. Verified live against XNAT 1.9.2.1, this PUT for
        # a nonexistent subject_id answers 201 and creates an empty subject, so
        # reject a typo with get()'s clean 404 before any write. It narrows the
        # window rather than closing it: a subject deleted between this GET and
        # the PUT is still recreated empty. The except below does not guard that
        # race (it ends in a 201); it handles a missing project, which does 404.
        self.get(subject_id, project=project)

        try:
            return self.client.put(path, params=params)
        except ResourceNotFoundError as e:
            raise ResourceNotFoundError("subject", subject_id) from e


RenameRule = tuple[re.Pattern[str], str, str | None]
"""A compiled pattern, its target template and an optional description."""


def _apply_rename_template(template: str, project: str, groups: tuple[str | None, ...]) -> str:
    """Fill ``{project}`` and the ``{1}``, ``{2}``... capture groups of a rename template."""
    target = template.replace("{project}", project)
    for i, group in enumerate(groups, start=1):
        target = target.replace(f"{{{i}}}", group or "")
    return target


def plan_pattern_renames(
    labels: Iterable[str], rules: Sequence[RenameRule], project: str
) -> list[tuple[str, str, str | None]]:
    """Pair each label with the target of the first rule that matches the whole label.

    Each rule is a :data:`RenameRule`: a compiled regex, a target template
    in which ``{project}`` is the project ID and ``{1}``, ``{2}``... are the
    regex's capture groups (a group that did not match is empty), and an
    optional description.

    Returns ``(label, target, description)`` in label order. A label that no
    rule matches is left out.
    """
    planned: list[tuple[str, str, str | None]] = []
    for label in labels:
        for regex, template, description in rules:
            match = regex.fullmatch(label)
            if match:
                target = _apply_rename_template(template, project, match.groups())
                planned.append((label, target, description))
                break
    return planned


@dataclass(frozen=True)
class SubjectRenameOutcome:
    """What :meth:`SubjectRenameRun.apply` did with one subject.

    ``action`` is ``"renamed"``, ``"merged"``, ``"skipped"`` or ``"failed"``
    (a merge that failed). ``experiments_moved`` is how many experiments a
    merge moved; it is ``None`` for every other action and in a dry run.
    """

    action: Literal["renamed", "merged", "skipped", "failed"]
    experiments_moved: int | None = None


@dataclass
class SubjectRenameRun:
    """Relabel subjects of one project, in order; the engine of ``subject rename``.

    A new label that no subject has yet is a relabel. A new label that
    another subject already has is a merge into that subject
    (:meth:`SubjectService.merge_subjects`). ``current_labels`` starts as
    ``subject_labels`` and follows every change, a dry run's included, so a
    second subject renamed into a label the first one just took is reported
    as the merge it is.

    A merge that fails is recorded in ``failed`` and the run goes on. A merge
    that cannot be confirmed sets ``stopped`` and raises
    :class:`UnconfirmedChangeError`, because changing more subjects could race
    it. A relabel that XNAT refuses raises and ends the run.
    """

    service: SubjectService
    project: str
    subject_labels: tuple[str, ...]
    dry_run: bool = False
    current_labels: set[str] = field(init=False)
    renamed: dict[str, str] = field(default_factory=dict, init=False)
    merged: dict[str, str] = field(default_factory=dict, init=False)
    skipped: list[tuple[str, str]] = field(default_factory=list, init=False)
    failed: list[tuple[str, str]] = field(default_factory=list, init=False)
    stopped: tuple[str, str] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.current_labels = set(self.subject_labels)

    def apply(self, label: str, target: object) -> SubjectRenameOutcome:
        """Rename or merge subject ``label`` so it ends up as ``target``.

        Raises:
            UnconfirmedChangeError: A merge could not be confirmed finished;
                the run stops.
            XNATCtlError: XNAT refused the relabel; the run should end.
            OperationError: The run has stopped; it changes nothing more.
        """
        if self.stopped is not None:
            raise OperationError(
                "subject rename",
                f"the run stopped at {self.stopped[0]}, so it changes no more subjects",
            )
        if label not in self.current_labels:
            return self._skip(label, "not found")
        if not isinstance(target, str):
            return self._skip(label, "invalid target label: must be a string")
        if target == label:
            return self._skip(label, "already matches")
        try:
            validate_xnat_label(target, "subject label")
        except InvalidIdentifierError as e:
            return self._skip(label, f"invalid target label: {e}")

        if target in self.current_labels:
            return self._merge(label, target)
        return self._rename(label, target)

    def summary(self) -> dict[str, Any]:
        """The run as a dict.

        ``renamed`` and ``merged`` hold ``{"from", "to"}`` items, ``skipped``
        holds ``{"label", "reason"}``, ``errors`` holds ``{"label", "error"}``
        for the merges that failed, and ``dry_run`` says whether anything
        changed.
        """
        return {
            "renamed": [{"from": old, "to": new} for old, new in self.renamed.items()],
            "merged": [{"from": old, "to": new} for old, new in self.merged.items()],
            "skipped": [{"label": label, "reason": reason} for label, reason in self.skipped],
            "errors": [{"label": label, "error": error} for label, error in self.failed],
            "dry_run": self.dry_run,
        }

    def _skip(self, label: str, reason: str) -> SubjectRenameOutcome:
        self.skipped.append((label, reason))
        return SubjectRenameOutcome("skipped")

    def _merge(self, label: str, target: str) -> SubjectRenameOutcome:
        moved = None
        if not self.dry_run:
            try:
                result = self.service.merge_subjects(
                    project=self.project,
                    source_label=label,
                    target_label=target,
                    dry_run=False,
                )
                moved = int(result["experiments_moved"])
            except UnconfirmedChangeError as e:
                self.stopped = (label, str(e))
                raise
            except Exception as e:
                logger.exception(
                    "Merging subject %s into %s failed", label, target, extra={FILE_ONLY_ATTR: True}
                )
                self.failed.append((label, f"merge into {target} failed: {e}"))
                return SubjectRenameOutcome("failed")
        self.merged[label] = target
        self.current_labels.discard(label)
        return SubjectRenameOutcome("merged", experiments_moved=moved)

    def _rename(self, label: str, target: str) -> SubjectRenameOutcome:
        if not self.dry_run:
            resp = self.service.rename_raw(self.project, label, target)
            if resp.status_code != 200:
                return self._skip(label, f"failed: {resp.status_code}")
        self.renamed[label] = target
        self.current_labels.discard(label)
        self.current_labels.add(target)
        return SubjectRenameOutcome("renamed")
