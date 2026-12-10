from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from conftest import AuthenticatedCLI, config_seam, core_config_seam, make_response

from xnatctl.cli.main import cli
from xnatctl.core.config import Config, Profile
from xnatctl.core.exceptions import OperationError, ResourceNotFoundError, ServerError
from xnatctl.services.experiment_history import UnconfirmedChangeError


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _mock_config() -> Config:
    return Config(
        default_profile="default",
        profiles={
            "default": Profile(
                url="https://xnat.example.org",
                username="testuser",
                password="testpass",
                verify_ssl=False,
                default_project="TESTPROJ",
            )
        },
    )


def _mock_client() -> MagicMock:
    client = MagicMock()
    client.is_authenticated = True
    client.base_url = "https://xnat.example.org"
    client.whoami.return_value = {"username": "testuser"}
    return client


class TestSubjectList:
    def test_subject_list_with_project(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {"ID": "XNAT_S001", "label": "SUB001", "src": ""},
                        {"ID": "XNAT_S002", "label": "SUB002", "src": ""},
                    ]
                }
            },
            {"ResultSet": {"Result": [{"ID": "EXP1"}]}},
            {"ResultSet": {"Result": [{"ID": "EXP2"}, {"ID": "EXP3"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "list", "--project", "TESTPROJ"])

        assert result.exit_code == 0
        assert "SUB001" in result.output

    def test_subject_list_shows_a_failed_count_as_unknown_and_goes_on(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {"ID": "XNAT_S001", "label": "SUB001", "src": ""},
                        {"ID": "XNAT_S002", "label": "SUB002", "src": ""},
                    ]
                }
            },
            AttributeError("malformed row"),
            {"ResultSet": {"Result": [{"ID": "EXP2"}, {"ID": "EXP3"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli, ["subject", "list", "--project", "TESTPROJ", "-o", "json"]
                    )

        assert result.exit_code == 0, result.output
        assert [row["sessions"] for row in json.loads(result.stdout)] == ["?", 2]

    def test_subject_list_uses_default_project(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001", "src": ""}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "list"])

        assert result.exit_code == 0

    def test_subject_list_no_project_no_default(self, runner: CliRunner) -> None:
        client = _mock_client()
        cfg = Config(
            default_profile="default",
            profiles={
                "default": Profile(
                    url="https://xnat.example.org",
                    username="testuser",
                    password="testpass",
                    verify_ssl=False,
                )
            },
        )

        with core_config_seam(cfg):
            with config_seam(cfg):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "list"])

        assert result.exit_code != 0
        assert "Project required" in result.output or "Project required" in result.stderr

    def test_subject_list_quiet(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001", "src": ""},
                    {"ID": "XNAT_S002", "label": "SUB002", "src": ""},
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "list", "-P", "TESTPROJ", "--quiet"])

        assert result.exit_code == 0
        assert "SUB001" in result.output

    def test_subject_list_with_filter(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001", "src": ""},
                    {"ID": "XNAT_S002", "label": "CTL001", "src": ""},
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "list",
                            "-P",
                            "TESTPROJ",
                            "--filter",
                            "label:SUB*",
                            "--quiet",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001" in result.output
        assert "CTL001" not in result.output

    def test_subject_list_sort_by_sessions_sees_the_enriched_field(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {"ID": "XNAT_S001", "label": "SUB001", "src": ""},
                        {"ID": "XNAT_S002", "label": "SUB002", "src": ""},
                    ]
                }
            },
            {"ResultSet": {"Result": [{"ID": "E1"}, {"ID": "E2"}]}},
            {
                "ResultSet": {
                    "Result": [{"ID": f"E{i}"} for i in range(5)],
                }
            },
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "list",
                            "-P",
                            "TESTPROJ",
                            "--sort-by",
                            "sessions:desc",
                            "-o",
                            "json",
                        ],
                    )

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert [r["label"] for r in rows] == ["SUB002", "SUB001"]
        assert [r["sessions"] for r in rows] == [5, 2]

    def test_subject_list_narrow_filter_on_large_project_still_gets_session_counts(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        base_rows = {
            "ResultSet": {
                "Result": [
                    {"ID": f"XNAT_S{i:03d}", "label": f"SUB{i:03d}", "src": ""} for i in range(60)
                ]
            }
        }

        def get_json_side_effect(path: str, **kwargs: object) -> dict:
            if "/experiments" in path:
                return {"ResultSet": {"Result": [{"ID": "E1"}]}}
            return base_rows

        client.get_json.side_effect = get_json_side_effect

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "list",
                            "-P",
                            "TESTPROJ",
                            "--filter",
                            "label:SUB00*",
                            "-o",
                            "json",
                        ],
                    )

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert len(rows) == 10
        assert all(r["sessions"] == 1 for r in rows)

    def test_subject_list_filter_by_sessions_on_large_project_raises_clear_error(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": f"XNAT_S{i:03d}", "label": f"SUB{i:03d}", "src": ""} for i in range(60)
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "list", "-P", "TESTPROJ", "--filter", "sessions:5"],
                    )

        assert result.exit_code != 0
        assert "50 or fewer" in result.output

    def test_subject_list_large_project_drops_sessions_column_with_note(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": f"XNAT_S{i:03d}", "label": f"SUB{i:03d}", "src": ""} for i in range(60)
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "list", "-P", "TESTPROJ", "-o", "json"])

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert len(rows) == 60
        assert all("sessions" not in r for r in rows)
        assert "session counts omitted" in result.output
        assert "60" in result.output

    def test_subject_list_mixed_label_filter_and_sessions_sort_narrows_first(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        base_rows = {
            "ResultSet": {
                "Result": [
                    {"ID": f"XNAT_S{i:03d}", "label": f"SUB{i:03d}", "src": ""} for i in range(60)
                ]
            }
        }

        def get_json_side_effect(path: str, **kwargs: object) -> dict:
            if "/experiments" in path:
                return {"ResultSet": {"Result": [{"ID": "E1"}]}}
            return base_rows

        client.get_json.side_effect = get_json_side_effect

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "list",
                            "-P",
                            "TESTPROJ",
                            "--filter",
                            "label:SUB00*",
                            "--sort-by",
                            "sessions",
                            "-o",
                            "json",
                        ],
                    )

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert len(rows) == 10
        assert all(r["sessions"] == 1 for r in rows)


