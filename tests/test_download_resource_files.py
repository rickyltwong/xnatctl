"""Selective download of individual files from one resource."""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from xnatctl.core.client import XNATClient
from xnatctl.core.exceptions import (
    NetworkError,
    PermissionDeniedError,
    RequestTimeoutError,
    ResourceNotFoundError,
    RetryExhaustedError,
    ServerError,
    ServerUnreachableError,
    SessionExpiredError,
    XNATCtlError,
)
from xnatctl.models.hierarchy import ExperimentRef, ProjectRef, ResourceRef, ScanRef
from xnatctl.services.downloads import (
    DownloadService,
    SelectedFile,
    select_resource_files,
)

SESSION_URI = "/data/experiments/XNAT_E00001/resources/1234/files"
BASE = "/data/experiments/XNAT_E00001/resources/BIDS/files"


def _row(
    rel: str,
    size: int | str | None = 10,
    *,
    uri_prefix: str = SESSION_URI,
    digest: str | None = None,
) -> dict:
    row = {
        "Name": rel.rsplit("/", 1)[-1],
        "Size": size,
        "URI": f"{uri_prefix}/{rel}",
        "collection": "BIDS",
    }
    if digest is not None:
        row["digest"] = digest
    return row


BIDS_ROWS = [
    _row("dataset_description.json", 100),
    _row("sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz", "5000"),
    _row("sub-01/ses-01/anat/sub-01_ses-01_neuromel.json", 3000),
    _row("sub-01/ses-01/anat/sub-01_ses-01_neuromel.nii.gz", 13000000),
    _row("sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz", 9000),
]


def _paths(files: list[SelectedFile]) -> list[str]:
    return [f.path for f in files]


def _md5(body: bytes) -> str:
    return hashlib.md5(body).hexdigest()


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

    def test_a_glob_with_a_directory_is_anchored_at_the_resource_root(self) -> None:
        assert select_resource_files(BIDS_ROWS, globs=["anat/*"], patterns=[]) == []
        files = select_resource_files(BIDS_ROWS, globs=["*/func/*"], patterns=[])

        assert _paths(files) == ["sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz"]

    def test_a_star_matches_a_leading_dot(self) -> None:
        rows = [_row(".bidsignore"), _row(".heudiconv/01/info/dicominfo.tsv"), _row("a.txt")]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert _paths(files) == [".bidsignore", ".heudiconv/01/info/dicominfo.tsv", "a.txt"]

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

    def test_a_regex_matches_the_directory_part(self) -> None:
        files = select_resource_files(BIDS_ROWS, globs=[], patterns=[re.compile("/func/")])

        assert _paths(files) == ["sub-01/ses-01/func/sub-01_ses-01_task-rest_bold.nii.gz"]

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

    def test_a_row_repeated_with_the_same_content_is_selected_once(self) -> None:
        rows = [*BIDS_ROWS, _row("dataset_description.json", 100)]

        files = select_resource_files(rows, globs=["dataset_*"], patterns=[])

        assert files == [SelectedFile(path="dataset_description.json", size=100)]

    def test_a_path_listed_twice_with_different_content_is_refused(self) -> None:
        rows = [
            _row("a.txt", 1, digest=_md5(b"a")),
            _row("a.txt", 1, digest=_md5(b"b")),
        ]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert len(files) == 1
        assert files[0].path == "a.txt"
        assert files[0].error is not None and "listed 2 times" in files[0].error

    def test_paths_that_differ_only_in_case_are_all_refused(self) -> None:
        rows = [_row("doc/README"), _row("doc/readme"), _row("doc/other")]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert [(f.path, f.error is not None) for f in files] == [
            ("doc/README", True),
            ("doc/other", False),
            ("doc/readme", True),
        ]
        assert files[0].error is not None and "letter case" in files[0].error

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

    @pytest.mark.parametrize(
        "row",
        [
            {"Name": "notes.txt", "Size": 5},
            {"Name": "notes.txt", "Size": 5, "URI": "/odd/path/notes.txt"},
            {"Name": "notes.txt", "Size": 5, "URI": f"{SESSION_URI}/"},
        ],
        ids=["no-uri", "unparsable-uri", "uri-without-a-path"],
    )
    def test_a_row_without_a_usable_uri_is_refused_whether_or_not_it_matches(
        self, row: dict
    ) -> None:
        rows = [_row("deep/y.json"), row]

        files = select_resource_files(rows, globs=["deep/*"], patterns=[])

        assert [(f.path, f.error is not None) for f in files] == [
            ("deep/y.json", False),
            ("notes.txt", True),
        ]
        assert files[1].error is not None and "no usable URI" in files[1].error

    def test_a_row_with_neither_name_nor_uri_is_refused_too(self) -> None:
        files = select_resource_files([{"Size": 3}], globs=["nothing"], patterns=[])

        assert len(files) == 1
        assert files[0].error is not None and "no usable URI" in files[0].error

    def test_an_unparsable_size_is_reported_as_unknown(self) -> None:
        rows = [_row("a.txt", size=""), _row("b.txt", size="n/a")]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert [f.size for f in files] == [None, None]

    def test_only_an_md5_digest_is_kept(self) -> None:
        rows = [_row("a.txt", digest=_md5(b"a").upper()), _row("b.txt", digest="sha256:abc")]

        files = select_resource_files(rows, globs=["*"], patterns=[])

        assert [f.digest for f in files] == [_md5(b"a").upper(), None]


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


