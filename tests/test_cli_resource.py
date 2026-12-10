from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from conftest import config_seam, core_config_seam

from xnatctl.cli.main import cli
from xnatctl.core.config import Config, Profile
from xnatctl.core.exceptions import ServerError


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


def _mock_client() -> MagicMock:
    client = MagicMock()
    client.is_authenticated = True
    client.base_url = "https://xnat.example.org"
    client.whoami.return_value = {"username": "testuser"}
    return client


class TestResourceList:
    def test_resource_list(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "label": "DICOM",
                        "format": "DICOM",
                        "file_count": "100",
                        "file_size": "50000000",
                        "content": "RAW",
                    },
                    {
                        "label": "NIFTI",
                        "format": "NIFTI",
                        "file_count": "5",
                        "file_size": "20000000",
                        "content": "PROCESSED",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "list", "XNAT_E00001"])

        assert result.exit_code == 0

    def test_resource_list_filter_and_limit(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "label": "NIFTI",
                        "format": "NIFTI",
                        "file_count": "5",
                        "file_size": "20000000",
                        "content": "PROCESSED",
                    },
                    {
                        "label": "DICOM_A",
                        "format": "DICOM",
                        "file_count": "100",
                        "file_size": "50000000",
                        "content": "RAW",
                    },
                    {
                        "label": "DICOM_B",
                        "format": "DICOM",
                        "file_count": "50",
                        "file_size": "25000000",
                        "content": "RAW",
                    },
                    {
                        "label": "DICOM_C",
                        "format": "DICOM",
                        "file_count": "10",
                        "file_size": "5000000",
                        "content": "RAW",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "resource",
                            "list",
                            "XNAT_E00001",
                            "--filter",
                            "format:DICOM",
                            "--limit",
                            "2",
                            "-o",
                            "json",
                        ],
                    )

        assert result.exit_code == 0
        rows = json.loads(result.output[result.output.index("[") :])
        assert [r["label"] for r in rows] == ["DICOM_A", "DICOM_B"]

    def test_resource_list_with_scan(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "label": "DICOM",
                        "format": "DICOM",
                        "file_count": "50",
                        "file_size": "25000000",
                        "content": "RAW",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        ["resource", "list", "XNAT_E00001", "--scan", "1"],
                    )

        assert result.exit_code == 0
        call_url = client.get_json.call_args[0][0]
        assert "/scans/1/resources" in call_url

    def test_resource_list_with_project(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "label": "PROTOCOL",
                        "format": "PDF",
                        "file_count": "1",
                        "file_size": "12345",
                        "content": "DOC",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "list", "--project", "PROJ1"])

        assert result.exit_code == 0
        call_url = client.get_json.call_args[0][0]
        assert call_url == "/data/projects/PROJ1/resources"

    def test_resource_list_rejects_project_and_session(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client) as mock_xnat:
                    result = runner.invoke(
                        cli,
                        ["resource", "list", "XNAT_E00001", "--project", "PROJ1"],
                    )

        assert result.exit_code != 0
        assert "Use either SESSION_ID or --project" in result.output
        mock_xnat.assert_not_called()
        client.get_json.assert_not_called()

    def test_resource_list_requires_scope(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client) as mock_xnat:
                    result = runner.invoke(cli, ["resource", "list"])

        assert result.exit_code != 0
        assert "Provide SESSION_ID or --project" in result.output
        mock_xnat.assert_not_called()
        client.get_json.assert_not_called()

    def test_resource_list_rejects_project_with_scan(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client) as mock_xnat:
                    result = runner.invoke(
                        cli,
                        ["resource", "list", "--project", "PROJ1", "--scan", "1"],
                    )

        assert result.exit_code != 0
        assert "--scan can only be used with SESSION_ID" in result.output
        mock_xnat.assert_not_called()
        client.get_json.assert_not_called()

    def test_resource_list_quiet(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {
            "ResultSet": {
                "Result": [
                    {
                        "label": "DICOM",
                        "format": "DICOM",
                        "file_count": "100",
                        "file_size": "50000000",
                        "content": "RAW",
                    },
                ]
            }
        }

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "list", "XNAT_E00001", "--quiet"])

        assert result.exit_code == 0
        assert "DICOM" in result.output

    def test_resource_list_empty(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "list", "XNAT_E00001"])

        assert result.exit_code == 0


