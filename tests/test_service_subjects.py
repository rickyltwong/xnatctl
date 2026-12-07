from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest
from conftest import make_response

from xnatctl.core.exceptions import (
    ClientRequestError,
    InputValidationError,
    NetworkError,
    OperationError,
    ResourceExistsError,
    ResourceNotFoundError,
    RetryExhaustedError,
)
from xnatctl.models.subject import Subject
from xnatctl.services import subjects as subjects_module
from xnatctl.services.experiment_history import UnconfirmedChangeError
from xnatctl.services.subjects import SubjectService


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock()
    client.base_url = "https://xnat.example.org"
    return client


@pytest.fixture
def service(mock_client: MagicMock) -> SubjectService:
    return SubjectService(mock_client)


SAMPLE_SUBJECT = {
    "ID": "XNAT_S00001",
    "label": "SUB001",
    "project": "PROJ01",
    "URI": "/data/subjects/XNAT_S00001",
}


class TestSubjectList:
    def test_list_all(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.list()

        assert len(result) == 1
        assert isinstance(result[0], Subject)
        assert result[0].id == "XNAT_S00001"
        call_args = mock_client.get.call_args[0][0]
        assert call_args == "/data/subjects"

    def test_list_by_project(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        service.list(project="PROJ01")

        call_args = mock_client.get.call_args[0][0]
        assert "/data/projects/PROJ01/subjects" in call_args

    def test_list_with_limit(self, service: SubjectService, mock_client: MagicMock) -> None:
        rows = [{**SAMPLE_SUBJECT, "ID": f"S{i:05d}", "label": f"SUB{i:03d}"} for i in range(5)]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.list(limit=3)

        assert len(result) == 3

    def test_list_with_columns(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        service.list(columns=["ID", "label"])

        params = mock_client.get.call_args[1]["params"]
        assert params["columns"] == "ID,label"


class TestSubjectGet:
    def test_get_items_response(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response(
            {
                "items": [
                    {
                        "data_fields": {
                            "ID": "XNAT_S00001",
                            "label": "SUB001",
                            "project": "PROJ01",
                        }
                    }
                ]
            }
        )

        result = service.get("XNAT_S00001")

        assert isinstance(result, Subject)
        assert result.label == "SUB001"

    def test_get_by_id(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.get("XNAT_S00001")

        assert isinstance(result, Subject)
        assert result.label == "SUB001"

    def test_get_with_project(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        service.get("SUB001", project="PROJ01")

        call_path = mock_client.get.call_args[0][0]
        assert "/data/projects/PROJ01/subjects/SUB001" in call_path

    def test_get_not_found(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        with pytest.raises(ResourceNotFoundError):
            service.get("MISSING")


class TestSubjectCreate:
    def test_create(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.create("PROJ01", "SUB001", gender="male", yob=1990)

        assert isinstance(result, Subject)
        mock_client.put.assert_called_once()
        put_params = mock_client.put.call_args[1]["params"]
        assert put_params["gender"] == "male"
        assert put_params["yob"] == "1990"


class TestSubjectDelete:
    def test_delete_with_project(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})
        mock_client.delete.return_value = make_response("")

        assert service.delete("SUB001", project="PROJ01") is True
        call_path = mock_client.delete.call_args[0][0]
        assert "/data/projects/PROJ01/subjects/SUB001" in call_path

    def test_delete_without_project(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.delete.return_value = make_response("")

        service.delete("XNAT_S00001")

        call_path = mock_client.delete.call_args[0][0]
        assert "/data/subjects/XNAT_S00001" in call_path

    def test_delete_with_remove_files(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})
        mock_client.delete.return_value = make_response("")

        service.delete("SUB001", project="PROJ01", remove_files=True)

        params = mock_client.delete.call_args[1]["params"]
        assert params["removeFiles"] == "true"

    def test_delete_refuses_when_subject_has_experiments(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(
            {"ResultSet": {"Result": [{"ID": "EXP01"}, {"ID": "EXP02"}]}}
        )

        with pytest.raises(RuntimeError, match="still attached"):
            service.delete("SUB001", project="PROJ01")

        mock_client.delete.assert_not_called()

    def test_delete_aborts_when_safety_check_fails_open(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = NetworkError("https://xnat.example.org", "connection reset")

        with pytest.raises(NetworkError):
            service.delete("SUB001", project="PROJ01")

        mock_client.delete.assert_not_called()

    def test_delete_proceeds_when_safety_check_finds_subject_gone(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("subject", "SUB001")
        mock_client.delete.return_value = make_response("")

        assert service.delete("SUB001", project="PROJ01") is True
        mock_client.delete.assert_called_once()

    def test_delete_force_overrides_guard(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [{"ID": "EXP01"}]}})
        mock_client.delete.return_value = make_response("")

        assert service.delete("SUB001", project="PROJ01", force=True) is True
        mock_client.delete.assert_called_once()


class TestSubjectRename:
    def test_rename(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")
        new_subject = {**SAMPLE_SUBJECT, "label": "SUB002"}
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [new_subject]}})

        result = service.rename("SUB001", "SUB002", project="PROJ01")

        assert result.label == "SUB002"
        put_params = mock_client.put.call_args[1]["params"]
        assert put_params["label"] == "SUB002"


class TestSubjectRenameBatch:
    def test_rename_batch_dry_run(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.rename_batch("PROJ01", {"SUB001": "SUB_NEW"}, dry_run=True)

        assert len(result["renamed"]) == 1
        assert result["dry_run"] is True
        mock_client.put.assert_not_called()

    def test_rename_batch_not_found_skips(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": []}})

        result = service.rename_batch("PROJ01", {"MISSING": "NEW"}, dry_run=True)

        assert len(result["skipped"]) == 1
        assert result["skipped"][0]["reason"] == "not found"


class TestSubjectRenamePattern:
    def test_invalid_regex(self, service: SubjectService, mock_client: MagicMock) -> None:
        with pytest.raises(InputValidationError):
            service.rename_pattern("PROJ01", "[invalid", "{1}")

    def test_pattern_no_change_skipped(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.rename_pattern("PROJ01", r"^(SUB001)$", "{1}", dry_run=True)

        assert len(result["skipped"]) == 1
        assert result["skipped"][0]["reason"] == "no change"

    def test_pattern_rename_dry_run(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response({"ResultSet": {"Result": [SAMPLE_SUBJECT]}})

        result = service.rename_pattern("PROJ01", r"^SUB(\d+)$", "SUBJ_{1}", dry_run=True)

        assert len(result["renamed"]) == 1
        assert result["renamed"][0]["to"] == "SUBJ_001"

    def test_pattern_merge_skipped_without_flag(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        subjects = [
            {**SAMPLE_SUBJECT, "ID": "S1", "label": "SUB_A1"},
            {**SAMPLE_SUBJECT, "ID": "S2", "label": "SUB_A2"},
        ]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": subjects}})

        result = service.rename_pattern("PROJ01", r"^SUB_A\d$", "SUB_A", dry_run=True)

        assert len(result["skipped"]) == 2


class TestSubjectGetSessions:
    def test_get_sessions_with_project(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        rows = [{"ID": "EXP01"}]
        mock_client.get.return_value = make_response({"ResultSet": {"Result": rows}})

        result = service.get_sessions("SUB001", project="PROJ01")

        assert len(result) == 1
        call_path = mock_client.get.call_args[0][0]
        assert "/data/projects/PROJ01/subjects/SUB001/experiments" in call_path


class TestSubjectMerge:
    def test_merge_dry_run(self, service: SubjectService, mock_client: MagicMock) -> None:
        source = {**SAMPLE_SUBJECT, "ID": "S1", "label": "SRC"}
        target = {**SAMPLE_SUBJECT, "ID": "S2", "label": "TGT"}

        def get_side_effect(path: str, **kwargs: object) -> MagicMock:
            if "SRC" in path and "experiments" in path:
                return make_response({"ResultSet": {"Result": [{"ID": "EXP01"}]}})
            if "SRC" in path:
                return make_response({"ResultSet": {"Result": [source]}})
            if "TGT" in path:
                return make_response({"ResultSet": {"Result": [target]}})
            return make_response({"ResultSet": {"Result": []}})

        mock_client.get.side_effect = get_side_effect

        result = service.merge_subjects("PROJ01", "SRC", "TGT", dry_run=True)

        assert result["experiments_moved"] == 1
        assert result["source_deleted"] is True
        assert result["dry_run"] is True
        mock_client.put.assert_not_called()
        mock_client.delete.assert_not_called()

    def test_merge_uses_scoped_put_to_target_subject(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        source = {**SAMPLE_SUBJECT, "ID": "XNAT_S00001", "label": "SRC"}
        target = {**SAMPLE_SUBJECT, "ID": "XNAT_S99999", "label": "TGT"}

        get_calls: list[str] = []

        def get_side_effect(path: str, **kwargs: object) -> MagicMock:
            get_calls.append(path)
            if "SRC" in path and "experiments" in path:
                prior_src_exps = sum(1 for p in get_calls if "SRC" in p and "experiments" in p)
                if prior_src_exps == 1:
                    return make_response({"ResultSet": {"Result": [{"ID": "EXP01"}]}})
                return make_response({"ResultSet": {"Result": []}})
            if "/data/experiments/EXP01" in path:
                return make_response(
                    {
                        "items": [
                            {
                                "data_fields": {
                                    "ID": "EXP01",
                                    "subject_ID": "XNAT_S99999",
                                    "project": "PROJ01",
                                },
                                "meta": {},
                            }
                        ]
                    }
                )
            if "SRC" in path:
                return make_response({"ResultSet": {"Result": [source]}})
            if "TGT" in path:
                return make_response({"ResultSet": {"Result": [target]}})
            return make_response({"ResultSet": {"Result": []}})

        mock_client.get.side_effect = get_side_effect
        mock_client.put.return_value = make_response("")
        mock_client.delete.return_value = make_response("")
        _history_follows_puts(mock_client)

        service.merge_subjects("PROJ01", "SRC", "TGT")

        reassign_calls = [
            c
            for c in mock_client.put.call_args_list
            if "/subjects/XNAT_S99999/experiments/EXP01" in c.args[0]
        ]
        assert len(reassign_calls) == 1, (
            f"Expected one scoped reassignment PUT to target subject; "
            f"got {len(reassign_calls)}. All PUTs: "
            f"{[c.args[0] for c in mock_client.put.call_args_list]}"
        )

        put_path = reassign_calls[0].args[0]
        assert put_path == "/data/projects/PROJ01/subjects/XNAT_S99999/experiments/EXP01", (
            f"PUT must be scoped to project+target-subject+experiment. Got: {put_path}"
        )

        global_calls = [
            c for c in mock_client.put.call_args_list if c.args[0] == "/data/experiments/EXP01"
        ]
        assert not global_calls, (
            "Must not PUT to /data/experiments/{id} — on a live XNAT that shape "
            "silently left the experiment on neither subject, so the source delete "
            "that follows lost it."
        )
        for call in mock_client.put.call_args_list:
            params = call.kwargs.get("params", {})
            assert "xnat:experimentData/subject_ID" not in params, (
                "Must not pass xnat:experimentData/subject_ID — target is "
                "encoded in the URL path, not an XML-path-shortcut param."
            )

        params = reassign_calls[0].kwargs.get("params", {})
        assert params.get("event_type") == "WEB_FORM"
        assert params.get("event_action") == "Modified subject"

    def test_merge_aborts_if_verification_detects_wrong_subject_id(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        source = {**SAMPLE_SUBJECT, "ID": "XNAT_S00001", "label": "SRC"}
        target = {**SAMPLE_SUBJECT, "ID": "XNAT_S99999", "label": "TGT"}

        def get_side_effect(path: str, **kwargs: object) -> MagicMock:
            if "SRC" in path and "experiments" in path:
                return make_response({"ResultSet": {"Result": [{"ID": "EXP01"}]}})
            if "/data/experiments/EXP01" in path:
                return make_response(
                    {
                        "items": [
                            {
                                "data_fields": {
                                    "ID": "EXP01",
                                    "subject_ID": "XNAT_S00001",
                                    "project": "PROJ01",
                                },
                                "meta": {},
                            }
                        ]
                    }
                )
            if "SRC" in path:
                return make_response({"ResultSet": {"Result": [source]}})
            if "TGT" in path:
                return make_response({"ResultSet": {"Result": [target]}})
            return make_response({"ResultSet": {"Result": []}})

        mock_client.get.side_effect = get_side_effect
        mock_client.put.return_value = make_response("")
        _history_follows_puts(mock_client)

        with pytest.raises(RuntimeError, match="did not take effect"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    def test_merge_aborts_if_source_still_has_experiments_after_loop(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        source = {**SAMPLE_SUBJECT, "ID": "XNAT_S00001", "label": "SRC"}
        target = {**SAMPLE_SUBJECT, "ID": "XNAT_S99999", "label": "TGT"}

        def get_side_effect(path: str, **kwargs: object) -> MagicMock:
            if "SRC" in path and "experiments" in path:
                return make_response({"ResultSet": {"Result": [{"ID": "EXP01"}]}})
            if "/data/experiments/EXP01" in path:
                return make_response(
                    {
                        "items": [
                            {
                                "data_fields": {
                                    "ID": "EXP01",
                                    "subject_ID": "XNAT_S99999",
                                    "project": "PROJ01",
                                },
                                "meta": {},
                            }
                        ]
                    }
                )
            if "SRC" in path:
                return make_response({"ResultSet": {"Result": [source]}})
            if "TGT" in path:
                return make_response({"ResultSet": {"Result": [target]}})
            return make_response({"ResultSet": {"Result": []}})

        mock_client.get.side_effect = get_side_effect
        mock_client.put.return_value = make_response("")
        _history_follows_puts(mock_client)

        with pytest.raises(RuntimeError, match="still attached to source"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()


MINE = object()
REASSIGN = "/data/projects/PROJ01/subjects/XNAT_S99999/experiments/EXP01"
MOVED = "Modified subject"
ANON = "Anonymization post subject change"


def _reasons_sent(mock_client: MagicMock, exp_id: str) -> list[str]:
    return [
        c.kwargs["params"]["event_reason"]
        for c in mock_client.put.call_args_list
        if c.args[0].endswith(f"/experiments/{exp_id}")
    ]


def _history_follows_puts(mock_client: MagicMock) -> None:
    """Serve each experiment's history with a completed subject change per PUT, tagged with it."""

    def get_json(path: str, **kwargs: object) -> object:
        reasons = _reasons_sent(mock_client, path.split("/")[3])
        return {
            "events": [
                _event(100 + i, "Modified subject", "Complete", reason)
                for i, reason in enumerate(reasons)
            ]
        }

    mock_client.get_json.side_effect = get_json


def _wire_one_experiment_merge(mock_client: MagicMock) -> list[list[dict]]:
    """Wire a merge of SRC (one experiment, EXP01) into TGT that verifies cleanly.

    Returns the list of history bodies ``get_json`` serves for EXP01, one per
    call (the first is read before the change is sent); the last one
    repeats. Rows whose reason is ``MINE`` carry the reason the change was
    sent with.
    """
    source = {**SAMPLE_SUBJECT, "ID": "XNAT_S00001", "label": "SRC"}
    target = {**SAMPLE_SUBJECT, "ID": "XNAT_S99999", "label": "TGT"}
    src_listings: list[int] = []

    def get_side_effect(path: str, **kwargs: object) -> MagicMock:
        if "SRC" in path and "experiments" in path:
            src_listings.append(1)
            rows = [{"ID": "EXP01"}] if len(src_listings) == 1 else []
            return make_response({"ResultSet": {"Result": rows}})
        if "TGT" in path and "experiments" in path:
            moved = [{"ID": "EXP01"}] if _reasons_sent(mock_client, "EXP01") else []
            return make_response({"ResultSet": {"Result": moved}})
        if "/data/experiments/EXP01" in path:
            fields = {"ID": "EXP01", "subject_ID": "XNAT_S99999", "project": "PROJ01"}
            return make_response({"items": [{"data_fields": fields, "meta": {}}]})
        if "SRC" in path:
            return make_response({"ResultSet": {"Result": [source]}})
        if "TGT" in path:
            return make_response({"ResultSet": {"Result": [target]}})
        return make_response({"ResultSet": {"Result": []}})

    history: list[list[dict]] = [[]]
    reads: list[int] = []

    def get_json(path: str, **kwargs: object) -> object:
        assert path == "/data/experiments/EXP01/history"
        reads.append(1)
        sent = _reasons_sent(mock_client, "EXP01")
        rows = history[min(len(reads), len(history)) - 1]
        return {
            "events": [
                {
                    **row,
                    "event_reason": sent[-1]
                    if row["event_reason"] is MINE
                    else row["event_reason"],
                }
                for row in rows
            ]
        }

    mock_client.get.side_effect = get_side_effect
    mock_client.get_json.side_effect = get_json
    mock_client.delete.return_value = make_response("")
    return history


def _event(event_id: int, action: str, status: str, reason: object = MINE) -> dict:
    return {
        "event_id": event_id,
        "event_action": action,
        "event_status": status,
        "event_reason": reason,
    }


def _timed_out() -> RetryExhaustedError:
    return RetryExhaustedError("request", 1, NetworkError("https://x", "504 Gateway Timeout"))


class TestMergeSubjectChangeIsConfirmedFromHistory:
    def _reassign_puts(self, mock_client: MagicMock) -> list:
        return [c for c in mock_client.put.call_args_list if c.args[0] == REASSIGN]

    def test_clean_reply_is_still_confirmed_from_history(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [[], [_event(100, "Modified subject", "Complete")]]
        mock_client.put.return_value = make_response("")

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["experiments_moved"] == 1
        [put] = self._reassign_puts(mock_client)
        assert put.kwargs["max_retries"] == 0
        assert put.kwargs["timeout"] == 14400
        assert put.kwargs["params"]["event_reason"].startswith("xnatctl merge ")
        assert mock_client.get_json.call_count == 2

    def test_an_unusable_reply_body_is_not_parsed(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [[], [_event(100, "Modified subject", "Complete")]]
        reply = make_response(text="not json")
        reply.json.side_effect = ValueError("not json")
        mock_client.put.return_value = reply

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["source_deleted"] is True
        reply.json.assert_not_called()

    def test_clean_reply_with_failed_anonymization_keeps_the_source(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [
            [],
            [
                _event(100, "Modified subject", "Complete"),
                _event(101, "Anonymization post subject change", "Failed"),
            ],
        ]
        mock_client.put.return_value = make_response("")

        with pytest.raises(OperationError, match="did not complete"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    def test_other_requests_on_the_experiment_do_not_hold_the_merge(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [
            [],
            [
                _event(99, "Modified subject", "In Progress", reason="another request"),
                _event(100, "Modified subject", "Complete"),
                _event(101, "Uploaded File", "In Progress", reason=None),
                _event(102, ANON, "Complete"),
            ],
        ]
        mock_client.put.side_effect = _timed_out()

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["source_deleted"] is True

    def test_timed_out_change_is_confirmed_from_history_not_resent(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        # XNAT records the anonymization it re-runs only when it ends, so
        # until then the history shows the subject change complete and
        # nothing else.
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [
            [_event(90, "Uploaded File", "Complete", reason=None)],
            [_event(100, MOVED, "Complete")],
            [_event(100, MOVED, "Complete")],
            [_event(100, MOVED, "Complete"), _event(101, ANON, "Complete")],
        ]
        mock_client.put.side_effect = _timed_out()

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["experiments_moved"] == 1
        assert result["source_deleted"] is True
        assert len(self._reassign_puts(mock_client)) == 1

    def test_anonymization_still_running_at_the_cap_aborts_before_source_delete(
        self,
        service: SubjectService,
        mock_client: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # XNAT decides during the request whether to re-run the
        # anonymization, so after a lost reply its record is always needed.
        monkeypatch.setattr(subjects_module, "SUBJECT_CHANGE_TIMEOUT_SECONDS", 600.0)
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [[], [_event(100, MOVED, "Complete")]]
        mock_client.put.side_effect = _timed_out()

        with pytest.raises(UnconfirmedChangeError, match="records only when it ends"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        assert len(self._reassign_puts(mock_client)) == 1
        mock_client.delete.assert_not_called()

    def test_failed_follow_up_workflow_aborts_before_source_delete(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [
            [],
            [
                _event(100, "Modified subject", "Complete"),
                _event(101, "Anonymization post subject change", "Failed"),
            ],
        ]
        mock_client.put.side_effect = _timed_out()

        with pytest.raises(OperationError, match="did not complete"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    @pytest.mark.parametrize("put_fails", [True, False], ids=["request-failed", "clean-reply"])
    def test_no_workflow_after_the_request_is_unconfirmed(
        self, service: SubjectService, mock_client: MagicMock, put_fails: bool
    ) -> None:
        _wire_one_experiment_merge(mock_client)
        if put_fails:
            mock_client.put.side_effect = _timed_out()
        else:
            mock_client.put.return_value = make_response("")

        with pytest.raises(UnconfirmedChangeError, match="no workflow for it appeared"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        assert len(self._reassign_puts(mock_client)) == 1
        mock_client.delete.assert_not_called()

    def test_the_reason_names_the_subject_the_session_moves_off(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        history = _wire_one_experiment_merge(mock_client)
        history[:] = [[], [_event(100, MOVED, "Complete")]]
        mock_client.put.return_value = make_response("")

        service.merge_subjects("PROJ01", "SRC", "TGT")

        [reason] = _reasons_sent(mock_client, "EXP01")
        assert re.fullmatch(r"xnatctl merge [0-9a-f]{32} from XNAT_S00001", reason)


EARLIER = "xnatctl merge " + "5f1e" * 8 + " from XNAT_S00001"
EARLIER2 = "xnatctl merge " + "c0de" * 8 + " from XNAT_S00001"


def _wire_rerun(
    mock_client: MagicMock,
    earlier: list[object],
    *,
    left_on_source: bool = False,
    target_listing: object = None,
    exp03: list[object] | None = None,
) -> None:
    """Wire a merge of SRC into TGT after an earlier run already moved EXP01 off SRC.

    ``earlier`` is EXP01's history, with that run's rows. With
    ``left_on_source``, SRC still holds EXP02, which this call can move and
    confirm from a clean reply (no anonymization, as where XNAT re-runs
    none); TGT lists it once it is moved. ``exp03`` is the history of a
    second session already in TGT. ``target_listing`` replaces the body
    listing TGT's sessions, or is raised by that GET
    when it is an exception.
    """
    source = {**SAMPLE_SUBJECT, "ID": "XNAT_S00001", "label": "SRC"}
    target = {**SAMPLE_SUBJECT, "ID": "XNAT_S99999", "label": "TGT"}
    src_listings: list[int] = []

    def get_side_effect(path: str, **kwargs: object) -> MagicMock:
        if "SRC" in path and "experiments" in path:
            src_listings.append(1)
            rows = [{"ID": "EXP02"}] if left_on_source and len(src_listings) == 1 else []
            return make_response({"ResultSet": {"Result": rows}})
        if "TGT" in path and "experiments" in path:
            if isinstance(target_listing, Exception):
                raise target_listing
            if target_listing is not None:
                return make_response(target_listing)
            rows = [{"ID": "EXP01"}] + ([{"ID": "EXP03"}] if exp03 is not None else [])
            if _reasons_sent(mock_client, "EXP02"):
                rows.append({"ID": "EXP02"})
            return make_response({"ResultSet": {"Result": rows}})
        if "/data/experiments/EXP02" in path:
            fields = {"ID": "EXP02", "subject_ID": "XNAT_S99999", "project": "PROJ01"}
            return make_response({"items": [{"data_fields": fields, "meta": {}}]})
        if "SRC" in path:
            return make_response({"ResultSet": {"Result": [source]}})
        if "TGT" in path:
            return make_response({"ResultSet": {"Result": [target]}})
        raise AssertionError(f"unexpected GET {path}")

    def get_json(path: str, **kwargs: object) -> object:
        if path == "/data/experiments/EXP01/history":
            return {"events": earlier}
        if path == "/data/experiments/EXP03/history":
            return {"events": exp03}
        assert path == "/data/experiments/EXP02/history"
        return {
            "events": [
                _event(200 + i, MOVED, "Complete", r)
                for i, r in enumerate(_reasons_sent(mock_client, "EXP02"))
            ]
        }

    mock_client.get.side_effect = get_side_effect
    mock_client.get_json.side_effect = get_json
    mock_client.put.return_value = make_response("")
    mock_client.delete.return_value = make_response("")


class TestARerunDeletesTheSourceOnlyOnceEarlierMovesAreConfirmed:
    """A run that stopped after moving sessions off the source kept it; a later run checks XNAT."""

    def test_an_unconfirmed_earlier_move_keeps_the_empty_source(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        _wire_rerun(mock_client, [_event(100, MOVED, "Complete", EARLIER)])

        with pytest.raises(OperationError, match="kept the source subject 'SRC'") as raised:
            service.merge_subjects("PROJ01", "SRC", "TGT")

        assert "EXP01" in str(raised.value)
        assert f"no '{ANON}' workflow" in str(raised.value)
        mock_client.put.assert_not_called()
        mock_client.delete.assert_not_called()

    def test_a_confirmed_earlier_move_lets_the_empty_source_go(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        _wire_rerun(
            mock_client,
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Complete", EARLIER)],
        )

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["source_deleted"] is True
        assert result["experiments_moved"] == 0
        mock_client.delete.assert_called_once()

    @pytest.mark.parametrize(
        "earlier",
        [
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Failed", EARLIER)],
            [_event(100, MOVED, "In Progress", EARLIER)],
            [_event(101, ANON, "Complete", EARLIER)],
            [
                _event(100, MOVED, "Complete", EARLIER),
                {**_event(101, ANON, "Complete", EARLIER), "event_id": None},
            ],
            [
                _event(100, MOVED, "Complete", EARLIER),
                _event(101, ANON, "Complete", EARLIER),
                {**_event(102, ANON, "Failed", EARLIER), "event_id": "x"},
            ],
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Complete", EARLIER), 7],
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Complete", EARLIER2)],
            [
                _event(100, MOVED, "Complete", EARLIER),
                _event(101, ANON, "Complete", EARLIER),
                _event(102, MOVED, "In Progress", EARLIER2),
            ],
        ],
        ids=[
            "anonymization-failed",
            "still-running",
            "no-change-row",
            "bad-row",
            "bad-row-beside-both",
            "non-object",
            "split-across-two-moves",
            "one-of-two-moves-unfinished",
        ],
    )
    def test_an_earlier_move_xnat_does_not_show_finished_keeps_the_source(
        self, service: SubjectService, mock_client: MagicMock, earlier: list[object]
    ) -> None:
        _wire_rerun(mock_client, earlier)

        with pytest.raises(OperationError, match="kept the source subject 'SRC'"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    @pytest.mark.parametrize(
        "history",
        [_timed_out(), {"events": None}, []],
        ids=["read-fails", "no-events-list", "not-an-object"],
    )
    def test_an_unreadable_history_keeps_the_source(
        self, service: SubjectService, mock_client: MagicMock, history: object
    ) -> None:
        _wire_rerun(mock_client, [])
        if isinstance(history, Exception):
            mock_client.get_json.side_effect = history
        else:
            mock_client.get_json.side_effect = lambda *args, **kwargs: history

        with pytest.raises(OperationError, match="EXP01: its history could not be read"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    @pytest.mark.parametrize(
        ("listing", "why"),
        [
            ({"message": "unavailable"}, "could not be listed"),
            (_timed_out(), "could not be listed"),
            ({"ResultSet": {"Result": [{"label": "EXP01"}]}}, "listed without an ID"),
        ],
        ids=["not-a-listing", "listing-fails", "row-without-id"],
    )
    def test_a_target_listing_that_cannot_be_checked_keeps_the_source(
        self, service: SubjectService, mock_client: MagicMock, listing: object, why: str
    ) -> None:
        _wire_rerun(mock_client, [], target_listing=listing)

        with pytest.raises(OperationError, match=why):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.delete.assert_not_called()

    def test_moves_off_other_subjects_do_not_hold_the_source(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        other = "xnatctl merge " + "a" * 32 + " from XNAT_S00777"
        _wire_rerun(
            mock_client,
            [
                _event(100, MOVED, "Complete", other),
                _event(101, MOVED, "Complete", EARLIER + "0"),
                _event(102, MOVED, "Complete", "xnatctl merge " + "b" * 32),
            ],
        )

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["source_deleted"] is True

    def test_one_unfinished_earlier_move_among_several_keeps_the_source(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        _wire_rerun(
            mock_client,
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Complete", EARLIER)],
            exp03=[_event(300, MOVED, "Complete", EARLIER2)],
        )

        with pytest.raises(OperationError, match="kept the source subject 'SRC'") as raised:
            service.merge_subjects("PROJ01", "SRC", "TGT")

        assert "EXP03" in str(raised.value)
        assert "EXP01" not in str(raised.value)
        mock_client.delete.assert_not_called()

    @pytest.mark.parametrize(
        "earlier",
        [[_event(100, MOVED, "Complete", EARLIER)], _timed_out()],
        ids=["unconfirmed", "history-unreadable"],
    )
    def test_a_check_that_fails_moves_nothing_off_the_source(
        self, service: SubjectService, mock_client: MagicMock, earlier: object
    ) -> None:
        # Moved now, a session XNAT does not anonymize could never be shown
        # finished by a later run, so a check that fails must come first.
        unreadable = isinstance(earlier, Exception)
        _wire_rerun(mock_client, [] if unreadable else earlier, left_on_source=True)
        if unreadable:
            mock_client.get_json.side_effect = earlier

        with pytest.raises(OperationError, match="kept the source subject 'SRC'"):
            service.merge_subjects("PROJ01", "SRC", "TGT")

        mock_client.put.assert_not_called()
        mock_client.delete.assert_not_called()

    def test_a_confirmed_earlier_move_lets_the_rest_move_and_the_source_go(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        _wire_rerun(
            mock_client,
            [_event(100, MOVED, "Complete", EARLIER), _event(101, ANON, "Complete", EARLIER)],
            left_on_source=True,
        )

        result = service.merge_subjects("PROJ01", "SRC", "TGT")

        assert result["experiments"] == ["EXP02"]
        assert result["source_deleted"] is True


class TestSubjectRawAccessors:
    def test_list_rows_with_columns(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [{"ID": "SUBJ01"}]}}

        rows = service.list_rows("PROJ01", columns="ID,label,src")

        assert rows == [{"ID": "SUBJ01"}]
        mock_client.get_json.assert_called_once_with(
            "/data/projects/PROJ01/subjects", params={"columns": "ID,label,src"}
        )

    def test_list_rows_without_columns(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": []}}

        assert service.list_rows("PROJ01") == []
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ01/subjects")

    def test_experiment_rows(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get_json.return_value = {"ResultSet": {"Result": [{"ID": "EXP01"}]}}

        rows = service.experiment_rows("PROJ01", "SUBJ01")

        assert rows == [{"ID": "EXP01"}]
        mock_client.get_json.assert_called_once_with(
            "/data/projects/PROJ01/subjects/SUBJ01/experiments"
        )

    def test_delete_raw(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.delete.return_value = make_response("", status_code=200)

        resp = service.delete_raw("PROJ01", "SUBJ01")

        assert resp.status_code == 200
        mock_client.delete.assert_called_once_with("/data/projects/PROJ01/subjects/SUBJ01")

    def test_rename_raw(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.put.return_value = make_response("", status_code=200)

        resp = service.rename_raw("PROJ01", "OLD", "NEW")

        assert resp.status_code == 200
        mock_client.put.assert_called_once_with(
            "/data/projects/PROJ01/subjects/OLD", params={"label": "NEW"}
        )


class TestSubjectShare:
    def test_share_puts_flat_accession_path(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")

        resp = service.share("XNAT_S00001", "PROJ02", label="SUB001_SHARED")

        assert resp.status_code == 200
        mock_client.put.assert_called_once_with(
            "/data/subjects/XNAT_S00001/projects/PROJ02", params={"label": "SUB001_SHARED"}
        )

    def test_share_without_label_omits_param(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.put.return_value = make_response("", content_type="text/plain")

        service.share("XNAT_S00001", "PROJ02")

        mock_client.put.assert_called_once_with(
            "/data/subjects/XNAT_S00001/projects/PROJ02", params={}
        )

    def test_share_conflict_raises_resource_exists(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.put.side_effect = ClientRequestError(
            409, "PUT", "/data/subjects/XNAT_S00001/projects/PROJ02", "Already assigned"
        )

        with pytest.raises(ResourceExistsError, match="XNAT_S00001 -> PROJ02"):
            service.share("XNAT_S00001", "PROJ02")

    def test_share_other_client_error_propagates(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.put.side_effect = ClientRequestError(
            400, "PUT", "/data/subjects/XNAT_S00001/projects/PROJ02", "bad request"
        )

        with pytest.raises(ClientRequestError):
            service.share("XNAT_S00001", "PROJ02")

    def test_unshare_deletes_flat_accession_path(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.delete.return_value = make_response("", status_code=200)

        resp = service.unshare("XNAT_S00001", "PROJ02", primary_project="PROJ01")

        assert resp.status_code == 200
        mock_client.delete.assert_called_once_with("/data/subjects/XNAT_S00001/projects/PROJ02")

    def test_unshare_refuses_the_primary_project(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", "PROJ01", primary_project="PROJ01")

        mock_client.delete.assert_not_called()

    def test_unshare_primary_check_ignores_case(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", "proj01", primary_project="PROJ01")

        mock_client.delete.assert_not_called()

    def test_unshare_refuses_empty_primary_project(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", "PROJ01", primary_project="")

        mock_client.delete.assert_not_called()

    def test_unshare_refuses_whitespace_only_primary_project(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", "PROJ01", primary_project="   ")

        mock_client.delete.assert_not_called()

    def test_unshare_primary_check_ignores_target_padding(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", " PROJ01 ", primary_project="PROJ01")

        mock_client.delete.assert_not_called()

    def test_unshare_primary_check_ignores_primary_padding(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        with pytest.raises(InputValidationError):
            service.unshare("XNAT_S00001", "PROJ01", primary_project=" PROJ01 ")

        mock_client.delete.assert_not_called()

    def test_list_shares_returns_result_rows(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"label": "SUB001", "ID": "PROJ01"},
                    {"label": "XNAT_S00001", "ID": "PROJ02"},
                ]
            }
        }

        rows = service.list_shares("XNAT_S00001")

        assert rows == [
            {"label": "SUB001", "ID": "PROJ01"},
            {"label": "XNAT_S00001", "ID": "PROJ02"},
        ]
        mock_client.get_json.assert_called_once_with("/data/subjects/XNAT_S00001/projects")


class TestSubjectVars:
    def _fields_document(self, fields: list[tuple[str, str]]) -> dict:
        return {
            "items": [
                {
                    "data_fields": {"ID": "XNAT_S00001", "label": "SUB001"},
                    "meta": {"xsi:type": "xnat:subjectData"},
                    "children": [
                        {
                            "field": "fields/field",
                            "items": [
                                {"data_fields": {"name": name, "field": value}, "children": []}
                                for name, value in fields
                            ],
                        }
                    ],
                }
            ]
        }

    def test_list_vars_flat_path(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.return_value = make_response(
            self._fields_document([("studytag", "phase1"), ("cohort", "A")])
        )

        rows = service.list_vars("XNAT_S00001")

        assert rows == [
            {"name": "studytag", "value": "phase1"},
            {"name": "cohort", "value": "A"},
        ]
        mock_client.get.assert_called_once_with(
            "/data/subjects/XNAT_S00001", params={"format": "json"}
        )

    def test_list_vars_project_scoped_path(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(self._fields_document([]))

        assert service.list_vars("SUB001", project="PROJ01") == []
        mock_client.get.assert_called_once_with(
            "/data/projects/PROJ01/subjects/SUB001", params={"format": "json"}
        )

    def test_list_vars_no_fields_child_returns_empty(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(
            {"items": [{"data_fields": {"ID": "XNAT_S00001"}, "meta": {}, "children": []}]}
        )

        assert service.list_vars("XNAT_S00001") == []

    def test_list_vars_null_field_value_stays_empty_not_the_word_none(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(
            {
                "items": [
                    {
                        "data_fields": {"ID": "XNAT_S00001"},
                        "meta": {},
                        "children": [
                            {
                                "field": "fields/field",
                                "items": [{"data_fields": {"name": "studytag", "field": None}}],
                            }
                        ],
                    }
                ]
            }
        )

        rows = service.list_vars("XNAT_S00001")

        assert rows == [{"name": "studytag", "value": ""}]
        assert "None" not in rows[0]["value"]

    def test_list_vars_not_found(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("resource", "/data/subjects/GONE")

        with pytest.raises(ResourceNotFoundError, match="subject not found: GONE"):
            service.list_vars("GONE")

    def test_set_vars_builds_prefixed_field_keys(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(self._fields_document([]))
        mock_client.put.return_value = make_response("", content_type="text/plain")

        service.set_vars("XNAT_S00001", {"studytag": "phase1", "cohort": "A"})

        mock_client.put.assert_called_once_with(
            "/data/subjects/XNAT_S00001",
            params={
                "xnat:subjectData/fields/field[name=studytag]/field": "phase1",
                "xnat:subjectData/fields/field[name=cohort]/field": "A",
            },
        )

    def test_set_vars_project_scoped_path(
        self, service: SubjectService, mock_client: MagicMock
    ) -> None:
        mock_client.get.return_value = make_response(self._fields_document([]))
        mock_client.put.return_value = make_response("", content_type="text/plain")

        service.set_vars("SUB001", {"studytag": "phase1"}, project="PROJ01")

        mock_client.put.assert_called_once_with(
            "/data/projects/PROJ01/subjects/SUB001",
            params={"xnat:subjectData/fields/field[name=studytag]/field": "phase1"},
        )
        mock_client.get.assert_called_once_with(
            "/data/projects/PROJ01/subjects/SUB001", params={"format": "json"}
        )

    # "trailing\n" is the non-obvious one: Python's `$` matches just
    # BEFORE a final newline, so a `^...$` regex checked with `.match()`
    # accepts it and the newline lands inside the XNAT query key.
    @pytest.mark.parametrize(
        "bad_name",
        ["", "has space", "has]bracket", "has=equals", "a/b", "trailing\n", "crlf\r\n"],
    )
    def test_set_vars_rejects_unsafe_field_names(
        self, service: SubjectService, mock_client: MagicMock, bad_name: str
    ) -> None:
        with pytest.raises(InputValidationError):
            service.set_vars("XNAT_S00001", {bad_name: "value"})
        mock_client.put.assert_not_called()

    def test_set_vars_not_found(self, service: SubjectService, mock_client: MagicMock) -> None:
        mock_client.get.side_effect = ResourceNotFoundError("resource", "/data/subjects/GONE")

        with pytest.raises(ResourceNotFoundError, match="subject not found: GONE"):
            service.set_vars("GONE", {"k": "v"})
        mock_client.put.assert_not_called()
