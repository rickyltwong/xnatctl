from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import click
import pytest
from click.testing import CliRunner
from conftest import config_seam, core_config_seam

from xnatctl.cli.main import cli
from xnatctl.core.config import Config, Profile
from xnatctl.core.exceptions import ResourceNotFoundError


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
            )
        },
    )


class TestProjectList:
    def test_project_list_top_level_list(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [
            {
                "ID": "PROJ1",
                "name": "Project One",
                "pi_lastname": "Smith",
                "description": "Test project",
            }
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "list"])

        assert result.exit_code == 0
        assert "PROJ1" in result.output

    def test_project_list_table(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "ID": "PROJ1",
                        "name": "Project One",
                        "pi_lastname": "Smith",
                        "description": "Test project",
                    },
                    {
                        "ID": "PROJ2",
                        "name": "Project Two",
                        "pi_lastname": "Jones",
                        "description": "",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "list"])

        assert result.exit_code == 0
        assert "PROJ1" in result.output

    def test_project_list_filter_and_limit(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {"ID": "PROJZ", "name": "Other", "pi_lastname": "", "description": ""},
                    {"ID": "PROJY", "name": "Another", "pi_lastname": "", "description": ""},
                ]
                + [
                    {"ID": f"PROJ{i}", "name": f"ABC{i}", "pi_lastname": "", "description": ""}
                    for i in range(3)
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli,
                        [
                            "project",
                            "list",
                            "--filter",
                            "name:ABC*",
                            "--limit",
                            "2",
                            "-o",
                            "json",
                        ],
                    )

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert [row["id"] for row in rows] == ["PROJ0", "PROJ1"]

    def test_project_list_json(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "ID": "PROJ1",
                        "name": "Project One",
                        "pi_lastname": "Smith",
                        "description": "Test project",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "list", "--output", "json"])

        assert result.exit_code == 0
        assert "PROJ1" in result.output

    def test_project_list_quiet(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "ID": "PROJ1",
                        "name": "Project One",
                        "pi_lastname": "",
                        "description": "",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "list", "--quiet"])

        assert result.exit_code == 0
        assert "PROJ1" in result.output

    def test_project_list_empty(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "list"])

        assert result.exit_code == 0


