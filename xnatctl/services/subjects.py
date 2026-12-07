"""Subject service for XNAT subject operations."""

from __future__ import annotations

import builtins
import logging
import re
from typing import Any, Literal

import httpx

from xnatctl.core.exceptions import (
    InputValidationError,
    OperationError,
    ResourceNotFoundError,
    XNATCtlError,
)
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.core.validation import quote_path_segment
from xnatctl.models.subject import Subject

from .experiment_history import change_and_confirm, unconfirmed_earlier_changes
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

    def rename_batch(
        self,
        project: str,
        mapping: dict[str, str],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Batch rename subjects using a mapping.

        Args:
            project: Project ID
            mapping: Dict of old_label -> new_label
            dry_run: Preview changes without applying

        Returns:
            Summary dict with renamed, skipped, errors
        """
        results: dict[str, Any] = {
            "renamed": [],
            "skipped": [],
            "errors": [],
            "dry_run": dry_run,
        }

        for old_label, new_label in mapping.items():
            try:
                if dry_run:
                    self.get(old_label, project=project)
                    results["renamed"].append(
                        {
                            "from": old_label,
                            "to": new_label,
                        }
                    )
                else:
                    self.rename(old_label, new_label, project=project)
                    results["renamed"].append(
                        {
                            "from": old_label,
                            "to": new_label,
                        }
                    )
            except ResourceNotFoundError:
                results["skipped"].append(
                    {
                        "label": old_label,
                        "reason": "not found",
                    }
                )
            except Exception as e:
                logger.exception(
                    "subject rename failed for %s", old_label, extra={FILE_ONLY_ATTR: True}
                )
                results["errors"].append(
                    {
                        "label": old_label,
                        "error": str(e),
                    }
                )

        return results

    def rename_pattern(
        self,
        project: str,
        match_pattern: str,
        to_template: str,
        dry_run: bool = False,
        merge: bool = False,
    ) -> dict[str, Any]:
        """Rename subjects matching a pattern.

        Args:
            project: Project ID
            match_pattern: Regex pattern with capture groups
            to_template: Template using {1}, {2} for groups
            dry_run: Preview changes without applying
            merge: Allow merging into existing subjects

        Returns:
            Summary dict with renamed, merged, skipped, errors
        """
        try:
            pattern = re.compile(match_pattern)
        except re.error as e:
            raise InputValidationError(f"Invalid regex pattern: {e}") from e

        subjects = self.list(project=project)
        results: dict[str, Any] = {
            "renamed": [],
            "merged": [],
            "skipped": [],
            "errors": [],
            "dry_run": dry_run,
        }

        mapping: dict[str, str] = {}
        for subject in subjects:
            label = subject.label or subject.id
            match = pattern.match(label)
            if match:
                new_label = to_template
                for i, group in enumerate(match.groups(), 1):
                    new_label = new_label.replace(f"{{{i}}}", group or "")
                mapping[label] = new_label

        target_labels: dict[str, builtins.list[str]] = {}
        for old_label, new_label in mapping.items():
            if new_label not in target_labels:
                target_labels[new_label] = []
            target_labels[new_label].append(old_label)

        for new_label, old_labels in target_labels.items():
            if len(old_labels) > 1:
                if merge:
                    for old_label in old_labels:
                        if dry_run:
                            results["merged"].append(
                                {
                                    "from": old_label,
                                    "to": new_label,
                                }
                            )
                        else:
                            self._rename_into(results, "merged", old_label, new_label, project)
                else:
                    for old_label in old_labels:
                        results["skipped"].append(
                            {
                                "label": old_label,
                                "reason": f"would merge into {new_label} (use --merge)",
                            }
                        )
            else:
                old_label = old_labels[0]
                if old_label == new_label:
                    results["skipped"].append(
                        {
                            "label": old_label,
                            "reason": "no change",
                        }
                    )
                elif dry_run:
                    results["renamed"].append(
                        {
                            "from": old_label,
                            "to": new_label,
                        }
                    )
                else:
                    self._rename_into(results, "renamed", old_label, new_label, project)

        return results

    def _rename_into(
        self,
        results: dict[str, Any],
        bucket: Literal["renamed", "merged"],
        old_label: str,
        new_label: str,
        project: str,
    ) -> None:
        try:
            self.rename(old_label, new_label, project=project)
            results[bucket].append(
                {
                    "from": old_label,
                    "to": new_label,
                }
            )
        except Exception as e:
            logger.exception(
                "subject rename failed for %s", old_label, extra={FILE_ONLY_ATTR: True}
            )
            results["errors"].append(
                {
                    "label": old_label,
                    "error": str(e),
                }
            )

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
        ``cli/subject.py::_validate_rename_target``) before it reaches here --
        it is CLI/patterns-file-derived text (regex substitution, template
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
