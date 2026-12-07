from __future__ import annotations

from typing import Any
from unittest.mock import ANY, MagicMock

from conftest import AuthenticatedCLI


def _wire(client: MagicMock, rows: Any, statuses: dict[str, str] | None = None) -> None:
    """Serve ``rows`` as the experiment listing; a rename PUT starts a workflow tagged with it."""
    landed: dict[str, tuple[int, str]] = {}

    def put(path: str, **kwargs: Any) -> None:
        landed[path.rsplit("/", 1)[1]] = (100 + len(landed), kwargs["params"]["event_reason"])

    def get_json(path: str, **_: object) -> Any:
        if not path.endswith("/history"):
            return rows
        exp_id = path.split("/")[3]
        if exp_id not in landed:
            return {"events": []}
        event_id, reason = landed[exp_id]
        status = (statuses or {}).get(exp_id, "Complete")
        return {
            "events": [
                {
                    "event_action": "Renamed",
                    "event_id": event_id,
                    "event_reason": reason,
                    "event_status": status,
                }
            ]
        }

    client.put.side_effect = put
    client.get_json.side_effect = get_json


def _row(exp_id: str, label: str, *, date: str = "2024-01-01") -> dict:
    return {
        "ID": exp_id,
        "label": label,
        "subject_label": "SUB01",
        "xsiType": "xnat:mrsessiondata",
        "date": date,
        "time": "",
        "insert_date": "",
        "insert_time": "",
    }


class TestSessionNormalizeLabels:
    def test_happy_path_renames_and_prints_summary(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        _wire(authenticated_cli.client, [_row("E1", "OLD1")])

        result = authenticated_cli.invoke(["session", "normalize-labels", "-P", "PROJ", "--yes"])

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_called_once_with(
            "/data/experiments/E1",
            params={"label": "SUB01_01_SE01_MR", "event_reason": ANY},
            timeout=14400,
            max_retries=0,
        )
        assert "OLD1 -> SUB01_01_SE01_MR" in result.output
        assert "Renamed 1 experiment label" in result.output

    def test_subject_pattern_skips_nonmatching_subjects(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        kept = _row("E1", "OLD1")
        excluded = dict(_row("E2", "OLD2"), subject_label="pilot1")
        _wire(authenticated_cli.client, [kept, excluded])

        result = authenticated_cli.invoke(
            ["session", "normalize-labels", "-P", "PROJ", "--subject-pattern", "^SUB", "--yes"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_called_once_with(
            "/data/experiments/E1",
            params={"label": "SUB01_01_SE01_MR", "event_reason": ANY},
            timeout=14400,
            max_retries=0,
        )
        assert "OLD2" not in result.output

    def test_declined_confirmation_no_mutation(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = [_row("E1", "OLD1")]

        result = authenticated_cli.invoke(
            ["session", "normalize-labels", "-P", "PROJ"], input="n\n"
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_dry_run_previews_without_put(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = [_row("E1", "OLD1")]

        result = authenticated_cli.invoke(
            ["session", "normalize-labels", "-P", "PROJ", "--dry-run"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_not_called()
        assert "OLD1 -> SUB01_01_SE01_MR" in result.output

    def test_no_op_when_all_labels_already_correct(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get_json.return_value = [_row("E1", "SUB01_01_SE01_MR")]

        result = authenticated_cli.invoke(["session", "normalize-labels", "-P", "PROJ", "--yes"])

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_not_called()
        assert "Renamed 0 experiment label" in result.output

    def test_failed_rename_exits_nonzero(self, authenticated_cli: AuthenticatedCLI) -> None:
        _wire(authenticated_cli.client, [_row("E1", "OLD1")])
        authenticated_cli.client.put.side_effect = RuntimeError("boom")

        result = authenticated_cli.invoke(["session", "normalize-labels", "-P", "PROJ", "--yes"])

        assert result.exit_code != 0
        assert "boom" in result.output

    def test_unconfirmed_rename_stops_the_run_and_exits_nonzero(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        _wire(
            authenticated_cli.client,
            [_row("E1", "OLD1"), _row("E2", "OLD2", date="2024-02-01")],
            statuses={"E1": "In Progress"},
        )

        result = authenticated_cli.invoke(["session", "normalize-labels", "-P", "PROJ", "--yes"])

        assert result.exit_code == 1
        authenticated_cli.client.put.assert_called_once()
        assert "Not confirmed finished on XNAT, so the run stopped:" in result.output
        assert "OLD1 -> SUB01_01_SE01_MR: rename of E1" in result.output
        assert "Not started (1); run again once XNAT finishes:" in result.output
        assert result.output.rstrip().endswith("OLD2 -> SUB01_02_SE01_MR")

    def test_malformed_body_fails_instead_of_renamed_zero(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get_json.return_value = {"message": "plugin disabled"}

        result = authenticated_cli.invoke(["session", "normalize-labels", "-P", "PROJ", "--yes"])

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()
