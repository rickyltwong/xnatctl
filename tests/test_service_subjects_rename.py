"""SubjectService.rename_batch and rename_pattern share the CLI's rename engine."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from conftest import make_response

from xnatctl.core.exceptions import InputValidationError, OperationError, ResourceNotFoundError
from xnatctl.services.experiment_history import UnconfirmedChangeError
from xnatctl.services.subjects import SubjectService

_MERGED = {"experiments_moved": 2, "source_deleted": True}


def _service(*labels: str) -> tuple[SubjectService, MagicMock]:
    client = MagicMock()
    client.base_url = "https://xnat.example.org"
    client.get_json.return_value = {
        "ResultSet": {"Result": [{"ID": f"S{i}", "label": label} for i, label in enumerate(labels)]}
    }
    client.put.return_value = make_response({})
    return SubjectService(client), client


def _put_labels(client: MagicMock) -> list[tuple[str, str]]:
    return [
        (c.args[0].rsplit("/", 1)[-1], c.kwargs["params"]["label"])
        for c in client.put.call_args_list
    ]


def test_pattern_must_match_the_whole_label() -> None:
    service, client = _service("SUB1", "SUB1_extra")

    result = service.rename_pattern("P1", r"SUB(\d)", "SUBJ{1}")

    assert result["renamed"] == [{"from": "SUB1", "to": "SUBJ1"}]
    assert _put_labels(client) == [("SUB1", "SUBJ1")]


def test_pattern_template_fills_the_project() -> None:
    service, client = _service("001")

    result = service.rename_pattern("P1", r"(\d+)", "{project}_{1}")

    assert result["renamed"] == [{"from": "001", "to": "P1_001"}]


def test_an_invalid_target_label_is_skipped_without_a_request() -> None:
    service, client = _service("SUB1")

    result = service.rename_pattern("P1", r"(.+)", "bad/{1}")

    assert [s["label"] for s in result["skipped"]] == ["SUB1"]
    assert result["skipped"][0]["reason"].startswith("invalid target label:")
    client.put.assert_not_called()


def test_a_label_already_in_the_project_is_merged_into() -> None:
    service, client = _service("SUB1_v1", "SUB1")

    with patch.object(SubjectService, "merge_subjects", return_value=_MERGED) as merge:
        result = service.rename_pattern("P1", r"(SUB\d)_v\d", "{1}")

    merge.assert_called_once_with(
        project="P1", source_label="SUB1_v1", target_label="SUB1", dry_run=False
    )
    assert result["merged"] == [{"from": "SUB1_v1", "to": "SUB1"}]
    client.put.assert_not_called()


def test_two_sources_of_one_new_label_rename_then_merge() -> None:
    service, client = _service("A_v1", "A_v2")

    with patch.object(SubjectService, "merge_subjects", return_value=_MERGED) as merge:
        result = service.rename_pattern("P1", r"(A)_v\d", "{1}")

    assert result["renamed"] == [{"from": "A_v1", "to": "A"}]
    assert result["merged"] == [{"from": "A_v2", "to": "A"}]
    assert _put_labels(client) == [("A_v1", "A")]
    merge.assert_called_once()


def test_dry_run_reports_the_rename_then_merge_it_would_do() -> None:
    service, client = _service("A_v1", "A_v2")

    with patch.object(SubjectService, "merge_subjects") as merge:
        result = service.rename_pattern("P1", r"(A)_v\d", "{1}", dry_run=True)

    assert result["dry_run"] is True
    assert result["renamed"] == [{"from": "A_v1", "to": "A"}]
    assert result["merged"] == [{"from": "A_v2", "to": "A"}]
    client.put.assert_not_called()
    merge.assert_not_called()


def test_a_failed_merge_is_recorded_and_the_next_subject_still_runs() -> None:
    service, client = _service("A_v1", "A", "B_v1")

    with patch.object(SubjectService, "merge_subjects", side_effect=RuntimeError("boom")):
        result = service.rename_pattern("P1", r"([AB])_v\d", "{1}")

    assert result["errors"] == [{"label": "A_v1", "error": "merge into A failed: boom"}]
    assert result["renamed"] == [{"from": "B_v1", "to": "B"}]


def test_an_unconfirmed_merge_stops_the_run() -> None:
    service, client = _service("A_v1", "A", "B_v1")
    unconfirmed = UnconfirmedChangeError("merge", "cannot confirm the move of E1")

    with patch.object(SubjectService, "merge_subjects", side_effect=unconfirmed):
        with pytest.raises(UnconfirmedChangeError):
            service.rename_pattern("P1", r"([AB])_v\d", "{1}")

    client.put.assert_not_called()


def test_a_label_that_already_matches_is_skipped() -> None:
    service, client = _service("SUB1")

    result = service.rename_pattern("P1", r"(SUB1)", "{1}")

    assert result["skipped"] == [{"label": "SUB1", "reason": "already matches"}]
    client.put.assert_not_called()


def test_an_invalid_regex_is_refused() -> None:
    service, _ = _service("SUB1")

    with pytest.raises(InputValidationError, match="Invalid regex pattern"):
        service.rename_pattern("P1", "[invalid", "{1}")


def test_batch_skips_a_missing_subject_and_merges_into_an_existing_one() -> None:
    service, client = _service("SUB1", "SUB2", "SUB3")
    mapping = {"NOSUCH": "X", "SUB1": "SUB2", "SUB3": "SUB9"}

    with patch.object(SubjectService, "merge_subjects", return_value=_MERGED) as merge:
        result = service.rename_batch("P1", mapping)

    assert result["skipped"] == [{"label": "NOSUCH", "reason": "not found"}]
    assert result["merged"] == [{"from": "SUB1", "to": "SUB2"}]
    assert result["renamed"] == [{"from": "SUB3", "to": "SUB9"}]
    merge.assert_called_once()
    assert _put_labels(client) == [("SUB3", "SUB9")]


def test_a_label_vacated_earlier_in_the_run_is_renamed_into_not_merged() -> None:
    service, client = _service("A", "B")

    with patch.object(SubjectService, "merge_subjects") as merge:
        result = service.rename_batch("P1", {"B": "C", "A": "B"})

    assert result["renamed"] == [{"from": "B", "to": "C"}, {"from": "A", "to": "B"}]
    assert _put_labels(client) == [("B", "C"), ("A", "B")]
    merge.assert_not_called()


def test_dry_run_follows_a_label_an_earlier_entry_creates() -> None:
    service, client = _service("A")

    result = service.rename_batch("P1", {"A": "B", "B": "C"}, dry_run=True)

    assert result["renamed"] == [{"from": "A", "to": "B"}, {"from": "B", "to": "C"}]
    assert result["skipped"] == []
    client.put.assert_not_called()


def test_an_accession_id_key_is_not_a_label() -> None:
    service, client = _service("SUB1")

    result = service.rename_batch("P1", {"S0": "NEW"})

    assert result["skipped"] == [{"label": "S0", "reason": "not found"}]
    client.put.assert_not_called()


@pytest.mark.parametrize(
    ("label", "target", "reason"),
    [
        ("NOSUCH", "bad/label", "not found"),
        ("NOSUCH", 7, "not found"),
        ("SUB1", 7, "invalid target label: must be a string"),
        ("bad?label", "bad?label", "already matches"),
    ],
    ids=["missing-invalid", "missing-not-string", "not-string", "same-invalid"],
)
def test_the_first_reason_to_skip_is_the_one_reported(
    label: str, target: object, reason: str
) -> None:
    service, client = _service("SUB1", "bad?label")
    run = service.rename_run("P1")

    run.apply(label, target)

    assert run.skipped == [(label, reason)]
    client.put.assert_not_called()


def test_a_label_vacated_by_a_merge_is_renamed_into() -> None:
    service, client = _service("A", "B", "X")

    with patch.object(SubjectService, "merge_subjects", return_value=_MERGED) as merge:
        result = service.rename_batch("P1", {"A": "B", "X": "A"})

    assert result["merged"] == [{"from": "A", "to": "B"}]
    assert result["renamed"] == [{"from": "X", "to": "A"}]
    merge.assert_called_once()
    assert _put_labels(client) == [("X", "A")]


def test_a_capture_group_that_did_not_match_fills_in_empty() -> None:
    service, client = _service("SUB1")

    result = service.rename_pattern("P1", r"SUB(\d)(_v\d)?", "S{1}{2}")

    assert result["renamed"] == [{"from": "SUB1", "to": "S1"}]


def test_the_run_covers_each_labelled_subject_once() -> None:
    client = MagicMock()
    client.base_url = "https://xnat.example.org"
    client.get_json.return_value = {
        "ResultSet": {
            "Result": [
                {"ID": "S0", "label": "SUB1_v1"},
                {"ID": "S1", "label": ""},
                {"ID": "S2"},
                {"ID": "S3", "label": "SUB1_v1"},
            ]
        }
    }
    client.put.return_value = make_response({})
    service = SubjectService(client)

    assert service.rename_run("P1").subject_labels == ("SUB1_v1",)

    result = service.rename_pattern("P1", r"(SUB\d)_v1", "{1}")

    assert result["renamed"] == [{"from": "SUB1_v1", "to": "SUB1"}]
    assert result["skipped"] == []
    assert client.put.call_count == 1


def test_a_stopped_run_changes_nothing_more() -> None:
    service, client = _service("A_v1", "A", "B_v1")
    run = service.rename_run("P1")
    unconfirmed = UnconfirmedChangeError("merge", "cannot confirm the move of E1")

    with patch.object(SubjectService, "merge_subjects", side_effect=unconfirmed):
        with pytest.raises(UnconfirmedChangeError):
            run.apply("A_v1", "A")

    with pytest.raises(OperationError, match="stopped at A_v1"):
        run.apply("B_v1", "B")
    client.put.assert_not_called()


def test_batch_dry_run_changes_nothing() -> None:
    service, client = _service("SUB1")

    result = service.rename_batch("P1", {"SUB1": "SUB_NEW"}, dry_run=True)

    assert result == {
        "renamed": [{"from": "SUB1", "to": "SUB_NEW"}],
        "merged": [],
        "skipped": [],
        "errors": [],
        "dry_run": True,
    }
    client.put.assert_not_called()


def test_a_refused_rename_ends_the_run() -> None:
    service, client = _service("SUB1", "SUB2")
    client.put.side_effect = ResourceNotFoundError("subject", "SUB1")

    with pytest.raises(ResourceNotFoundError):
        service.rename_batch("P1", {"SUB1": "NEW1", "SUB2": "NEW2"})

    assert client.put.call_count == 1