class TestProjectShow:
    def test_project_show_items_response(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.side_effect = [
            {
                "items": [
                    {
                        "data_fields": {
                            "ID": "PROJ1",
                            "name": "Project One",
                            "secondary_ID": "SEC01",
                        }
                    }
                ]
            },
            {"ResultSet": {"Result": [{"ID": "SUB1"}, {"ID": "SUB2"}]}},
            {"ResultSet": {"Result": [{"ID": "EXP1"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "show", "PROJ1"])

        assert result.exit_code == 0
        assert "SEC01" in result.output

    def test_project_show(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {
                            "ID": "PROJ1",
                            "name": "Project One",
                            "secondary_ID": "",
                            "pi_lastname": "Smith",
                            "description": "A test project",
                            "accessibility": "private",
                        }
                    ]
                }
            },
            {"ResultSet": {"Result": [{"ID": "SUB1"}, {"ID": "SUB2"}]}},
            {"ResultSet": {"Result": [{"ID": "EXP1"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "show", "PROJ1"])

        assert result.exit_code == 0
        assert "PROJ1" in result.output

    def test_project_show_not_found(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "show", "NONEXIST"])

        assert result.exit_code != 0


class TestProjectCreate:
    def _client(self, *, exists: bool) -> MagicMock:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        found = MagicMock()
        found.json.return_value = {"ResultSet": {"Result": [{"ID": "NEWPROJ"}]}}
        if exists:
            mock_client.get.return_value = found
        else:
            current = MagicMock(text="protected")
            mock_client.get.side_effect = [
                ResourceNotFoundError("resource", "/data/projects/NEWPROJ"),
                current,
                found,
            ]
        mock_client.put.return_value = MagicMock(headers={"content-type": "text/plain"})
        return mock_client

    def _invoke(self, runner: CliRunner, mock_client: MagicMock, *args: str) -> Any:
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    return runner.invoke(cli, ["project", "create", "NEWPROJ", *args])

    def test_creates_with_a_put_then_sets_accessibility(self, runner: CliRunner) -> None:
        mock_client = self._client(exists=False)

        result = self._invoke(
            runner,
            mock_client,
            "--name",
            "New Project",
            "--pi-firstname",
            "Jane",
            "--pi-lastname",
            "Smith",
            "--accessibility",
            "public",
        )

        assert result.exit_code == 0, result.output
        assert "Project created: NEWPROJ" in result.output
        mock_client.post.assert_not_called()
        create_call, access_call = mock_client.put.call_args_list
        assert create_call.args == ("/data/projects/NEWPROJ",)
        body = create_call.kwargs["content"].decode("utf-8")
        assert "<xnat:name><![CDATA[New Project]]></xnat:name>" in body
        assert (
            "<xnat:PI><xnat:firstname><![CDATA[Jane]]></xnat:firstname>"
            "<xnat:lastname><![CDATA[Smith]]></xnat:lastname></xnat:PI>" in body
        )
        assert access_call.args == ("/data/projects/NEWPROJ/accessibility/public",)

    def test_the_removed_pi_option_is_refused(self, runner: CliRunner) -> None:
        mock_client = self._client(exists=False)

        result = self._invoke(runner, mock_client, "--pi", "Smith", "--pi-firstname", "Jane")

        assert result.exit_code == 2
        assert click.NoSuchOption("--pi").format_message() in result.output
        mock_client.put.assert_not_called()

    def test_accessibility_defaults_to_private(self, runner: CliRunner) -> None:
        mock_client = self._client(exists=False)

        result = self._invoke(runner, mock_client)

        assert result.exit_code == 0, result.output
        assert mock_client.put.call_args_list[1].args == (
            "/data/projects/NEWPROJ/accessibility/private",
        )

    def test_refuses_an_existing_project(self, runner: CliRunner) -> None:
        mock_client = self._client(exists=True)

        result = self._invoke(runner, mock_client, "--name", "Other")

        assert result.exit_code != 0
        assert "project already exists: NEWPROJ" in result.output
        mock_client.put.assert_not_called()


class TestProjectUsers:
    def test_users_json(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ1_owner", "email": "j@example.org"},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "users", "PROJ1", "--output", "json"])

        assert result.exit_code == 0
        assert "jsmith" in result.output
        assert '"role": "owner"' in result.output
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ1/users")

    def test_users_quiet_usernames(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [
            {"login": "jsmith"},
            {"login": "adoe"},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "users", "PROJ1", "--quiet"])

        assert result.exit_code == 0
        lines = result.output.strip().splitlines()
        assert lines[-2:] == ["jsmith", "adoe"]


class TestProjectGrant:
    def test_grant_puts_singular_group_id(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli,
                        [
                            "project",
                            "grant",
                            "PROJ",
                            "jsmith",
                            "--role",
                            "member",
                            "--yes",
                        ],
                    )

        assert result.exit_code == 0
        mock_client.put.assert_called_once_with("/data/projects/PROJ/users/PROJ_member/jsmith")

    def test_grant_invalid_role_lists_valid_roles(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli,
                        ["project", "grant", "PROJ", "jsmith", "--role", "superadmin", "--yes"],
                    )

        assert result.exit_code != 0
        assert (
            "Invalid value for '--role': 'superadmin' is not one of "
            "'owner', 'member', 'collaborator'." in result.output
        )
        mock_client.put.assert_not_called()

    def test_grant_dry_run_no_http_call(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli,
                        [
                            "project",
                            "grant",
                            "PROJ",
                            "jsmith",
                            "--role",
                            "owner",
                            "--dry-run",
                        ],
                    )

        assert result.exit_code == 0
        mock_client.put.assert_not_called()


class TestProjectRevoke:
    def test_revoke_deletes_group_id_verbatim(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [{"login": "jsmith", "GROUP_ID": "PROJ_member"}]
        mock_client.delete.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "revoke", "PROJ", "jsmith", "--yes"])

        assert result.exit_code == 0
        mock_client.delete.assert_called_once_with("/data/projects/PROJ/users/PROJ_member/jsmith")

    def test_revoke_removes_from_every_group_a_multi_group_user_holds(
        self, runner: CliRunner
    ) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [
            {"login": "jsmith", "GROUP_ID": "PROJ_member"},
            {"login": "jsmith", "GROUP_ID": "PROJ_owner"},
        ]
        mock_client.delete.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "revoke", "PROJ", "jsmith", "--yes"])

        assert result.exit_code == 0
        assert mock_client.delete.call_count == 2

    def test_revoke_dry_run_no_http_call(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli, ["project", "revoke", "PROJ", "jsmith", "--dry-run"]
                    )

        assert result.exit_code == 0
        mock_client.get_json.assert_not_called()
        mock_client.delete.assert_not_called()


class TestProjectAccess:
    def test_access_get(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get.return_value = MagicMock(status_code=200, text="private")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "access", "PROJ"])

        assert result.exit_code == 0
        assert "private" in result.output
        mock_client.get.assert_called_once_with("/data/projects/PROJ/accessibility")

    def test_access_get_does_not_require_yes(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get.return_value = MagicMock(status_code=200, text="private")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "access", "PROJ"], input="")

        assert result.exit_code == 0

    def test_access_get_writes_no_audit_record(self, runner: CliRunner, isolate_audit_log) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get.return_value = MagicMock(status_code=200, text="private")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "access", "PROJ"])

        assert result.exit_code == 0
        assert not isolate_audit_log.exists() or isolate_audit_log.read_text().strip() == ""

    def test_access_set_puts_level(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli, ["project", "access", "PROJ", "--set", "private", "--yes"]
                    )

        assert result.exit_code == 0
        mock_client.put.assert_called_once_with("/data/projects/PROJ/accessibility/private")

    def test_access_set_writes_exactly_one_audit_record(
        self, runner: CliRunner, isolate_audit_log
    ) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.put.return_value = MagicMock(status_code=200)

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli, ["project", "access", "PROJ", "--set", "private", "--yes"]
                    )

        assert result.exit_code == 0
        lines = [line for line in isolate_audit_log.read_text().splitlines() if line.strip()]
        assert len(lines) == 1

    def test_access_set_dry_run_no_write(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(
                        cli, ["project", "access", "PROJ", "--set", "private", "--dry-run"]
                    )

        assert result.exit_code == 0
        mock_client.put.assert_not_called()
        mock_client.get.assert_not_called()


class TestProjectRequests:
    def test_requests_list_hits_project_scoped_route(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = [
            {"par_id": "42", "login": "jsmith", "email": "j@example.org"},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "requests", "PROJ"])

        assert result.exit_code == 0
        assert "jsmith" in result.output
        mock_client.get_json.assert_called_once_with("/data/projects/PROJ/pars")
        mock_client.put.assert_not_called()

    def test_requests_list_writes_no_audit_record(
        self, runner: CliRunner, isolate_audit_log
    ) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}
        mock_client.get_json.return_value = []

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "requests", "PROJ"])

        assert result.exit_code == 0
        assert not isolate_audit_log.exists() or isolate_audit_log.read_text().strip() == ""

    def test_requests_has_no_approve_or_deny_options(self, runner: CliRunner) -> None:
        mock_client = MagicMock()
        mock_client.is_authenticated = True
        mock_client.base_url = "https://xnat.example.org"
        mock_client.whoami.return_value = {"username": "testuser"}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=mock_client):
                    result = runner.invoke(cli, ["project", "requests", "PROJ", "--approve", "42"])

        assert result.exit_code != 0
        assert "no such option" in result.output.lower()
        mock_client.put.assert_not_called()

    def test_requests_help_documents_no_resolution(self, runner: CliRunner) -> None:
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                result = runner.invoke(cli, ["project", "requests", "--help"])

        assert result.exit_code == 0
        assert "invitee" in result.output.lower() or "invitation" in result.output.lower()