class TestSubjectShow:
    def test_subject_show_items_response(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "items": [
                    {
                        "data_fields": {
                            "ID": "XNAT_S001",
                            "label": "SUB001",
                            "project": "TESTPROJ",
                        }
                    }
                ]
            },
            {
                "ResultSet": {
                    "Result": [
                        {"ID": "EXP1", "label": "SESSION1"},
                    ]
                }
            },
            {"ResultSet": {"Result": [{"ID": "TESTPROJ", "label": "SUB001"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "show", "SUB001", "-P", "TESTPROJ"])

        assert result.exit_code == 0
        assert "SUB001" in result.output

    def test_subject_show(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {"ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}},
            {
                "ResultSet": {
                    "Result": [
                        {"ID": "EXP1", "label": "SESSION1"},
                    ]
                }
            },
            {"ResultSet": {"Result": [{"ID": "TESTPROJ", "label": "SUB001"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "show", "SUB001", "-P", "TESTPROJ"])

        assert result.exit_code == 0
        assert "SUB001" in result.output

    def test_subject_show_sessions_listing_failure_is_not_silent(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {"ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}},
            ServerError(500, "GET", "/data/projects/TESTPROJ/subjects/XNAT_S001/experiments"),
            {"ResultSet": {"Result": [{"ID": "TESTPROJ", "label": "SUB001"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "show", "SUB001", "-P", "TESTPROJ"])

        assert result.exit_code == 0
        assert "Warning: could not list sessions" in result.output

    def test_subject_show_not_found(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "show", "NOSUB", "-P", "TESTPROJ"])

        assert result.exit_code != 0


class TestSubjectDelete:
    def test_subject_delete_dry_run(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "SUB001",
                            "-P",
                            "TESTPROJ",
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "Would delete" in result.output
        client.delete.assert_not_called()

    def test_subject_delete_with_yes(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        client.delete.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "SUB001",
                            "-P",
                            "TESTPROJ",
                            "--yes",
                        ],
                    )

        assert result.exit_code == 0
        assert "Deleted" in result.output
        client.delete.assert_called_once()

    def test_subject_delete_failure(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "Server error"
        client.delete.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "SUB001",
                            "-P",
                            "TESTPROJ",
                            "--yes",
                        ],
                    )

        assert result.exit_code != 0

    def test_subject_delete_prompt_abort_no_mutation(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "SUB001", "-P", "TESTPROJ"],
                        input="n\n",
                    )

        assert result.exit_code != 0
        client.delete.assert_not_called()

    def test_subject_delete_raises_service_error(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.delete_raw",
                        side_effect=ResourceNotFoundError("Subject", "SUB001"),
                    ):
                        result = runner.invoke(
                            cli,
                            ["subject", "delete", "SUB001", "-P", "TESTPROJ", "--yes"],
                        )

        assert result.exit_code != 0
        assert "not found" in result.output.lower()


class TestSubjectDeleteBatch:
    def test_batch_stdin_deletes_each_id(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        client.delete.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "-P", "TESTPROJ", "--batch", "-", "--yes"],
                        input="SUB001\nSUB002\n",
                    )

        assert result.exit_code == 0
        assert client.delete.call_count == 2
        urls = [c.args[0] for c in client.delete.call_args_list]
        assert any("SUB001" in u for u in urls)
        assert any("SUB002" in u for u in urls)

    def test_batch_json_array_file(self, runner: CliRunner, tmp_path: Path) -> None:
        batch_file = tmp_path / "ids.json"
        batch_file.write_text('["SUB001", "SUB002"]')
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        client.delete.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "-P",
                            "TESTPROJ",
                            "--batch",
                            str(batch_file),
                            "--yes",
                        ],
                    )

        assert result.exit_code == 0
        assert client.delete.call_count == 2

    def test_batch_dry_run_lists_each_id_without_deleting(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        batch_file = tmp_path / "ids.txt"
        batch_file.write_text("SUB001\nSUB002\n")
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "-P",
                            "TESTPROJ",
                            "--batch",
                            str(batch_file),
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001" in result.output
        assert "SUB002" in result.output
        client.delete.assert_not_called()

    def test_batch_partial_failure_exits_nonzero(self, runner: CliRunner) -> None:
        client = _mock_client()
        ok = MagicMock(status_code=200)
        bad = MagicMock(status_code=500, text="server error")
        client.delete.side_effect = [ok, bad]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "-P", "TESTPROJ", "--batch", "-", "--yes"],
                        input="SUB001\nSUB002\n",
                    )

        assert result.exit_code != 0
        assert client.delete.call_count == 2

    def test_batch_continues_past_a_raising_id(self, runner: CliRunner) -> None:
        client = _mock_client()
        ok = MagicMock(status_code=200)
        client.delete.side_effect = [
            ok,
            ResourceNotFoundError("subject", "SUB002"),
            ok,
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "-P", "TESTPROJ", "--batch", "-", "--yes"],
                        input="SUB001\nSUB002\nSUB003\n",
                    )

        assert client.delete.call_count == 3
        assert result.exit_code != 0
        assert "SUB002" in result.output
        urls = [c.args[0] for c in client.delete.call_args_list]
        assert any("SUB003" in u for u in urls)

    def test_neither_subject_id_nor_batch_is_usage_error(self, runner: CliRunner) -> None:
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=_mock_client()):
                    result = runner.invoke(cli, ["subject", "delete", "-P", "TESTPROJ", "--yes"])

        assert result.exit_code != 0
        assert "provide SUBJECT_ID or --batch" in result.output

    def test_both_subject_id_and_batch_is_usage_error(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        batch_file = tmp_path / "ids.txt"
        batch_file.write_text("SUB002\n")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=_mock_client()):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "SUB001",
                            "-P",
                            "TESTPROJ",
                            "--batch",
                            str(batch_file),
                            "--yes",
                        ],
                    )

        assert result.exit_code != 0
        assert "not both" in result.output

    def test_batch_dash_empty_stdin_does_not_delete_positional_subject(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "delete",
                            "SUB001",
                            "-P",
                            "TESTPROJ",
                            "--batch",
                            "-",
                            "--yes",
                        ],
                        input="",
                    )

        assert result.exit_code != 0
        client.delete.assert_not_called()

    def test_batch_validates_all_ids_before_deleting_any(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock(status_code=200)
        client.delete.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "-P", "TESTPROJ", "--batch", "-", "--yes"],
                        input="SUB001\nbad/id\n",
                    )

        assert result.exit_code != 0
        client.delete.assert_not_called()

    def test_batch_dash_without_yes_or_dry_run_is_usage_error(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "delete", "-P", "TESTPROJ", "--batch", "-"],
                        input="SUB001\n",
                    )

        assert result.exit_code != 0
        assert "requires --yes or --dry-run" in result.output
        client.delete.assert_not_called()


