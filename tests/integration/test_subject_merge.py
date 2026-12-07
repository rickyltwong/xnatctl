from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

# A DICOM case waits up to 600s for the upload to archive and 300s for the
# merge.
pytestmark = [pytest.mark.integration, pytest.mark.timeout(1200)]

RERUN_ANON = "rerunProjectAnonOnRename"


@pytest.fixture
def rerun_anonymization(xnat_client: Any) -> Iterator[Any]:
    """Yield a setter for the site's re-anonymize-on-rename flag; restore it afterwards."""
    from xnatctl.services.admin import AdminService

    admin = AdminService(xnat_client)
    before = str(admin.get_site_config(RERUN_ANON)).lower()
    try:
        yield lambda on: admin.set_site_config(RERUN_ANON, "true" if on else "false")
    finally:
        admin.set_site_config(RERUN_ANON, before)


@pytest.fixture
def merge_replies(xnat_client: Any, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the status of every subject-change PUT the merge sends."""
    statuses: list[int] = []
    put = xnat_client.put

    def recording_put(path: str, **kwargs: Any) -> Any:
        response = put(path, **kwargs)
        if str(kwargs.get("params", {}).get("event_reason", "")).startswith("xnatctl merge "):
            statuses.append(response.status_code)
        return response

    monkeypatch.setattr(xnat_client, "put", recording_put)
    return statuses


@pytest.fixture
def lost_reply(xnat_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every subject-change PUT run on XNAT, then fail as a proxy timeout would."""
    from xnatctl.core.exceptions import ServerError

    put = xnat_client.put

    def reply_lost(path: str, **kwargs: Any) -> Any:
        response = put(path, **kwargs)
        if str(kwargs.get("params", {}).get("event_reason", "")).startswith("xnatctl merge "):
            raise ServerError(504, "PUT", path)
        return response

    monkeypatch.setattr(xnat_client, "put", reply_lost)


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    from xnatctl.services import subjects

    monkeypatch.setattr(subjects, "SUBJECT_CHANGE_TIMEOUT_SECONDS", 300.0)
    monkeypatch.setattr(subjects, "SUBJECT_CHANGE_POLL_SECONDS", 2.0)


def _empty_session(xnat_client: Any, project: str, prefix: str) -> str:
    xnat_client.put(f"/data/projects/{project}/subjects/{prefix}SRC")
    return str(
        xnat_client.put(
            f"/data/projects/{project}/subjects/{prefix}SRC/experiments/{prefix}EXP",
            params={"xsiType": "xnat:mrSessionData", "date": "2024-01-01"},
        ).text.strip()
    )


def _dicom_session(xnat_client: Any, project: str, prefix: str, tmp_path: Path) -> str:
    from integration.test_golden_path import _make_session, _poll

    from xnatctl.services.upload import UploadService

    _make_session(tmp_path, f"{prefix}SRC", f"{prefix}EXP")
    summary = UploadService(xnat_client).upload_dicom_parallel(
        source_dir=tmp_path,
        project=project,
        subject=f"{prefix}SRC",
        session=f"{prefix}EXP",
        upload_workers=2,
        archive_format="tar",
        direct_archive=True,
    )
    assert summary.success, f"upload failed: {summary.errors}"
    found = _poll(
        lambda: _session_id(xnat_client, project, f"{prefix}EXP"),
        timeout=600,
        what="the session to appear in the archive",
    )
    return str(found)


def _session_id(xnat_client: Any, project: str, label: str) -> str | None:
    rows = xnat_client.get_json(
        f"/data/projects/{project}/experiments", params={"columns": "ID,label"}
    )["ResultSet"]["Result"]
    return next((str(r["ID"]) for r in rows if r["label"] == label), None)


def _merge(xnat_client: Any, project: str, prefix: str) -> dict:
    from xnatctl.services.subjects import SubjectService

    xnat_client.put(f"/data/projects/{project}/subjects/{prefix}TGT")
    return SubjectService(xnat_client).merge_subjects(project, f"{prefix}SRC", f"{prefix}TGT")


def _subject_labels(xnat_client: Any, project: str) -> set[str]:
    rows = xnat_client.get_json(f"/data/projects/{project}/subjects", params={"columns": "label"})
    return {r["label"] for r in rows["ResultSet"]["Result"]}


def _merge_workflows(xnat_client: Any, exp_id: str) -> list[tuple[str, str]]:
    """The merge's workflows on the session, which must all carry one reason."""
    history = xnat_client.get_json(f"/data/experiments/{exp_id}/history")
    rows = [
        e for e in history["events"] if str(e.get("event_reason", "")).startswith("xnatctl merge ")
    ]
    assert len({e["event_reason"] for e in rows}) <= 1
    return sorted((e["event_action"], e["event_status"]) for e in rows)


class TestSubjectMerge:
    def test_merge_moves_the_session_and_confirms_it_from_history(
        self, xnat_client: Any, integration_project: str, rerun_anonymization: Any
    ) -> None:
        rerun_anonymization(False)
        exp_id = _empty_session(xnat_client, integration_project, "MERGE")

        result = _merge(xnat_client, integration_project, "MERGE")

        assert result["experiments_moved"] == 1
        assert result["source_deleted"] is True
        assert _merge_workflows(xnat_client, exp_id) == [("Modified subject", "Complete")]
        assert _session_id(xnat_client, integration_project, "MERGEEXP") == exp_id

    def test_a_rerun_anonymization_is_waited_for_with_the_same_reason(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        tmp_path: Path,
    ) -> None:
        rerun_anonymization(True)
        exp_id = _dicom_session(xnat_client, integration_project, "ANONOK", tmp_path)

        result = _merge(xnat_client, integration_project, "ANONOK")

        assert result["source_deleted"] is True
        assert _merge_workflows(xnat_client, exp_id) == [
            ("Anonymization post subject change", "Complete"),
            ("Modified subject", "Complete"),
        ]

    def test_a_failed_rerun_anonymization_keeps_the_source_despite_a_200(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        merge_replies: list[int],
    ) -> None:
        # On a session with no files XNAT's re-run fails, and the request
        # still answers 200.
        from xnatctl.core.exceptions import OperationError

        rerun_anonymization(True)
        exp_id = _empty_session(xnat_client, integration_project, "ANONFAIL")

        with pytest.raises(OperationError, match="Anonymization post subject change"):
            _merge(xnat_client, integration_project, "ANONFAIL")

        assert merge_replies == [200]
        assert "ANONFAILSRC" in _subject_labels(xnat_client, integration_project)
        assert _merge_workflows(xnat_client, exp_id) == [
            ("Anonymization post subject change", "Failed"),
            ("Modified subject", "Complete"),
        ]

    def test_a_lost_reply_waits_for_the_rerun_anonymization(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        tmp_path: Path,
        lost_reply: None,
    ) -> None:
        rerun_anonymization(True)
        exp_id = _dicom_session(xnat_client, integration_project, "LOSTON", tmp_path)

        result = _merge(xnat_client, integration_project, "LOSTON")

        assert result["source_deleted"] is True
        assert _merge_workflows(xnat_client, exp_id) == [
            ("Anonymization post subject change", "Complete"),
            ("Modified subject", "Complete"),
        ]

    def test_with_the_rerun_off_a_lost_reply_stops_and_keeps_the_source(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        lost_reply: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # XNAT decides during the request whether to re-run the
        # anonymization, so after a lost reply nothing shows that it did not.
        from xnatctl.services import subjects
        from xnatctl.services.experiment_history import UnconfirmedChangeError

        monkeypatch.setattr(subjects, "SUBJECT_CHANGE_TIMEOUT_SECONDS", 20.0)
        rerun_anonymization(False)
        exp_id = _empty_session(xnat_client, integration_project, "LOSTOFF")

        with pytest.raises(UnconfirmedChangeError, match="records only when it ends"):
            _merge(xnat_client, integration_project, "LOSTOFF")

        assert "LOSTOFFSRC" in _subject_labels(xnat_client, integration_project)
        assert _merge_workflows(xnat_client, exp_id) == [("Modified subject", "Complete")]

    def test_a_rerun_keeps_the_empty_source_while_the_earlier_move_is_unconfirmed(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        lost_reply: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The first run moves the session, cannot confirm it and keeps the
        # source, now empty. The rerun has nothing to move, and XNAT does
        # not show the earlier move finished, so it keeps the source too.
        from xnatctl.core.exceptions import OperationError
        from xnatctl.services import subjects
        from xnatctl.services.experiment_history import UnconfirmedChangeError

        monkeypatch.setattr(subjects, "SUBJECT_CHANGE_TIMEOUT_SECONDS", 20.0)
        rerun_anonymization(False)
        exp_id = _empty_session(xnat_client, integration_project, "RERUN")
        with pytest.raises(UnconfirmedChangeError):
            _merge(xnat_client, integration_project, "RERUN")

        with pytest.raises(OperationError, match="kept the source subject 'RERUNSRC'"):
            _merge(xnat_client, integration_project, "RERUN")

        assert "RERUNSRC" in _subject_labels(xnat_client, integration_project)
        assert _session_id(xnat_client, integration_project, "RERUNEXP") == exp_id

    def test_a_rerun_deletes_the_empty_source_once_the_earlier_move_is_confirmed(
        self,
        xnat_client: Any,
        integration_project: str,
        rerun_anonymization: Any,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The first run confirms the move and its anonymization, then fails
        # to delete the source.
        from xnatctl.core.exceptions import ServerError
        from xnatctl.services.subjects import SubjectService

        rerun_anonymization(True)
        exp_id = _dicom_session(xnat_client, integration_project, "REDEL", tmp_path)
        delete = SubjectService.delete

        def delete_fails(self: Any, subject_id: str, **kwargs: Any) -> bool:
            raise ServerError(502, "DELETE", f"/data/subjects/{subject_id}")

        monkeypatch.setattr(SubjectService, "delete", delete_fails)
        with pytest.raises(ServerError):
            _merge(xnat_client, integration_project, "REDEL")
        monkeypatch.setattr(SubjectService, "delete", delete)

        result = _merge(xnat_client, integration_project, "REDEL")

        assert result["experiments_moved"] == 0
        assert result["source_deleted"] is True
        assert "REDELSRC" not in _subject_labels(xnat_client, integration_project)
        assert _merge_workflows(xnat_client, exp_id) == [
            ("Anonymization post subject change", "Complete"),
            ("Modified subject", "Complete"),
        ]