class TestResourceShow:
    def test_resource_show(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {
                            "label": "DICOM",
                            "format": "DICOM",
                            "content": "RAW",
                            "file_count": 100,
                            "file_size": "50000000",
                        }
                    ]
                }
            },
            {
                "ResultSet": {
                    "Result": [
                        {"Name": "file1.dcm"},
                        {"Name": "file2.dcm"},
                    ]
                }
            },
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "show", "XNAT_E00001", "DICOM"])

        assert result.exit_code == 0

    def test_resource_show_not_found(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "show", "XNAT_E00001", "MISSING"])

        assert result.exit_code != 0

    def test_resource_show_with_scan(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {
                            "label": "DICOM",
                            "format": "DICOM",
                            "content": "RAW",
                            "file_count": 50,
                            "file_size": "25000000",
                        }
                    ]
                }
            },
            {"ResultSet": {"Result": [{"Name": "file1.dcm"}]}},
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "resource",
                            "show",
                            "XNAT_E00001",
                            "DICOM",
                            "--scan",
                            "1",
                        ],
                    )

        assert result.exit_code == 0
        call_url = client.get_json.call_args_list[0][0][0]
        assert call_url.endswith("/data/experiments/XNAT_E00001/scans/1/resources")

    def test_resource_show_files_listing_failure_is_not_silent(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.side_effect = [
            {
                "ResultSet": {
                    "Result": [
                        {
                            "label": "DICOM",
                            "format": "DICOM",
                            "content": "RAW",
                            "file_count": 100,
                            "file_size": "50000000",
                        }
                    ]
                }
            },
            ServerError(500, "GET", "/data/experiments/XNAT_E00001/resources/DICOM/files"),
        ]

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "show", "XNAT_E00001", "DICOM"])

        assert result.exit_code == 0
        assert "Warning: could not list files" in result.output


class TestResourceUpload:
    def test_resource_upload_file(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()

        test_file = tmp_path / "test.nii.gz"
        test_file.write_text("fake nifti data")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "XNAT_E00001",
                                "NIFTI",
                                str(test_file),
                            ],
                        )

        assert result.exit_code == 0
        assert "Uploaded" in result.output

    def test_resource_upload_directory(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()

        test_dir = tmp_path / "dicoms"
        test_dir.mkdir()
        (test_dir / "file1.dcm").write_text("dcm1")
        (test_dir / "file2.dcm").write_text("dcm2")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "XNAT_E00001",
                                "DICOM",
                                str(test_dir),
                            ],
                        )

        assert result.exit_code == 0
        assert "Uploaded" in result.output
        mock_service.upload_directory.assert_called_once()

    def test_resource_upload_passes_project(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()

        test_file = tmp_path / "test.nii.gz"
        test_file.write_text("fake nifti data")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "--project",
                                "CLM01_UCA_4",
                                "SESSION_LABEL",
                                "DICOM",
                                str(test_file),
                                "--scan",
                                "1",
                            ],
                        )

        assert result.exit_code == 0
        create_parent = mock_service.create.call_args.kwargs["parent"]
        upload_parent = mock_service.upload_file.call_args.kwargs["parent"]
        assert create_parent.experiment.project_id == "CLM01_UCA_4"
        assert upload_parent.experiment.project_id == "CLM01_UCA_4"
        assert upload_parent.scan_id == "1"

    def test_resource_upload_directory_passes_project(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()

        test_dir = tmp_path / "bids"
        test_dir.mkdir()
        (test_dir / "file.nii.gz").write_text("fake")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "-P",
                                "MYPROJ",
                                "SESS",
                                "BIDS",
                                str(test_dir),
                            ],
                        )

        assert result.exit_code == 0
        upload_parent = mock_service.upload_directory.call_args.kwargs["parent"]
        assert upload_parent.experiment == "SESS"
        assert upload_parent.project_id == "MYPROJ"

    def test_resource_upload_failure(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()
        mock_service.upload_file.side_effect = Exception("Upload failed: timeout")

        test_file = tmp_path / "test.nii.gz"
        test_file.write_text("fake data")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "XNAT_E00001",
                                "NIFTI",
                                str(test_file),
                            ],
                        )

        assert result.exit_code != 0