def _caused_by(exc: XNATCtlError, cause: Exception) -> XNATCtlError:
    exc.__cause__ = cause
    return exc


def _exhausted_on(last_error: Exception) -> RetryExhaustedError:
    return RetryExhaustedError("request", 4, last_error)


URL = "https://xnat.example.org"
_STOPS = [
    SessionExpiredError(URL),
    PermissionDeniedError("forbidden"),
    ServerUnreachableError(URL),
    _caused_by(RequestTimeoutError(URL, 10), httpx.ConnectTimeout("connect")),
    _exhausted_on(ServerUnreachableError(URL)),
    *(_exhausted_on(ServerError(code, "GET", "/x")) for code in (429, 502, 503, 504)),
]
_STOP_IDS = [
    "session-expired",
    "forbidden",
    "unreachable",
    "connect-timeout",
    "retries-exhausted-unreachable",
    "retries-exhausted-429",
    "retries-exhausted-502",
    "retries-exhausted-503",
    "retries-exhausted-504",
]
_PER_FILE = [
    ResourceNotFoundError("file", "a.txt"),
    _exhausted_on(ServerError(500, "GET", "/x")),
    _exhausted_on(NetworkError(URL, "Timeout after 300s")),
    _caused_by(
        RequestTimeoutError(URL, 300, "GET /x timed out while streaming the body"),
        httpx.ReadTimeout("read"),
    ),
]
_PER_FILE_IDS = [
    "not-found",
    "retries-exhausted-500",
    "retries-exhausted-network",
    "read-timeout-mid-body",
]


SESSION_BIDS = ResourceRef(parent=ExperimentRef(experiment="XNAT_E00001"), resource_label="BIDS")

HOSTILE_PATHS = [
    "../escape.txt",
    "a/../../escape.txt",
    "/etc/escape.txt",
    "a//b.txt",
    "./a.txt",
    "a\\..\\escape.txt",
    "a\x00b.txt",
    "a\nb.txt",
    "a\x1fb.txt",
    "a\x7fb.txt",
    "a\x9bb.txt",
    "...",
    "a/.../b.txt",
    " ",
    "a/ /b.txt",
    "a/　/b.txt",
]
HOSTILE_IDS = [
    "parent",
    "nested-parent",
    "absolute",
    "empty-segment",
    "dot-segment",
    "backslash",
    "nul",
    "newline",
    "control",
    "delete",
    "c1-control",
    "dots-only",
    "nested-dots-only",
    "space-only",
    "nested-space-only",
    "nested-ideographic-space-only",
]
ORDINARY_PATHS = [
    ".bidsignore",
    ".heudiconv/01/info/dicominfo.tsv",
    "code/convert.py",
    "derivatives/sub-01/mask.nii.gz",
]
WINDOWS_ONLY_REFUSED = "logs/run_2026-01-01T12:00:00.log"
WINDOWS_ONLY_PATHS = [
    "C:/escape.txt",
    "a:b.txt",
    WINDOWS_ONLY_REFUSED,
    "a?b.txt",
    "a*b.txt",
    "a<b.txt",
    "a>b.txt",
    'a"b.txt',
    "a|b.txt",
    "notes.",
    "dir /x.txt",
    "code/aux.py",
    "CON",
    "logs/nul.txt",
    "com1.log",
    "LPT9",
    "nul .txt",
    "logs/con  .tar.gz",
    "CONIN$",
    "conout$.log",
]


