"""Selective download of individual files from one resource."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from xnatctl.core.exceptions import ResourceNotFoundError, SessionExpiredError
from xnatctl.models.hierarchy import ExperimentRef, ProjectRef, ResourceRef, ScanRef
from xnatctl.services.downloads import (
    DownloadService,
    SelectedFile,
    select_resource_files,
)

SESSION_URI = "/data/experiments/XNAT_E00001/resources/1234/files"


def _row(rel: str, size: int | str | None = 10, *, uri_prefix: str = SESSION_URI) -> dict:
    return {
        "Name": rel.rsplit("/", 1)[-1],
        "Size": size,
        "URI": f"{uri_prefix}/{rel}",
        "collection": "BIDS",
    }


BIDS_ROWS = [
    _row("dataset_description.json", 100),
    _row("sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz", "5000"),
    _row("sub-01/ses-01/anat/sub-01_ses-01_neuromel.json", 3000),
    _row("sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz", 13000000),
    _row("sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz", 9000),
]


def _paths(files: list[SelectedFile]) -> list[str]:
    return [f.path for f in files]


class TestSelectResourceFiles:
    def test_a_glob_matches_the_resource_relative_path(self) -> None:
        files = select_resource_files(BIDS_ROWS, globs=["*neuromel*"], patterns=[])

        assert _paths(files) == [
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz",
        ]

    def test_sizes_come_from_the_listing(self) -> None:
        files = select_resource_files(BIDS_ROWS, globs=["*_T1w.nii.gz"], patterns=[])

        assert files == [
            SelectedFile(path="sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz", size=5000)
        ]

    def test_a_glob_without_a_directory_matches_the_file_name_at_any_depth(self) -> None:
        files = select_resource_files(BIDS_ROWS, globs=["sub-01_ses-01_neuromel.json"], patterns=[])

        assert _paths(files) == ["sub-01/ses-01/anat/sub-01_ses-01_neuromel.json"]

    def test_a_glob_with_a_directory_matches_only_that_directory(self) -> None:
        files = select_resource_files(BIDS_ROWS, globs=["sub-01/ses-01/func/*"], patterns=[])

        assert _paths(files) == ["sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz"]

    def test_globs_are_case_sensitive(self) -> None:
        assert select_resource_files(BIDS_ROWS, globs=["*NEUROMEL*"], patterns=[]) == []

    def test_several_globs_select_the_union(self) -> None:
        files = select_resource_files(
            BIDS_ROWS, globs=["*_neuromel.nii.gz", "*_neuromel.json"], patterns=[]
        )

        assert _paths(files) == [
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz",
        ]

    def test_a_regex_searches_the_relative_path(self) -> None:
        files = select_resource_files(
            BIDS_ROWS, globs=[], patterns=[re.compile(r"neuromel\.json|T1w")]
        )

        assert _paths(files) == [
            "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz",
            "sub-01/ses-01/anat/sub-01_ses-01_neuromel.json",
        ]

    def test_globs_and_regexes_combine_as_a_union(self) -> None:
        files = select_resource_files(
            BIDS_ROWS, globs=["dataset_description.json"], patterns=[re.compile("bold")]
        )

        assert _paths(files) == [
            "dataset_description.json",
            "sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz",
        ]

    def test_no_match_selects_nothing(self) -> None:
        assert select_resource_files(BIDS_ROWS, globs=["*.tsv"], patterns=[]) == []

    def test_a_row_listed_twice_is_selected_once(self) -> None:
        rows = [*BIDS_ROWS, _row("dataset_description.json", 100)]

        files = select_resource_files(rows, globs=["dataset_*"], patterns=[])

        assert _paths(files) == ["dataset_description.json"]

    @pytest.mark.parametrize(
        "uri_prefix",
        [
            "/data/projects/P1/resources/77/files",
            "/data/projects/P1/subjects/XNAT_S00001/resources/77/files",
            "/data/projects/P1/subjects/XNAT_S00001/experiments/XNAT_E00001/resources/77/files",
            "/data/experiments/XNAT_E00001/scans/3/resources/77/files",
            "/REST/experiments/XNAT_E00001/resources/77/files",
        ],
        ids=["project", "subject", "session-long-form", "scan", "rest-root"],
    )
    def test_the_relative_path_is_read_from_the_uri_at_every_scope(self, uri_prefix: str) -> None:
        rows = [_row("a/b/c.txt", uri_prefix=uri_prefix)]

        files = select_resource_files(rows, globs=["*.txt"], patterns=[])

        assert _paths(files) == ["a/b/c.txt"]

    def test_a_files_directory_inside_the_resource_stays_in_the_path(self) -> None:
        rows = [_row("files/resources/x/files/report.txt")]

        files = select_resource_files(rows, globs=["*report.txt"], patterns=[])

        assert _paths(files) == ["files/resources/x/files/report.txt"]

    def test_a_row_without_a_usable_uri_falls_back_to_its_name(self) -> None:
        rows = [{"Name": "notes.txt", "Size": 5}, {"Name": "other.txt", "URI": "/odd/path"}]

        files = select_resource_files(rows, globs=["*.txt"], patterns=[])

        assert _paths(files) == ["notes.txt", "other.txt"]

    def test_an_unparsable_size_is_reported_as_unknown(self) -> None:
        rows = [_row("a.txt", size=""), _row("b.txt", size="n/a")]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert [f.size for f in files] == [None, None]


def _client_streaming(bodies: dict[str, bytes]) -> tuple[MagicMock, list[str]]:
    """A client whose ``stream`` serves ``bodies[url]`` and records each URL."""
    client = MagicMock()
    urls: list[str] = []

    def stream(method: str, url: str, **kwargs: object) -> MagicMock:
        urls.append(url)
        body = bodies[url]
        resp = MagicMock()
        resp.headers = {"content-length": str(len(body))}
        resp.iter_bytes.return_value = iter([body])
        cm = MagicMock()
        cm.__enter__.return_value = resp
        cm.__exit__.return_value = False
        return cm

    client.stream.side_effect = stream
    return client, urls


SESSION_BIDS = ResourceRef(parent=ExperimentRef(experiment="XNAT_E00001"), resource_label="BIDS")


class TestFindResourceFiles:
    def test_lists_the_resource_and_filters_the_rows(self) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": BIDS_ROWS}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*neuromel.json"], patterns=[]
        )

        client.get_json.assert_called_once_with(
            "/data/experiments/XNAT_E00001/resources/BIDS/files"
        )
        assert _paths(files) == ["sub-01/ses-01/anat/sub-01_ses-01_neuromel.json"]

    def test_a_scan_resource_lists_under_the_scan(self) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": []}}
        ref = ResourceRef(
            parent=ScanRef(experiment=ExperimentRef(experiment="XNAT_E00001"), scan_id="3"),
            resource_label="DICOM",
        )

        DownloadService(client).find_resource_files(ref, globs=["*"], patterns=[])

        client.get_json.assert_called_once_with(
            "/data/experiments/XNAT_E00001/scans/3/resources/DICOM/files"
        )


class TestDownloadResourceFiles:
    def test_each_file_lands_under_its_relative_path(self, tmp_path: Path) -> None:
        base = "/data/experiments/XNAT_E00001/resources/BIDS/files"
        client, urls = _client_streaming(
            {
                f"{base}/sub-01/ses-01/anat/a.json": b"{}",
                f"{base}/top.txt": b"hello",
            }
        )
        files = [
            SelectedFile(path="sub-01/ses-01/anat/a.json", size=2),
            SelectedFile(path="top.txt", size=5),
        ]

        results = DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        assert (tmp_path / "sub-01" / "ses-01" / "anat" / "a.json").read_bytes() == b"{}"
        assert (tmp_path / "top.txt").read_bytes() == b"hello"
        assert [(r.path, r.bytes_written, r.error) for r in results] == [
            ("sub-01/ses-01/anat/a.json", 2, None),
            ("top.txt", 5, None),
        ]
        assert urls == [f"{base}/sub-01/ses-01/anat/a.json", f"{base}/top.txt"]

    def test_each_path_segment_is_url_quoted(self, tmp_path: Path) -> None:
        url = "/data/experiments/XNAT_E00001/resources/BIDS/files/my%20dir/a%23b.txt"
        client, urls = _client_streaming({url: b"x"})

        DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path="my dir/a#b.txt", size=1)], tmp_path
        )

        assert urls == [url]
        assert (tmp_path / "my dir" / "a#b.txt").read_bytes() == b"x"

    def test_a_project_resource_downloads_from_the_project(self, tmp_path: Path) -> None:
        url = "/data/projects/P1/resources/TEMPLATEFLOW/files/tpl/a.nii.gz"
        client, urls = _client_streaming({url: b"x"})
        ref = ResourceRef(parent=ProjectRef(project_id="P1"), resource_label="TEMPLATEFLOW")

        DownloadService(client).download_resource_files(
            ref, [SelectedFile(path="tpl/a.nii.gz", size=1)], tmp_path
        )

        assert urls == [url]

    @pytest.mark.parametrize(
        "hostile",
        ["../escape.txt", "a/../../escape.txt", "/etc/escape.txt", "a//b.txt", "C:/escape.txt"],
        ids=["parent", "nested-parent", "absolute", "empty-segment", "drive"],
    )
    def test_a_path_that_would_leave_the_output_directory_fails_that_file_only(
        self, tmp_path: Path, hostile: str
    ) -> None:
        out = tmp_path / "out"
        out.mkdir()
        url = "/data/experiments/XNAT_E00001/resources/BIDS/files/ok.txt"
        client, urls = _client_streaming({url: b"ok"})
        files = [SelectedFile(path=hostile, size=1), SelectedFile(path="ok.txt", size=2)]

        results = DownloadService(client).download_resource_files(SESSION_BIDS, files, out)

        assert results[0].path == hostile
        assert results[0].error
        assert results[1].error is None
        assert urls == [url]
        assert sorted(p.name for p in tmp_path.rglob("*")) == ["ok.txt", "out"]

    def test_a_failed_file_does_not_stop_the_rest(self, tmp_path: Path) -> None:
        good = "/data/experiments/XNAT_E00001/resources/BIDS/files/b.txt"
        client, _ = _client_streaming({good: b"b"})
        inner = client.stream.side_effect

        def stream(method: str, url: str, **kwargs: object) -> MagicMock:
            if url.endswith("/a.txt"):
                raise ResourceNotFoundError("file", "a.txt")
            return inner(method, url, **kwargs)

        client.stream.side_effect = stream
        files = [SelectedFile(path="a.txt", size=1), SelectedFile(path="b.txt", size=1)]

        results = DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        assert results[0].error is not None and "a.txt" in results[0].error
        assert results[0].bytes_written is None
        assert results[1].error is None
        assert not (tmp_path / "a.txt").exists()
        assert (tmp_path / "b.txt").read_bytes() == b"b"

    def test_an_expired_session_stops_the_download(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.stream.side_effect = SessionExpiredError("https://xnat.example.org")
        files = [SelectedFile(path="a.txt", size=1), SelectedFile(path="b.txt", size=1)]

        with pytest.raises(SessionExpiredError):
            DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        assert client.stream.call_count == 1

    def test_reports_each_finished_file(self, tmp_path: Path) -> None:
        url = "/data/experiments/XNAT_E00001/resources/BIDS/files/a.txt"
        client, _ = _client_streaming({url: b"a"})
        seen: list[str] = []

        DownloadService(client).download_resource_files(
            SESSION_BIDS,
            [SelectedFile(path="a.txt", size=1)],
            tmp_path,
            on_file_done=lambda result: seen.append(result.path),
        )

        assert seen == ["a.txt"]