class TestResourceRefresh:
    def test_resource_refresh_command(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "OK"
        client.post.return_value = mock_resp

        uri = "/archive/projects/MYPROJ/subjects/SUBJ/experiments/EXP/scans/1/resources/DICOM"

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "resource",
                            "refresh",
                            uri,
                            "--options",
                            "append",
                            "--options",
                            "populateStats",
                        ],
                    )

        assert result.exit_code == 0
        client.post.assert_called_once()
        call_args = client.post.call_args
        assert call_args[0][0] == "/data/services/refresh/catalog"
        assert call_args[1]["params"]["resource"] == uri
        assert call_args[1]["params"]["options"] == "append,populateStats"

    def test_resource_refresh_no_options(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        client.post.return_value = mock_resp

        uri = "/archive/projects/MYPROJ"

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "refresh", uri])

        assert result.exit_code == 0
        params = client.post.call_args[1]["params"]
        assert params == {"resource": uri}

    def test_resource_refresh_non_200_errors(self, runner: CliRunner) -> None:
        client = _mock_client()
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_resp.text = "boom"
        client.post.return_value = mock_resp

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "refresh", "/archive/projects/MYPROJ"])

        assert result.exit_code != 0
        assert "500" in result.output
        assert "boom" in result.output

    def test_resource_refresh_rejects_unknown_option(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli,
                        [
                            "resource",
                            "refresh",
                            "/archive/projects/MYPROJ",
                            "--options",
                            "bogus",
                        ],
                    )

        assert result.exit_code != 0
        client.post.assert_not_called()


def _wire_stream(client: MagicMock, capture: dict) -> None:
    resp = MagicMock()
    resp.headers = {"content-length": "0"}
    resp.iter_bytes.return_value = iter([b""])
    cm = MagicMock()
    cm.__enter__.return_value = resp
    cm.__exit__.return_value = False

    def stream(method: str, url: str, **kwargs: object) -> MagicMock:
        capture["method"] = method
        capture["url"] = url
        return cm

    client.stream.side_effect = stream