class TestFindResourceFiles:
    def test_lists_the_resource_and_filters_the_rows(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": BIDS_ROWS}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*neuromel.json"], patterns=[], output_dir=tmp_path
        )

        client.get_json.assert_called_once_with(BASE)
        assert files == [
            SelectedFile(path="sub-01/ses-01/anat/sub-01_ses-01_neuromel.json", size=3000)
        ]

    def test_a_scan_resource_lists_under_the_scan(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": []}}
        ref = ResourceRef(
            parent=ScanRef(experiment=ExperimentRef(experiment="XNAT_E00001"), scan_id="3"),
            resource_label="DICOM",
        )

        DownloadService(client).find_resource_files(
            ref, globs=["*"], patterns=[], output_dir=tmp_path
        )

        client.get_json.assert_called_once_with(
            "/data/experiments/XNAT_E00001/scans/3/resources/DICOM/files"
        )

    @pytest.mark.parametrize(
        "payload",
        [{}, {"ResultSet": {"Result": "none"}}, {"error": "x"}, "text", [1]],
        ids=["empty-object", "result-not-a-list", "other-object", "string", "list-of-non-rows"],
    )
    def test_a_listing_that_is_not_a_result_set_is_an_error(
        self, tmp_path: Path, payload: object
    ) -> None:
        client = MagicMock()
        client.get_json.return_value = payload

        with pytest.raises(XNATCtlError, match="Unexpected response while listing"):
            DownloadService(client).find_resource_files(
                SESSION_BIDS, globs=["*"], patterns=[], output_dir=tmp_path
            )

    def test_a_result_set_without_rows_is_an_empty_listing(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*"], patterns=[], output_dir=tmp_path
        )

        assert files == []

    def test_a_listing_where_no_row_has_a_usable_uri_is_an_error(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.get_json.return_value = {
            "ResultSet": {"Result": [{"Name": "a.txt"}, {"Name": "b.txt", "URI": "/x"}]}
        }

        with pytest.raises(XNATCtlError, match="none of its 2 rows has a usable URI"):
            DownloadService(client).find_resource_files(
                SESSION_BIDS, globs=["nothing"], patterns=[], output_dir=tmp_path
            )

    @pytest.mark.parametrize("hostile", HOSTILE_PATHS, ids=HOSTILE_IDS)
    def test_a_path_that_cannot_be_placed_is_flagged_before_download(
        self, tmp_path: Path, hostile: str
    ) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": [_row(hostile), _row("ok.txt")]}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*"], patterns=[], output_dir=tmp_path
        )

        flagged = {f.path: f.error for f in files}
        assert flagged["ok.txt"] is None
        # The reason only: the path is shown beside it, escaped where needed.
        assert flagged[hostile] is not None and flagged[hostile].startswith("the server's path ")

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
    def test_a_symlink_inside_the_output_directory_is_not_followed_out(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        outside = tmp_path / "outside"
        out.mkdir()
        outside.mkdir()
        (out / "link").symlink_to(outside, target_is_directory=True)
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": [_row("link/x.txt")]}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*"], patterns=[], output_dir=out
        )

        assert files[0].error is not None and "outside the output directory" in files[0].error

    @pytest.mark.parametrize("ordinary", ORDINARY_PATHS)
    def test_dotfiles_and_ordinary_names_are_not_flagged(
        self, tmp_path: Path, ordinary: str
    ) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": [_row(ordinary)]}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*"], patterns=[], output_dir=tmp_path
        )

        assert files == [SelectedFile(path=ordinary, size=10)]

    @pytest.mark.parametrize("path", WINDOWS_ONLY_PATHS)
    def test_a_name_windows_cannot_write_is_flagged_only_on_windows(
        self, tmp_path: Path, path: str
    ) -> None:
        client = MagicMock()
        client.get_json.return_value = {"ResultSet": {"Result": [_row(path)]}}

        files = DownloadService(client).find_resource_files(
            SESSION_BIDS, globs=["*"], patterns=[], output_dir=tmp_path
        )

        if sys.platform == "win32":
            assert files[0].error is not None and "Windows" in files[0].error
        else:
            assert files[0].error is None

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
    def test_a_symlink_loop_inside_the_output_directory_fails_only_that_file(
        self, tmp_path: Path
    ) -> None:
        out = tmp_path / "out"
        out.mkdir()
        (out / "loop").symlink_to(out / "loop")
        client = MagicMock()
        client.get_json.return_value = {
            "ResultSet": {"Result": [_row("loop/x.txt"), _row("ok.txt")]}
        }
        service = DownloadService(client)

        files = service.find_resource_files(SESSION_BIDS, globs=["*"], patterns=[], output_dir=out)
        client.stream.side_effect = _client_streaming({f"{BASE}/ok.txt": b"ok"})[
            0
        ].stream.side_effect
        outcome = service.download_resource_files(SESSION_BIDS, files, out)

        assert [(r.path, r.error is None) for r in outcome.results] == [
            ("loop/x.txt", False),
            ("ok.txt", True),
        ]


