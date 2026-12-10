"""Selective download of individual files from one resource.

The whole-resource path streams one ZIP; this one lists the resource's files,
keeps the rows a glob or regex selects, and fetches each through the
per-file endpoint (``.../resources/{label}/files/{path}``).

Every path here comes from the server's listing, so it is untrusted: a file
whose path cannot be placed safely under the output directory is refused on
its own, before anything is written, and the rest still download.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from xnatctl.core.exceptions import (
    AuthenticationError,
    DownloadError,
    PathValidationError,
    RetryExhaustedError,
    ServerUnreachableError,
    XNATCtlError,
)
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.core.validation import check_no_casefold_collision
from xnatctl.models.hierarchy import ResourceRef

from ..base import BaseService
from ..hierarchy import HierarchyService
from ..verify import _md5_file
from .transport import stream_to_file

logger = logging.getLogger(__name__)

# The optional parent segments of a file URI, in the order XNAT nests them:
# /data[/projects/P][/subjects/S][/experiments/E][/scans/N]/resources/R/files/...
_PARENT_MARKERS = ("projects", "subjects", "experiments", "scans")

_DRIVE_LETTER = re.compile(r"[A-Za-z]:")
_MD5_HEX = re.compile(r"[0-9a-fA-F]{32}")

# After one of these, every later file would fail the same way (a dead
# session, or a server that is down after the whole retry ladder), so the
# run stops instead of paying that cost again for each remaining file.
_STOPS_THE_RUN = (AuthenticationError, RetryExhaustedError, ServerUnreachableError)

NOT_ATTEMPTED = "not attempted: the download stopped before this file"


@dataclass(frozen=True)
class SelectedFile:
    """One file of a resource that a filter selected."""

    path: str
    """Path inside the resource, ``/``-separated (``sub-01/anat/x.nii.gz``)."""
    size: int | None
    """Size in bytes from the server's listing, or None when it gave none."""
    digest: str | None = None
    """The server's MD5 for the file, when its listing has one."""
    error: str | None = None
    """Why this file will not be downloaded, or None if it will be."""


@dataclass(frozen=True)
class FileDownloadResult:
    """The outcome of one :class:`SelectedFile`."""

    path: str
    bytes_written: int | None
    error: str | None = None
    not_attempted: bool = False
    """True when the run stopped before reaching this file."""


@dataclass(frozen=True)
class ResourceFilesDownload:
    """Every file's outcome, and the error that stopped the run early, if any."""

    results: list[FileDownloadResult]
    stopped_by: XNATCtlError | None = None


@dataclass(frozen=True)
class _Row:
    path: str | None
    name: str | None
    uri: str | None
    size: int | None
    digest: str | None


def _relative_path_from_uri(uri: str) -> str | None:
    """Read the path inside the resource from a file row's ``URI``.

    XNAT builds the URI as the resource's ``.../resources/{id}/files`` prefix
    plus the catalog entry's own relative path, unencoded. The prefix is
    matched positionally from the root, so a directory inside the resource
    that happens to be called ``resources`` or ``files`` stays in the path.
    """
    parts = uri.strip("/").split("/")
    if parts[:1] not in (["data"], ["REST"]):
        return None
    i = 1
    for marker in _PARENT_MARKERS:
        if i < len(parts) and parts[i] == marker:
            i += 2
    if parts[i : i + 1] != ["resources"] or len(parts) <= i + 3 or parts[i + 2] != "files":
        return None
    return "/".join(parts[i + 3 :])


def _text(row: dict[str, Any], key: str) -> str | None:
    value = row.get(key)
    return value if isinstance(value, str) and value else None


def _size(row: dict[str, Any]) -> int | None:
    value = row.get("Size")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_row(row: dict[str, Any]) -> _Row:
    uri = _text(row, "URI")
    digest = _text(row, "digest")
    return _Row(
        path=_relative_path_from_uri(uri) if uri else None,
        name=_text(row, "Name"),
        uri=uri,
        size=_size(row),
        digest=digest if digest and _MD5_HEX.fullmatch(digest) else None,
    )


def _selected(path: str, globs: Sequence[str], patterns: Sequence[re.Pattern[str]]) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatchcase(path, g) or fnmatchcase(name, g) for g in globs) or any(
        p.search(path) for p in patterns
    )