class TestResourceScopeLevels:
    def test_list_subject_scope_hits_subject_path(self, runner: CliRunner) -> None:
        client = _mock_client()
        client.get_json.return_value = {"ResultSet": {"Result": []}}

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli, ["resource", "list", "--project", "PROJ1", "--subject", "SUB01"]
                    )

        assert result.exit_code == 0
        client.get_json.assert_called_once_with("/data/projects/PROJ1/subjects/SUB01/resources")

    def test_list_subject_without_project_rejected(self, runner: CliRunner) -> None:
        client = _mock_client()

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client) as mock_xnat:
                    result = runner.invoke(cli, ["resource", "list", "--subject", "SUB01"])

        assert result.exit_code != 0
        assert "--subject requires --project" in result.output
        mock_xnat.assert_not_called()

    @pytest.mark.parametrize(
        "args,expected_url",
        [
            (
                ["XNAT_E00001", "DICOM"],
                "/data/experiments/XNAT_E00001/resources/DICOM/files",
            ),
            (
                ["XNAT_E00001", "DICOM", "--scan", "1"],
                "/data/experiments/XNAT_E00001/scans/1/resources/DICOM/files",
            ),
            (
                ["-P", "MYPROJ", "TEMPLATEFLOW"],
                "/data/projects/MYPROJ/resources/TEMPLATEFLOW/files",
            ),
            (
                ["-P", "MYPROJ", "-S", "SUB01", "QC"],
                "/data/projects/MYPROJ/subjects/SUB01/resources/QC/files",
            ),
        ],
    )
    def test_download_scope_urls(
        self, runner: CliRunner, args, expected_url, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _mock_client()
        capture: dict = {}
        _wire_stream(client, capture)

        monkeypatch.chdir(tmp_path)
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(cli, ["resource", "download", *args, "-f", "out.zip"])

        assert result.exit_code == 0, result.output
        assert capture["url"] == expected_url

    def test_download_no_scope_rejected(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _mock_client()

        monkeypatch.chdir(tmp_path)
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli, ["resource", "download", "TEMPLATEFLOW", "-f", "out.zip"]
                    )

        assert result.exit_code != 0
        assert "Provide a SESSION argument" in result.output

    def test_download_typed_failure_exits_cleanly(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from xnatctl.core.exceptions import SessionExpiredError

        client = _mock_client()

        monkeypatch.chdir(tmp_path)
        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.cli.resource.stream_to_file",
                        side_effect=SessionExpiredError("https://xnat.example.org"),
                    ):
                        result = runner.invoke(
                            cli,
                            ["resource", "download", "XNAT_E00001", "DICOM", "-f", "out.zip"],
                        )

        assert result.exit_code == 3, result.output
        assert "Session expired" in result.output
        assert "Traceback" not in result.output

    def test_upload_project_scope_parent(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()
        test_file = tmp_path / "tpl.json"
        test_file.write_text("{}")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            ["resource", "upload", "-P", "MYPROJ", "TEMPLATEFLOW", str(test_file)],
                        )

        assert result.exit_code == 0, result.output
        parent = mock_service.upload_file.call_args.kwargs["parent"]
        assert type(parent).__name__ == "ProjectRef"
        assert parent.project_id == "MYPROJ"

    def test_upload_subject_scope_parent(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        mock_service = MagicMock()
        test_file = tmp_path / "qc.json"
        test_file.write_text("{}")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    with patch(
                        "xnatctl.services.resources.ResourceService",
                        return_value=mock_service,
                    ):
                        result = runner.invoke(
                            cli,
                            [
                                "resource",
                                "upload",
                                "-P",
                                "MYPROJ",
                                "-S",
                                "SUB01",
                                "QC",
                                str(test_file),
                            ],
                        )

        assert result.exit_code == 0, result.output
        parent = mock_service.upload_file.call_args.kwargs["parent"]
        assert type(parent).__name__ == "SubjectRef"
        assert parent.project_id == "MYPROJ"
        assert parent.subject == "SUB01"

    def test_upload_subject_without_project_rejected(self, runner: CliRunner, tmp_path) -> None:
        client = _mock_client()
        test_file = tmp_path / "qc.json"
        test_file.write_text("{}")

        with core_config_seam(_mock_config()):
            with config_seam(_mock_config()):
                with patch("xnatctl.cli.common.XNATClient", return_value=client):
                    result = runner.invoke(
                        cli, ["resource", "upload", "-S", "SUB01", "QC", str(test_file)]
                    )

        assert result.exit_code != 0
        assert "--subject requires --project" in result.output


_BIDS_FILES = "/data/experiments/XNAT_E00001/resources/BIDS/files"


def _bids_listing(client: MagicMock, rels: dict[str, bytes]) -> list[str]:
    """List ``rels`` as the BIDS resource's files and serve each one's bytes.

    Returns the list that records every streamed URL.
    """
    client.get_json.return_value = {
        "ResultSet": {
            "Result": [
                {
                    "Name": rel.rsplit("/", 1)[-1],
                    "Size": str(len(body)),
                    "URI": f"/data/experiments/XNAT_E00001/resources/99/files/{rel}",
                }
                for rel, body in rels.items()
            ]
        }
    }
    urls: list[str] = []

    def stream(method: str, url: str, **kwargs: object) -> MagicMock:
        urls.append(url)
        body = rels[url.removeprefix(f"{_BIDS_FILES}/")]
        resp = MagicMock()
        resp.headers = {"content-length": str(len(body))}
        resp.iter_bytes.return_value = iter([body])
        cm = MagicMock()
        cm.__enter__.return_value = resp
        cm.__exit__.return_value = False
        return cm

    client.stream.side_effect = stream
    return urls


_NEUROMEL = {
    "dataset_description.json": b"{}",
    "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json": b'{"a": 1}',
    "sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz": b"NIFTI",
    "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz": b"T1",
}


def _invoke(runner: CliRunner, client: MagicMock, args: list[str]):
    with core_config_seam(_mock_config()):
        with config_seam(_mock_config()):
            with patch("xnatctl.cli.common.XNATClient", return_value=client):
                return runner.invoke(cli, ["resource", "download", *args])


class TestResourceDownloadSelectedFiles:
    def test_include_downloads_only_the_matches_under_their_relative_paths(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        urls = _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*neuromel*", "--out", str(tmp_path / "bids")],
        )

        assert result.exit_code == 0, result.output
        anat = tmp_path / "bids" / "sub-01" / "ses-01" / "anat"
        assert (anat / "sub-01_ses-01_neuromel.json").read_bytes() == b'{"a": 1}'
        assert (anat / "sub-01_ses-01_neuromel.nii.gz").read_bytes() == b"NIFTI"
        assert sorted(p.name for p in (tmp_path / "bids").rglob("*") if p.is_file()) == [
            "sub-01_ses-01_neuromel.json",
            "sub-01_ses-01_neuromel.nii.gz",
        ]
        assert urls == [
            f"{_BIDS_FILES}/sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
            f"{_BIDS_FILES}/sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz",
        ]
        assert "Downloaded 2 files" in result.output

    def test_include_is_repeatable(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _mock_client()
        urls = _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            [
                "XNAT_E00001",
                "BIDS",
                "--include",
                "*_T1w.nii.gz",
                "--include",
                "dataset_description.json",
                "--out",
                str(tmp_path),
            ],
        )

        assert result.exit_code == 0, result.output
        assert urls == [
            f"{_BIDS_FILES}/dataset_description.json",
            f"{_BIDS_FILES}/sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz",
        ]

    def test_grep_selects_by_regex(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _mock_client()
        urls = _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--grep", r"neuromel\.json$|T1w", "--out", str(tmp_path)],
        )

        assert result.exit_code == 0, result.output
        assert urls == [
            f"{_BIDS_FILES}/sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz",
            f"{_BIDS_FILES}/sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
        ]

    def test_out_defaults_to_the_current_directory(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _mock_client()
        _bids_listing(client, _NEUROMEL)
        monkeypatch.chdir(tmp_path)

        result = _invoke(runner, client, ["XNAT_E00001", "BIDS", "--include", "dataset_*"])

        assert result.exit_code == 0, result.output
        assert (tmp_path / "dataset_description.json").read_bytes() == b"{}"

    def test_dry_run_lists_the_matches_and_downloads_nothing(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        urls = _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            [
                "XNAT_E00001",
                "BIDS",
                "--include",
                "*neuromel*",
                "--out",
                str(tmp_path / "dry"),
                "--dry-run",
                "-o",
                "json",
            ],
        )

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {
            "operation": "download",
            "dry_run": True,
            "session_id": "XNAT_E00001",
            "project": None,
            "resource": "BIDS",
            "output_dir": str(tmp_path / "dry"),
            "files": [
                {
                    "path": "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
                    "size": 8,
                    "error": None,
                },
                {
                    "path": "sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz",
                    "size": 5,
                    "error": None,
                },
            ],
        }
        assert "Would download 2 files" in result.stderr
        assert urls == []
        assert not (tmp_path / "dry").exists()

    def test_dry_run_table_names_each_file_with_its_size(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*_T1w*", "--out", str(tmp_path), "--dry-run"],
        )

        assert result.exit_code == 0, result.output
        name = "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz"
        row = next(line for line in result.stdout.splitlines() if name in line)
        assert re.search(r"\b2\b", row.split(name, 1)[1]), result.stdout
        assert "Would download 1 file (" in result.stderr

    @pytest.mark.parametrize("dry_run", [False, True], ids=["download", "dry-run"])
    def test_no_match_is_an_error_that_names_the_filter(
        self, runner: CliRunner, tmp_path: Path, dry_run: bool
    ) -> None:
        client = _mock_client()
        urls = _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            [
                "XNAT_E00001",
                "BIDS",
                "--include",
                "*.tsv",
                "--out",
                str(tmp_path / "o"),
                *(["--dry-run"] if dry_run else []),
            ],
        )

        assert result.exit_code == 1, result.output
        assert "No file in resource BIDS matches" in result.output
        assert "*.tsv" in result.output
        assert urls == []
        assert not (tmp_path / "o").exists()

    def test_a_failed_file_is_reported_and_exits_nonzero(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, {"../escape.txt": b"x", "ok.txt": b"ok"})

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "*.txt", "--out", str(tmp_path)]
        )

        assert result.exit_code == 1, result.output
        assert "../escape.txt" in result.output
        assert (tmp_path / "ok.txt").read_bytes() == b"ok"
        assert not (tmp_path.parent / "escape.txt").exists()

    def test_json_summary_lists_every_file(self, runner: CliRunner, tmp_path: Path) -> None:
        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            [
                "XNAT_E00001",
                "BIDS",
                "--include",
                "*neuromel*",
                "--out",
                str(tmp_path),
                "-o",
                "json",
            ],
        )

        assert result.exit_code == 0, result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert summary.status == "success"
        assert summary.files == 2
        assert summary.bytes == 13
        assert summary.output_dir == str(tmp_path)
        assert [i.id for i in summary.items] == [
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz",
        ]

    def test_json_summary_of_a_partial_download(self, runner: CliRunner, tmp_path: Path) -> None:
        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        _bids_listing(client, {"../escape.txt": b"x", "ok.txt": b"ok"})

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*.txt", "--out", str(tmp_path), "-o", "json"],
        )

        assert result.exit_code == 1, result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert summary.status == "partial"
        assert summary.files == 1
        assert [(i.id, i.status) for i in summary.items] == [
            ("../escape.txt", "failed"),
            ("ok.txt", "success"),
        ]

    @pytest.mark.parametrize(
        "args,expected_listing",
        [
            (
                ["XNAT_E00001", "DICOM", "--scan", "3"],
                "/data/experiments/XNAT_E00001/scans/3/resources/DICOM/files",
            ),
            (
                ["-P", "MYPROJ", "TEMPLATEFLOW"],
                "/data/projects/MYPROJ/resources/TEMPLATEFLOW/files",
            ),
            (
                ["-P", "MYPROJ", "-S", "SUB01", "QC"],
                "/data/projects/MYPROJ/subjects/SUB01/resources/QC/files",
            ),
        ],
        ids=["scan", "project", "subject"],
    )
    def test_selection_works_at_every_scope(
        self, runner: CliRunner, tmp_path: Path, args: list[str], expected_listing: str
    ) -> None:
        client = _mock_client()
        client.get_json.return_value = {"ResultSet": {"Result": []}}

        result = _invoke(
            runner, client, [*args, "--include", "*", "--out", str(tmp_path), "--dry-run"]
        )

        assert result.exit_code == 1, result.output
        client.get_json.assert_called_once_with(expected_listing)

    @pytest.mark.parametrize(
        "args,expected",
        [
            (
                ["--include", "*.json", "-f", "out.zip"],
                "--output-file downloads the whole resource",
            ),
            (["--out", "dir"], "--out and --dry-run need --include or --grep"),
            (["--dry-run", "-f", "out.zip"], "--out and --dry-run need --include or --grep"),
            (["--grep", "("], "Invalid regex"),
            (["--include", ""], "cannot be empty"),
            (["--grep", ""], "cannot be empty"),
        ],
        ids=[
            "output-file-with-filter",
            "out-without-filter",
            "dry-run-without-filter",
            "bad-regex",
            "empty-include",
            "empty-grep",
        ],
    )
    def test_conflicting_or_bad_options_fail_before_login(
        self, runner: CliRunner, args: list[str], expected: str
    ) -> None:
        with patch("xnatctl.cli.common.XNATClient") as client_cls:
            result = runner.invoke(cli, ["resource", "download", "XNAT_E00001", "BIDS", *args])

        assert result.exit_code == 2, result.output
        assert expected in result.output
        client_cls.assert_not_called()

    def test_without_a_filter_the_whole_resource_is_still_one_zip(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        capture: dict = {}
        _wire_stream(client, capture)

        result = _invoke(runner, client, ["XNAT_E00001", "BIDS", "-f", str(tmp_path / "b.zip")])

        assert result.exit_code == 0, result.output
        assert capture["url"] == _BIDS_FILES
        assert client.stream.call_args.kwargs["params"] == {"format": "zip"}
        client.get_json.assert_not_called()


class TestResourceDownloadSelectedFilesFailures:
    def test_grep_can_select_by_directory(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _mock_client()
        urls = _bids_listing(
            client, {**_NEUROMEL, "sub-01/ses-01/func/sub-01_ses-01_bold.nii.gz": b"B"}
        )

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--grep", "/func/", "--out", str(tmp_path)]
        )

        assert result.exit_code == 0, result.output
        assert urls == [f"{_BIDS_FILES}/sub-01/ses-01/func/sub-01_ses-01_bold.nii.gz"]

    def test_a_directory_glob_is_anchored_at_the_resource_root(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, _NEUROMEL)

        anchored = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "anat/*", "--dry-run"]
        )
        anywhere = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*/anat/*", "--dry-run", "-o", "json"],
        )

        assert anchored.exit_code == 1, anchored.output
        assert anywhere.exit_code == 0, anywhere.output
        assert len(json.loads(anywhere.stdout)["files"]) == 3

    def test_dry_run_flags_a_file_that_would_be_refused_and_exits_nonzero(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        urls = _bids_listing(client, {"../escape.txt": b"x", "ok.txt": b"ok"})

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*.txt", "--out", str(tmp_path), "--dry-run"],
        )

        assert result.exit_code == 1, result.output
        row = next(line for line in result.stdout.splitlines() if "../escape.txt" in line)
        assert "the server's path" in row
        assert "1 of 2 files would be refused" in result.stderr
        assert urls == []

    def test_no_match_with_json_prints_a_failed_summary(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        _bids_listing(client, _NEUROMEL)

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*.tsv", "--out", str(tmp_path), "-o", "json"],
        )

        assert result.exit_code == 1, result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert summary.status == "failed"
        assert summary.files == 0
        assert summary.items[0].error is not None and "*.tsv" in summary.items[0].error

    @pytest.mark.parametrize(
        "listing",
        [
            {"side_effect": ServerError(500, "boom", "https://xnat.example.org")},
            {"return_value": {"unexpected": True}},
        ],
        ids=["server-error", "malformed"],
    )
    def test_a_failed_listing_with_json_prints_a_failed_summary(
        self, runner: CliRunner, tmp_path: Path, listing: dict
    ) -> None:
        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        for attr, value in listing.items():
            setattr(client.get_json, attr, value)

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path), "-o", "json"],
        )

        assert result.exit_code not in (0, 2), result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert summary.status == "failed"
        assert [i.id for i in summary.items] == ["BIDS"]
        client.stream.assert_not_called()

    def test_a_malformed_listing_is_an_error_not_a_no_match(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        client.get_json.return_value = {"unexpected": True}

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path)]
        )

        assert result.exit_code == 1, result.output
        assert "no 'ResultSet' field" in " ".join(result.output.split())
        assert "No file in resource" not in result.output

    def test_quiet_dry_run_lists_only_the_paths_that_would_download(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, {"../escape.txt": b"x", "ok.txt": b"ok", "z.txt": b"z"})

        result = _invoke(
            runner,
            client,
            [
                "XNAT_E00001",
                "BIDS",
                "--include",
                "*.txt",
                "--out",
                str(tmp_path),
                "--dry-run",
                "-q",
            ],
        )

        assert result.exit_code == 1, result.output
        assert result.stdout.splitlines() == ["ok.txt", "z.txt"]

    def test_an_md5_difference_keeps_the_file_and_exits_nonzero(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        import hashlib

        client = _mock_client()
        _bids_listing(client, {"a.txt": b"abc"})
        rows = client.get_json.return_value["ResultSet"]["Result"]
        rows[0]["digest"] = hashlib.md5(b"other").hexdigest()

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path)]
        )

        assert result.exit_code == 1, result.output
        assert "MD5 differs from the catalog" in result.output
        assert "the file is kept" in result.output
        assert (tmp_path / "a.txt").read_bytes() == b"abc"

    def test_json_counts_a_file_kept_after_an_md5_difference_in_neither_files_nor_bytes(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        import hashlib

        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        _bids_listing(client, {"a.txt": b"abc", "b.txt": b"bb"})
        rows = client.get_json.return_value["ResultSet"]["Result"]
        rows[0]["digest"] = hashlib.md5(b"other").hexdigest()

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path), "-o", "json"],
        )

        assert result.exit_code == 1, result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert (summary.status, summary.files, summary.bytes) == ("partial", 1, 2)
        assert [(i.id, i.status) for i in summary.items] == [
            ("a.txt", "failed"),
            ("b.txt", "success"),
        ]
        assert (tmp_path / "a.txt").read_bytes() == b"abc"

    def test_dry_run_table_escapes_a_path_with_control_characters(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, {"a\nb.txt": b"x", "c\x1b[2Jd.txt": b"y", "ok.txt": b"ok"})

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path), "--dry-run"],
        )

        assert result.exit_code == 1, result.output
        assert "'a\\nb.txt'" in result.stdout
        assert "'c\\x1b[2Jd.txt'" in result.stdout
        assert "c\x1b[2Jd" not in result.output
        assert "2 of 3 files would be refused" in result.stderr

    def test_failure_list_escapes_a_path_with_control_characters(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        urls = _bids_listing(client, {"a\nb.txt": b"x", "c\x1b[2Jd.txt": b"y", "ok.txt": b"ok"})

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "*", "--out", str(tmp_path)]
        )

        assert result.exit_code == 1, result.output
        assert "  - 'a\\nb.txt': the server's path contains a control character" in result.stderr
        assert "  - 'c\\x1b[2Jd.txt': the server's path contains a control character" in (
            result.stderr
        )
        assert "c\x1b[2Jd" not in result.output
        assert urls == [f"{_BIDS_FILES}/ok.txt"]

    def _expire_on(self, client: MagicMock, failing: str) -> None:
        from xnatctl.core.exceptions import SessionExpiredError

        inner = client.stream.side_effect

        def stream(method: str, url: str, **kwargs: object) -> MagicMock:
            if url.endswith(failing):
                raise SessionExpiredError("https://xnat.example.org")
            return inner(method, url, **kwargs)

        client.stream.side_effect = stream

    def test_an_expired_session_mid_run_reports_every_file_in_json(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        from xnatctl.models.progress import TransferSummary

        client = _mock_client()
        _bids_listing(client, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
        self._expire_on(client, "/b.txt")

        result = _invoke(
            runner,
            client,
            ["XNAT_E00001", "BIDS", "--include", "*.txt", "--out", str(tmp_path), "-o", "json"],
        )

        assert result.exit_code == 3, result.output
        summary = TransferSummary.model_validate(json.loads(result.stdout))
        assert summary.status == "partial"
        assert summary.files == 1
        assert [(i.id, i.status) for i in summary.items] == [
            ("a.txt", "success"),
            ("b.txt", "failed"),
            ("c.txt", "failed"),
        ]
        assert summary.items[2].error is not None and "not attempted" in summary.items[2].error
        assert (tmp_path / "a.txt").read_bytes() == b"a"

    def test_an_expired_session_mid_run_says_what_was_not_attempted(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        client = _mock_client()
        _bids_listing(client, {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"})
        self._expire_on(client, "/b.txt")

        result = _invoke(
            runner, client, ["XNAT_E00001", "BIDS", "--include", "*.txt", "--out", str(tmp_path)]
        )

        assert result.exit_code == 3, result.output
        assert "Stopped after 2 of 3 files; 1 not attempted" in result.stderr
        assert "Session expired" in result.output
        assert "Traceback" not in result.output