class TestDownloadResourceFiles:
    def test_each_file_lands_under_its_relative_path(self, tmp_path: Path) -> None:
        client, urls = _client_streaming(
            {f"{BASE}/sub-01/ses-01/anat/a.json": b"{}", f"{BASE}/top.txt": b"hello"}
        )
        files = [
            SelectedFile(path="sub-01/ses-01/anat/a.json", size=2),
            SelectedFile(path="top.txt", size=5),
        ]

        outcome = DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        assert (tmp_path / "sub-01" / "ses-01" / "anat" / "a.json").read_bytes() == b"{}"
        assert (tmp_path / "top.txt").read_bytes() == b"hello"
        assert [(r.path, r.bytes_written, r.error) for r in outcome.results] == [
            ("sub-01/ses-01/anat/a.json", 2, None),
            ("top.txt", 5, None),
        ]
        assert outcome.stopped_by is None
        assert urls == [f"{BASE}/sub-01/ses-01/anat/a.json", f"{BASE}/top.txt"]

    @pytest.mark.parametrize("ordinary", ORDINARY_PATHS)
    def test_dotfiles_and_ordinary_names_download(self, tmp_path: Path, ordinary: str) -> None:
        client, _ = _client_streaming({f"{BASE}/{ordinary}": b"x"})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path=ordinary, size=1)], tmp_path
        )

        assert outcome.results[0].error is None
        assert tmp_path.joinpath(*ordinary.split("/")).read_bytes() == b"x"

    @pytest.mark.skipif(sys.platform == "win32", reason="refused on Windows")
    def test_a_colon_in_a_name_downloads_on_posix(self, tmp_path: Path) -> None:
        url = f"{BASE}/logs/run_2026-01-01T12%3A00%3A00.log"
        client, urls = _client_streaming({url: b"log"})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path=WINDOWS_ONLY_REFUSED, size=3)], tmp_path
        )

        assert outcome.results[0].error is None
        assert urls == [url]
        assert (tmp_path / "logs" / "run_2026-01-01T12:00:00.log").read_bytes() == b"log"

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows-only refusals")
    @pytest.mark.parametrize("path", WINDOWS_ONLY_PATHS)
    def test_a_name_windows_cannot_write_is_never_requested_on_windows(
        self, tmp_path: Path, path: str
    ) -> None:
        client, urls = _client_streaming({})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path=path, size=1)], tmp_path
        )

        assert outcome.results[0].error is not None
        assert urls == []

    def test_each_path_segment_is_url_quoted(self, tmp_path: Path) -> None:
        url = f"{BASE}/my%20dir/a%23b.txt"
        client, urls = _client_streaming({url: b"x"})

        DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path="my dir/a#b.txt", size=1)], tmp_path
        )

        assert urls == [url]

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses '?' in a name")
    def test_a_question_mark_is_url_quoted(self, tmp_path: Path) -> None:
        url = f"{BASE}/a%3Fb.txt"
        client, urls = _client_streaming({url: b"x"})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path="a?b.txt", size=1)], tmp_path
        )

        assert outcome.results[0].error is None
        assert urls == [url]
        assert (tmp_path / "a?b.txt").read_bytes() == b"x"

    def test_a_project_resource_downloads_from_the_project(self, tmp_path: Path) -> None:
        url = "/data/projects/P1/resources/TEMPLATEFLOW/files/tpl/a.nii.gz"
        client, urls = _client_streaming({url: b"x"})
        ref = ResourceRef(parent=ProjectRef(project_id="P1"), resource_label="TEMPLATEFLOW")

        DownloadService(client).download_resource_files(
            ref, [SelectedFile(path="tpl/a.nii.gz", size=1)], tmp_path
        )

        assert urls == [url]

    def test_a_refused_file_is_reported_and_never_requested(self, tmp_path: Path) -> None:
        client, urls = _client_streaming({f"{BASE}/ok.txt": b"ok"})
        files = [
            SelectedFile(path="a.txt", size=1, error="listed 2 times"),
            SelectedFile(path="ok.txt", size=2),
        ]

        outcome = DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        assert [(r.path, r.error) for r in outcome.results] == [
            ("a.txt", "listed 2 times"),
            ("ok.txt", None),
        ]
        assert urls == [f"{BASE}/ok.txt"]

    @pytest.mark.parametrize("hostile", HOSTILE_PATHS, ids=HOSTILE_IDS)
    def test_a_hostile_path_is_refused_at_download_time_too(
        self, tmp_path: Path, hostile: str
    ) -> None:
        out = tmp_path / "out"
        out.mkdir()
        client, urls = _client_streaming({f"{BASE}/ok.txt": b"ok"})
        files = [SelectedFile(path=hostile, size=1), SelectedFile(path="ok.txt", size=2)]

        outcome = DownloadService(client).download_resource_files(SESSION_BIDS, files, out)

        refused = outcome.results[0].error
        assert refused is not None and refused.startswith("the server's path ")
        assert outcome.results[1].error is None
        assert urls == [f"{BASE}/ok.txt"]
        assert sorted(p.name for p in tmp_path.rglob("*")) == ["ok.txt", "out"]

    def test_a_matching_md5_is_accepted_case_insensitively(self, tmp_path: Path) -> None:
        client, _ = _client_streaming({f"{BASE}/a.txt": b"abc"})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS,
            [SelectedFile(path="a.txt", size=3, digest=_md5(b"abc").upper())],
            tmp_path,
        )

        assert outcome.results[0].error is None
        assert (tmp_path / "a.txt").read_bytes() == b"abc"

    def test_an_md5_mismatch_fails_the_file_and_keeps_it(self, tmp_path: Path) -> None:
        (tmp_path / "a.txt").write_bytes(b"copy from an earlier run")
        client, _ = _client_streaming({f"{BASE}/a.txt": b"abc"})

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, [SelectedFile(path="a.txt", size=3, digest=_md5(b"xyz"))], tmp_path
        )

        result = outcome.results[0]
        assert result.error == (
            f"MD5 differs from the catalog (expected {_md5(b'xyz')}, got {_md5(b'abc')}); "
            "the file is kept"
        )
        assert result.bytes_written == 3
        assert outcome.stopped_by is None
        assert (tmp_path / "a.txt").read_bytes() == b"abc"

    @pytest.mark.parametrize("failure", _PER_FILE, ids=_PER_FILE_IDS)
    def test_a_failed_file_does_not_stop_the_rest(self, tmp_path: Path, failure: Exception) -> None:
        client, _ = _client_streaming({f"{BASE}/b.txt": b"b"})
        inner = client.stream.side_effect

        def stream(method: str, url: str, **kwargs: object) -> MagicMock:
            if url.endswith("/a.txt"):
                raise failure
            return inner(method, url, **kwargs)

        client.stream.side_effect = stream
        files = [SelectedFile(path="a.txt", size=1), SelectedFile(path="b.txt", size=1)]

        outcome = DownloadService(client).download_resource_files(SESSION_BIDS, files, tmp_path)

        first, second = outcome.results
        assert first.error == str(failure)
        assert first.bytes_written is None and not first.not_attempted
        assert second.error is None
        assert outcome.stopped_by is None
        assert not (tmp_path / "a.txt").exists()
        assert (tmp_path / "b.txt").read_bytes() == b"b"

    @pytest.mark.parametrize("stop", _STOPS, ids=_STOP_IDS)
    def test_a_run_wide_failure_stops_and_reports_the_rest_as_not_attempted(
        self, tmp_path: Path, stop: Exception
    ) -> None:
        client, _ = _client_streaming({f"{BASE}/a.txt": b"a"})
        inner = client.stream.side_effect

        def stream(method: str, url: str, **kwargs: object) -> MagicMock:
            if url.endswith("/b.txt"):
                raise stop
            return inner(method, url, **kwargs)

        client.stream.side_effect = stream
        files = [SelectedFile(path=p, size=1) for p in ("a.txt", "b.txt", "c.txt", "d.txt")]
        done: list[str] = []

        outcome = DownloadService(client).download_resource_files(
            SESSION_BIDS, files, tmp_path, on_file_done=lambda r: done.append(r.path)
        )

        assert outcome.stopped_by is stop
        assert [(r.path, r.error is None, r.not_attempted) for r in outcome.results] == [
            ("a.txt", True, False),
            ("b.txt", False, False),
            ("c.txt", False, True),
            ("d.txt", False, True),
        ]
        assert client.stream.call_count == 2
        assert done == ["a.txt", "b.txt"]
        assert (tmp_path / "a.txt").read_bytes() == b"a"

    def test_reports_each_finished_file(self, tmp_path: Path) -> None:
        client, _ = _client_streaming({f"{BASE}/a.txt": b"a"})
        seen: list[str] = []

        DownloadService(client).download_resource_files(
            SESSION_BIDS,
            [SelectedFile(path="a.txt", size=1)],
            tmp_path,
            on_file_done=lambda result: seen.append(result.path),
        )

        assert seen == ["a.txt"]