class TestSubjectRename:
    def test_rename_requires_a_method(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["subject", "rename", "-P", "TESTPROJ"])

        assert result.exit_code != 0
        assert "Must provide" in result.output

    def test_rename_rejects_multiple_methods(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"OLD": "NEW"}))
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(json.dumps({"patterns": []}))

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--patterns-file",
                            str(patterns_file),
                            "--mapping",
                            str(mapping_file),
                        ],
                    )

        assert result.exit_code != 0
        assert "only one of" in result.output.lower()
        client.put.assert_not_called()

    def test_rename_mapping_dry_run_no_mutation(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB001_new"}))
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--mapping",
                            str(mapping_file),
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001 -> SUB001_new" in result.output
        client.put.assert_not_called()

    def test_rename_mapping_applies_rename(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB001_new"}))
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }
        client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--mapping",
                            str(mapping_file),
                        ],
                    )

        assert result.exit_code == 0
        assert "Renamed: 1" in result.output
        client.put.assert_called_once()

    def test_rename_mapping_merges_into_existing_target(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB002"}))
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001"},
                    {"ID": "XNAT_S002", "label": "SUB002"},
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        return_value={"experiments_moved": 3, "source_deleted": True},
                    ) as mock_merge:
                        result = runner.invoke(
                            cli,
                            [
                                "subject",
                                "rename",
                                "-P",
                                "TESTPROJ",
                                "--mapping",
                                str(mapping_file),
                            ],
                        )

        assert result.exit_code == 0
        assert "Merged: 1" in result.output
        mock_merge.assert_called_once_with(
            project="TESTPROJ", source_label="SUB001", target_label="SUB002", dry_run=False
        )

    def test_an_unconfirmed_merge_stops_the_batch_and_exits_nonzero(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB002", "SUB002": "SUB003"}))
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001"},
                    {"ID": "XNAT_S002", "label": "SUB002"},
                    {"ID": "XNAT_S003", "label": "SUB003"},
                ]
            }
        }
        unconfirmed = UnconfirmedChangeError(
            "merge", "subject change of E1 is not confirmed finished after 14400s"
        )

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        side_effect=unconfirmed,
                    ) as mock_merge:
                        result = runner.invoke(
                            cli,
                            ["subject", "rename", "-P", "TESTPROJ", "--mapping", str(mapping_file)],
                        )

        assert result.exit_code == 1
        mock_merge.assert_called_once()
        assert "Stopped at SUB001, so no later subject was changed" in result.output
        assert "Renamed: 0, Merged: 0" not in result.output

    def test_a_failed_merge_is_reported_as_failed_and_exits_nonzero(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB002", "SUB003": "SUB004"}))
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [{"ID": f"XNAT_S00{i}", "label": f"SUB00{i}"} for i in range(1, 5)]
            }
        }
        failed = OperationError(
            "merge", "subject change of E1 did not complete: {'Anonymization 101': 'failed'}"
        )

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        side_effect=[failed, {"experiments_moved": 1, "source_deleted": True}],
                    ) as mock_merge:
                        result = runner.invoke(
                            cli,
                            ["subject", "rename", "-P", "TESTPROJ", "--mapping", str(mapping_file)],
                        )

        assert result.exit_code == 1
        assert mock_merge.call_count == 2
        assert "Failed (1):" in result.output
        assert "SUB001: merge into SUB002 failed:" in result.output
        assert "did not complete" in result.output
        assert "Merged (1):" in result.output
        assert "Skipped" not in result.output
        assert "Renamed: 0, Merged: 1" not in result.output

    def test_a_failed_merge_is_still_reported_when_a_later_rename_errors(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": "SUB002", "SUB003": "SUB009"}))
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [{"ID": f"XNAT_S00{i}", "label": f"SUB00{i}"} for i in range(1, 4)]
            }
        }
        client.put.side_effect = ResourceNotFoundError("subject", "SUB003")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        side_effect=OperationError("merge", "subject change of E1 failed"),
                    ):
                        result = runner.invoke(
                            cli,
                            ["subject", "rename", "-P", "TESTPROJ", "--mapping", str(mapping_file)],
                        )

        assert result.exit_code != 0
        assert "Failed (1):" in result.output
        assert "SUB001: merge into SUB002 failed: subject change of E1 failed" in result.output

    def test_rename_mapping_skips_missing_and_same_label(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"NOSUCH": "TARGET", "SUB001": "SUB001"}))
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--mapping",
                            str(mapping_file),
                        ],
                    )

        assert result.exit_code == 0
        assert "Skipped (2)" in result.output
        assert "not found" in result.output
        assert "SUB001: already matches" in result.output

    def test_rename_pattern_to_template(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001_visit1"}]}
        }
        client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--pattern",
                            r"^(\w+)_visit\d+$",
                            "--to",
                            "{1}",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001_visit1 -> SUB001" in result.output

    def test_rename_pattern_rejects_invalid_target_label(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--pattern",
                            r"^(.+)$",
                            "--to",
                            "bad/{1}",
                        ],
                    )

        assert result.exit_code == 0
        assert "invalid target label" in result.output
        client.put.assert_not_called()

    def test_rename_patterns_file_dry_run(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {
                    "patterns": [
                        {
                            "project": "TESTPROJ",
                            "match": r"^(\w+)_visit\d+$",
                            "to": "{1}",
                            "description": "collapse visits",
                        }
                    ]
                }
            )
        )
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001_visit1"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--patterns-file",
                            str(patterns_file),
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001_visit1 -> SUB001" in result.output
        assert "collapse visits" in result.output
        client.put.assert_not_called()

    def test_rename_patterns_file_infers_single_project(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {"patterns": [{"project": "OTHERPROJ", "match": r"^(\w+)$", "to": "{1}_renamed"}]}
            )
        )
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }
        cfg = Config(
            default_profile="default",
            profiles={
                "default": Profile(
                    url="https://xnat.example.org",
                    username="testuser",
                    password="testpass",
                    verify_ssl=False,
                )
            },
        )

        with core_config_seam(cfg):
            with config_seam(cfg):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "--patterns-file",
                            str(patterns_file),
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "SUB001 -> SUB001_renamed" in result.output

    def test_rename_patterns_file_ambiguous_projects_errors(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {
                    "patterns": [
                        {"project": "PROJA", "match": r"^(\w+)$", "to": "{1}_x"},
                        {"project": "PROJB", "match": r"^(\w+)$", "to": "{1}_y"},
                    ]
                }
            )
        )
        cfg = Config(
            default_profile="default",
            profiles={
                "default": Profile(
                    url="https://xnat.example.org",
                    username="testuser",
                    password="testpass",
                    verify_ssl=False,
                )
            },
        )

        with core_config_seam(cfg):
            with config_seam(cfg):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "rename", "--patterns-file", str(patterns_file)],
                    )

        assert result.exit_code != 0
        assert "multiple projects" in result.output.lower()

    def test_rename_patterns_file_bad_json_errors(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text("not json")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--patterns-file",
                            str(patterns_file),
                        ],
                    )

        assert result.exit_code != 0
        assert "Failed to load patterns file" in result.output

    def test_rename_patterns_file_no_match_for_project_errors(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps({"patterns": [{"project": "OTHER", "match": "^x$", "to": "y"}]})
        )
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--patterns-file",
                            str(patterns_file),
                        ],
                    )

        assert result.exit_code != 0
        assert "no patterns found" in result.output.lower()

    def test_rename_patterns_file_applies_merge_and_rename(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {
                    "patterns": [
                        {"project": "TESTPROJ", "match": r"^(\w+)_visit\d+$", "to": "{1}"},
                    ]
                }
            )
        )
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001_visit1"},
                    {"ID": "XNAT_S002", "label": "SUB002"},
                    {"ID": "XNAT_S003", "label": "SUB003_visit1"},
                ]
            }
        }
        client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        return_value={"experiments_moved": 2, "source_deleted": True},
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "subject",
                                "rename",
                                "-P",
                                "TESTPROJ",
                                "--patterns-file",
                                str(patterns_file),
                            ],
                        )

        assert result.exit_code == 0
        assert "Renamed: 2" in result.output

    def test_rename_patterns_file_reports_each_change_and_the_totals(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {
                    "patterns": [
                        {
                            "project": "TESTPROJ",
                            "match": r"^(\w+)_visit\d+$",
                            "to": "{1}",
                            "description": "drop visit",
                        },
                    ]
                }
            )
        )
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001_visit1"},
                    {"ID": "XNAT_S002", "label": "SUB002_visit1"},
                    {"ID": "XNAT_S003", "label": "SUB002"},
                    {"ID": "XNAT_S004", "label": "SUB003"},
                ]
            }
        }
        client.put.return_value = MagicMock(status_code=200)
        args = ["subject", "rename", "-P", "TESTPROJ", "--patterns-file", str(patterns_file)]

        for quiet in (False, True):
            with core_config_seam(_mock_config()):
                with config_seam(_mock_config()):
                    with patch("xnatctl.cli.common.XNATClient", return_value=client):
                        with patch(
                            "xnatctl.cli.subject.SubjectService.merge_subjects",
                            return_value={"experiments_moved": 3, "source_deleted": True},
                        ):
                            result = runner.invoke(cli, [*args, "-q"] if quiet else args)

            assert result.exit_code == 0
            assert "Renamed: 1, Merged: 1, Skipped: 0" in result.output
            per_item = [
                "  Renamed SUB001_visit1 -> SUB001 (drop visit)",
                "  Merged SUB002_visit1 -> SUB002 (3 experiments) (drop visit)",
            ]
            for line in per_item:
                assert (line in result.output) is not quiet

    def test_rename_mapping_skips_a_target_that_is_not_a_string(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        mapping_file = tmp_path / "mapping.json"
        mapping_file.write_text(json.dumps({"SUB001": 7}))
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"ID": "XNAT_S001", "label": "SUB001"}]}
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["subject", "rename", "-P", "TESTPROJ", "--mapping", str(mapping_file)],
                    )

        assert result.exit_code == 0
        assert "SUB001: invalid target label: must be a string" in result.output
        client.put.assert_not_called()

    def test_rename_dry_run_shows_the_merge_a_shared_new_label_causes(
        self, runner: CliRunner
    ) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001_visit1"},
                    {"ID": "XNAT_S002", "label": "SUB001_visit2"},
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "subject",
                            "rename",
                            "-P",
                            "TESTPROJ",
                            "--pattern",
                            r"^(\w+)_visit\d+$",
                            "--to",
                            "{1}",
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        assert "[DRY-RUN] Renamed (1):\n  SUB001_visit1 -> SUB001" in result.output
        assert "[DRY-RUN] Merged (1):\n  SUB001_visit2 -> SUB001" in result.output
        client.put.assert_not_called()

    def test_rename_patterns_file_merge_failure_fails_the_run(
        self, runner: CliRunner, tmp_path
    ) -> None:
        client = _mock_client()
        patterns_file = tmp_path / "patterns.json"
        patterns_file.write_text(
            json.dumps(
                {
                    "patterns": [
                        {"project": "TESTPROJ", "match": r"^(\w+)_visit\d+$", "to": "{1}"},
                    ]
                }
            )
        )
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "XNAT_S001", "label": "SUB001_visit1"},
                    {"ID": "XNAT_S002", "label": "SUB001"},
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.subject.SubjectService.merge_subjects",
                        side_effect=RuntimeError("boom"),
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "subject",
                                "rename",
                                "-P",
                                "TESTPROJ",
                                "--patterns-file",
                                str(patterns_file),
                            ],
                        )

        assert result.exit_code == 1
        assert "Failed (1):" in result.output
        assert "SUB001_visit1: merge into SUB001 failed: boom" in result.output
        assert "Skipped" not in result.output