def _flag_case_collisions(files: list[SelectedFile]) -> list[SelectedFile]:
    seen: set[str] = set()
    colliding: set[str] = set()
    for f in files:
        try:
            check_no_casefold_collision(f.path, seen, "file path")
        except PathValidationError:
            colliding.add(f.path.casefold())
    return [
        replace(
            f,
            error=f.error
            or "differs from another selected file only in letter case, so the two would "
            "overwrite each other on Windows or macOS; neither is downloaded",
        )
        if f.path.casefold() in colliding
        else f
        for f in files
    ]


def select_resource_files(
    rows: Iterable[dict[str, Any]],
    *,
    globs: Sequence[str],
    patterns: Sequence[re.Pattern[str]],
) -> list[SelectedFile]:
    """Keep the file rows that any glob or regex selects.

    A glob must match the whole path inside the resource, or the whole file
    name: ``*`` also matches ``/`` and a leading dot, so ``*.json`` finds
    ``a/b/x.json`` and ``anat/*`` finds only a top-level ``anat`` directory.
    Matching is case-sensitive on every platform. A regex is searched in the
    path.

    A selected row is returned with ``error`` set, and is never downloaded,
    when its listing has no usable ``URI`` (so its path is unknown), when the
    same path is listed again with different content, or when its path
    differs from another selected path only in letter case. A row repeated
    with the same URI and digest is kept once.

    Args:
        rows: Raw file rows from the resource's file listing.
        globs: Shell-style patterns.
        patterns: Compiled regular expressions.

    Returns:
        The selected files, sorted by path.
    """
    by_path: dict[str, list[_Row]] = {}
    unusable: list[SelectedFile] = []
    for raw in rows:
        row = _parse_row(raw)
        if row.path is None:
            if row.name is not None and _selected(row.name, globs, patterns):
                unusable.append(
                    SelectedFile(
                        path=row.name,
                        size=row.size,
                        error="the server's listing has no usable URI for this file, "
                        "so its path in the resource is unknown",
                    )
                )
            continue
        if _selected(row.path, globs, patterns):
            by_path.setdefault(row.path, []).append(row)

    selected: list[SelectedFile] = []
    for path in sorted(by_path):
        group = by_path[path]
        conflicting = len({(r.uri, r.digest, r.size) for r in group}) > 1
        selected.append(
            SelectedFile(
                path=path,
                size=group[0].size,
                digest=group[0].digest,
                error=f"listed {len(group)} times with different content; none is downloaded"
                if conflicting
                else None,
            )
        )
    return sorted([*_flag_case_collisions(selected), *unusable], key=lambda f: f.path)


def _destination(output_dir: Path, path: str) -> Path:
    """Where *path* is written below *output_dir*.

    Refuses the cases that would land elsewhere or not verbatim: an absolute
    or drive-letter path, a backslash, an empty, ``.`` or ``..`` segment, a
    NUL, a ``:`` on Windows (an alternate data stream there), and anything
    that resolves outside *output_dir*, through a symlink inside it included.
    Dotfiles and other ordinary names (``.bidsignore``, ``code/aux.py``)
    are written as they are.

    Raises:
        PathValidationError: If *path* is refused.
    """
    segments = path.split("/")
    problem: str | None = None
    if path.startswith("/") or _DRIVE_LETTER.match(path):
        problem = "is an absolute path"
    elif "\\" in path:
        problem = "contains a backslash"
    elif any(s in ("", ".", "..") for s in segments):
        problem = "has an empty, '.' or '..' segment"
    elif "\x00" in path:
        problem = "contains a NUL character"
    elif os.name == "nt" and ":" in path:
        problem = "contains ':', which Windows cannot write in a file name"
    if problem is None:
        dest = output_dir.joinpath(*segments)
        if dest.resolve().is_relative_to(output_dir.resolve()):
            return dest
        problem = "leads outside the output directory"
    raise PathValidationError(path, f"the server's path {problem}")