def _real_client(handler: Callable[[httpx.Request], httpx.Response]) -> XNATClient:
    client = XNATClient(base_url=URL, session_token="TOKEN", max_retries=2)
    client._client = httpx.Client(base_url=client.base_url, transport=httpx.MockTransport(handler))
    return client


class TestStopRulesThroughTheClient:
    """The stop rules against the errors the real client raises, retry ladder included."""

    FILES = [SelectedFile(path="a.txt", size=1), SelectedFile(path="b.txt", size=1)]

    def test_a_connect_timeout_stops_the_run(self, tmp_path: Path) -> None:
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(request.url.path)
            raise httpx.ConnectTimeout("connect timed out", request=request)

        outcome = DownloadService(_real_client(handler)).download_resource_files(
            SESSION_BIDS, self.FILES, tmp_path
        )

        assert isinstance(outcome.stopped_by, RequestTimeoutError)
        assert isinstance(outcome.stopped_by.__cause__, httpx.ConnectTimeout)
        assert [(r.path, r.not_attempted) for r in outcome.results] == [
            ("a.txt", False),
            ("b.txt", True),
        ]
        assert requested == [f"{BASE}/a.txt"]

    def test_a_503_that_outlasts_the_retries_stops_the_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("xnatctl.core.transport.time.sleep", lambda _seconds: None)
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(request.url.path)
            return httpx.Response(503, text="busy")

        outcome = DownloadService(_real_client(handler)).download_resource_files(
            SESSION_BIDS, self.FILES, tmp_path
        )

        assert isinstance(outcome.stopped_by, RetryExhaustedError)
        assert isinstance(outcome.stopped_by.last_error, ServerError)
        assert outcome.stopped_by.last_error.status_code == 503
        assert [(r.path, r.not_attempted) for r in outcome.results] == [
            ("a.txt", False),
            ("b.txt", True),
        ]
        assert requested == [f"{BASE}/a.txt"] * 3
        assert not (tmp_path / "a.txt").exists()