def _resolved_subject_document(
    subject_id: str = "XNAT_S00001", label: str = "SUB001", project: str = "TESTPROJ"
) -> dict:
    return {
        "items": [
            {
                "data_fields": {"ID": subject_id, "label": label, "project": project},
                "meta": {"xsi:type": "xnat:subjectData"},
                "children": [],
            }
        ]
    }


class TestSubjectShare:
    def test_share_puts_flat_accession_path(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document()
        authenticated_cli.client.put.return_value = MagicMock(status_code=200)

        result = authenticated_cli.invoke(
            ["subject", "share", "SUB001", "--into", "OTHERPROJ", "--label", "SUB_SHARED", "--yes"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_called_once_with(
            "/data/subjects/XNAT_S00001/projects/OTHERPROJ", params={"label": "SUB_SHARED"}
        )

    def test_share_prompt_abort_no_mutation(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(
            ["subject", "share", "SUB001", "--into", "OTHERPROJ"], input="n\n"
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_share_dry_run_no_http_call(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document()

        result = authenticated_cli.invoke(
            ["subject", "share", "SUB001", "--into", "OTHERPROJ", "--dry-run"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_not_called()
        assert "DRY-RUN" in result.output

    def test_share_not_found(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.side_effect = ResourceNotFoundError("subject", "GONE")

        result = authenticated_cli.invoke(
            ["subject", "share", "GONE", "--into", "OTHERPROJ", "--yes"]
        )

        assert result.exit_code != 0
        assert "Subject not found: GONE" in result.output

    def test_share_rejects_invalid_label(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(
            ["subject", "share", "SUB001", "--into", "OTHERPROJ", "--label", "bad%label", "--yes"]
        )

        assert result.exit_code != 0
        assert "Invalid subject label" in result.output
        authenticated_cli.client.put.assert_not_called()


class TestSubjectUnshare:
    def test_unshare_deletes_flat_accession_path(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document()
        authenticated_cli.client.delete.return_value = MagicMock(status_code=200)

        result = authenticated_cli.invoke(
            ["subject", "unshare", "SUB001", "--from", "OTHERPROJ", "--yes"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.delete.assert_called_once_with(
            "/data/subjects/XNAT_S00001/projects/OTHERPROJ"
        )

    def test_unshare_dry_run_no_http_call(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document()

        result = authenticated_cli.invoke(
            ["subject", "unshare", "SUB001", "--from", "OTHERPROJ", "--dry-run"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.delete.assert_not_called()

    def test_unshare_from_primary_project_refused(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document(
            project="TESTPROJ"
        )

        result = authenticated_cli.invoke(
            ["subject", "unshare", "SUB001", "--from", "TESTPROJ", "--yes"]
        )

        assert result.exit_code != 0
        assert "primary project" in result.output
        authenticated_cli.client.delete.assert_not_called()

    def test_unshare_from_primary_project_refused_dry_run_agrees(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document(
            project="TESTPROJ"
        )

        result = authenticated_cli.invoke(
            ["subject", "unshare", "SUB001", "--from", "TESTPROJ", "--dry-run"]
        )

        assert result.exit_code != 0
        assert "primary project" in result.output
        assert "Would remove" not in result.output
        authenticated_cli.client.delete.assert_not_called()

    def test_unshare_from_primary_project_refused_with_padded_target(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get_json.return_value = _resolved_subject_document(
            project="TESTPROJ"
        )

        result = authenticated_cli.invoke(
            ["subject", "unshare", "SUB001", "--from", " TESTPROJ ", "--yes"]
        )

        assert result.exit_code != 0
        assert "primary project" in result.output
        authenticated_cli.client.delete.assert_not_called()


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

    def test_vars_table(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.return_value = make_response(
            self._fields_document([("studytag", "phase1")])
        )

        result = authenticated_cli.invoke(["subject", "vars", "SUB001"])

        assert result.exit_code == 0
        assert "studytag" in result.output
        assert "phase1" in result.output
        authenticated_cli.client.get.assert_called_once_with(
            "/data/projects/TESTPROJ/subjects/SUB001", params={"format": "json"}
        )

    def test_vars_json(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.return_value = make_response(
            self._fields_document([("studytag", "phase1")])
        )

        result = authenticated_cli.invoke(["subject", "vars", "SUB001", "-o", "json"])

        assert result.exit_code == 0
        assert json.loads(result.output) == [{"name": "studytag", "value": "phase1"}]

    def test_vars_quiet_emits_names(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.return_value = make_response(
            self._fields_document([("studytag", "phase1"), ("cohort", "A")])
        )

        result = authenticated_cli.invoke(["subject", "vars", "SUB001", "-q"])

        assert result.exit_code == 0
        assert result.output.strip().splitlines() == ["studytag", "cohort"]

    def test_vars_not_found(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.side_effect = ResourceNotFoundError("subject", "GONE")

        result = authenticated_cli.invoke(["subject", "vars", "GONE"])

        assert result.exit_code != 0
        assert "Subject not found: GONE" in result.output


class TestSubjectVarsSet:
    def _subject_document(self) -> dict:
        return {"items": [{"data_fields": {"ID": "XNAT_S00001", "label": "SUB001"}, "meta": {}}]}

    def test_set_single_pair(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.return_value = make_response(self._subject_document())
        authenticated_cli.client.put.return_value = MagicMock(status_code=200)

        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "studytag=phase1", "--yes"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.put.assert_called_once_with(
            "/data/projects/TESTPROJ/subjects/SUB001",
            params={"xnat:subjectData/fields/field[name=studytag]/field": "phase1"},
        )

    def test_set_multiple_pairs(self, authenticated_cli: AuthenticatedCLI) -> None:
        authenticated_cli.client.get.return_value = make_response(self._subject_document())
        authenticated_cli.client.put.return_value = MagicMock(status_code=200)

        result = authenticated_cli.invoke(
            [
                "subject",
                "vars",
                "set",
                "SUB001",
                "studytag=phase1",
                "cohort=A",
                "--yes",
            ]
        )

        assert result.exit_code == 0
        put_params = authenticated_cli.client.put.call_args[1]["params"]
        assert put_params == {
            "xnat:subjectData/fields/field[name=studytag]/field": "phase1",
            "xnat:subjectData/fields/field[name=cohort]/field": "A",
        }

    def test_set_no_pairs_is_usage_error(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(["subject", "vars", "set", "SUB001", "--yes"])

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_invalid_pair_is_usage_error(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "not-a-pair", "--yes"]
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_prompt_abort_no_mutation(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "studytag=phase1"], input="n\n"
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_dry_run_confirms_subject_exists_no_put(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get.return_value = make_response(self._subject_document())

        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "studytag=phase1", "--dry-run"]
        )

        assert result.exit_code == 0
        authenticated_cli.client.get.assert_called_once_with(
            "/data/projects/TESTPROJ/subjects/SUB001", params={"format": "json"}
        )
        authenticated_cli.client.put.assert_not_called()
        assert "DRY-RUN" in result.output

    def test_set_dry_run_nonexistent_subject_refused(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get.side_effect = ResourceNotFoundError("subject", "GONE")

        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "GONE", "studytag=phase1", "--dry-run"]
        )

        assert result.exit_code != 0
        assert "Would set" not in result.output
        authenticated_cli.client.put.assert_not_called()

    def test_set_execute_nonexistent_subject_refused(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        authenticated_cli.client.get.side_effect = ResourceNotFoundError("subject", "GONE")

        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "GONE", "studytag=phase1", "--yes"]
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_duplicate_key_is_usage_error(self, authenticated_cli: AuthenticatedCLI) -> None:
        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "studytag=one", "studytag=two", "--yes"]
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_dry_run_rejects_invalid_field_name(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "a/b=value", "--dry-run"]
        )

        assert result.exit_code != 0
        assert "custom variable name" in result.output
        authenticated_cli.client.put.assert_not_called()

    def test_set_subject_id_and_batch_mutually_exclusive(
        self, authenticated_cli: AuthenticatedCLI
    ) -> None:
        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "SUB001", "--batch", "-", "studytag=phase1", "--yes"],
            input="SUB002\n",
        )

        assert result.exit_code != 0
        authenticated_cli.client.put.assert_not_called()

    def test_set_batch_applies_to_every_id(
        self, authenticated_cli: AuthenticatedCLI, tmp_path: Path
    ) -> None:
        batch_file = tmp_path / "ids.txt"
        batch_file.write_text("SUB001\nSUB002\n")
        authenticated_cli.client.get.return_value = make_response(self._subject_document())
        authenticated_cli.client.put.return_value = MagicMock(status_code=200)

        result = authenticated_cli.invoke(
            ["subject", "vars", "set", "--batch", str(batch_file), "studytag=phase1", "--yes"]
        )

        assert result.exit_code == 0
        assert authenticated_cli.client.put.call_count == 2
        called_paths = {call.args[0] for call in authenticated_cli.client.put.call_args_list}
        assert called_paths == {
            "/data/projects/TESTPROJ/subjects/SUB001",
            "/data/projects/TESTPROJ/subjects/SUB002",
        }