def _listing_rows(data: Any, resource_label: str) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        result_set = data.get("ResultSet")
        if isinstance(result_set, dict) and isinstance(result_set.get("Result"), list):
            return [row for row in result_set["Result"] if isinstance(row, dict)]
    raise DownloadError(
        f"The server's file listing for resource {resource_label} is not a ResultSet",
        resource_label,
    )


class _ResourceFilesDownloadMixin(BaseService):
    def find_resource_files(
        self,
        ref: ResourceRef,
        *,
        globs: Sequence[str],
        patterns: Sequence[re.Pattern[str]],
        output_dir: Path,
    ) -> list[SelectedFile]:
        """List a resource's files and keep the ones a glob or regex selects.

        See :func:`select_resource_files` for how a file is matched and when
        it is refused. A file whose path cannot be placed under
        ``output_dir`` is refused here too, so a dry run shows it.

        Raises:
            DownloadError: If the listing is not a ``ResultSet``.
        """
        data = self.client.get_json(HierarchyService.build_resource_path(ref, "files"))
        rows = _listing_rows(data, ref.resource_label)
        files = select_resource_files(rows, globs=globs, patterns=patterns)
        return [_check_destination(f, output_dir) for f in files]

    def download_resource_files(
        self,
        ref: ResourceRef,
        files: Sequence[SelectedFile],
        output_dir: Path,
        *,
        on_file_done: Callable[[FileDownloadResult], None] | None = None,
    ) -> ResourceFilesDownload:
        """Download each file to ``output_dir`` under its path inside the resource.

        A refused file (``error`` set) or any one file that fails does not
        stop the others. When the listing has the file's MD5, the download
        is checked against it, and a mismatching file is removed. An
        authentication error, exhausted retries or an unreachable server
        stop the run: the remaining files are reported as not attempted.

        Args:
            ref: The resource the files belong to.
            files: Files from :meth:`find_resource_files`.
            output_dir: Directory the relative paths are joined onto.
            on_file_done: Called after each file that was not skipped by a stop.

        Returns:
            One result per file, in order, and the error that stopped the run.
        """
        results: list[FileDownloadResult] = []
        stopped_by: XNATCtlError | None = None
        for selected in files:
            if stopped_by is not None:
                results.append(
                    FileDownloadResult(
                        path=selected.path,
                        bytes_written=None,
                        error=NOT_ATTEMPTED,
                        not_attempted=True,
                    )
                )
                continue
            try:
                result = self._download_one(ref, selected, output_dir)
            except _STOPS_THE_RUN as exc:
                stopped_by = exc
                result = FileDownloadResult(path=selected.path, bytes_written=None, error=str(exc))
            results.append(result)
            if on_file_done is not None:
                on_file_done(result)
        return ResourceFilesDownload(results=results, stopped_by=stopped_by)

    def _download_one(
        self, ref: ResourceRef, selected: SelectedFile, output_dir: Path
    ) -> FileDownloadResult:
        if selected.error is not None:
            return FileDownloadResult(path=selected.path, bytes_written=None, error=selected.error)
        try:
            dest = _destination(output_dir, selected.path)
            url = HierarchyService.build_resource_path(ref, "files", *selected.path.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            streamed = stream_to_file(self.client, url, dest)
            if selected.digest is not None:
                actual = _md5_file(dest)
                if actual != selected.digest.lower():
                    dest.unlink(missing_ok=True)
                    return FileDownloadResult(
                        path=selected.path,
                        bytes_written=None,
                        error=f"MD5 mismatch: the server lists {selected.digest.lower()}, "
                        f"the download has {actual}; the file was removed",
                    )
        except _STOPS_THE_RUN:
            raise
        except (XNATCtlError, OSError) as exc:
            logger.exception(
                "Downloading %s from resource %s failed",
                selected.path,
                ref.resource_label,
                extra={FILE_ONLY_ATTR: True},
            )
            return FileDownloadResult(path=selected.path, bytes_written=None, error=str(exc))
        return FileDownloadResult(path=selected.path, bytes_written=streamed.bytes_written)


def _check_destination(selected: SelectedFile, output_dir: Path) -> SelectedFile:
    if selected.error is not None:
        return selected
    try:
        _destination(output_dir, selected.path)
    except PathValidationError as exc:
        return replace(selected, error=str(exc))
    return selected
