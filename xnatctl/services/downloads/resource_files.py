"""Selective download of individual files from one resource.

The whole-resource path streams one ZIP; this one lists the resource's files,
keeps the rows a glob or regex selects, and fetches each through the
per-file endpoint (``.../resources/{label}/files/{path}``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from xnatctl.core.exceptions import AuthenticationError, XNATCtlError
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.models.hierarchy import ResourceRef

from ..base import BaseService
from ..hierarchy import HierarchyService
from ..resources import ResourceService
from .shared import _safe_output_path
from .transport import stream_to_file

logger = logging.getLogger(__name__)

# The optional parent segments of a file URI, in the order XNAT nests them:
# /data[/projects/P][/subjects/S][/experiments/E][/scans/N]/resources/R/files/...
_PARENT_MARKERS = ("projects", "subjects", "experiments", "scans")


@dataclass(frozen=True)
class SelectedFile:
    """One file of a resource that a filter selected."""

    path: str
    """Path inside the resource, ``/``-separated (``sub-01/anat/x.nii.gz``)."""
    size: int | None
    """Size in bytes from the server's listing, or None when it gave none."""


@dataclass(frozen=True)
class FileDownloadResult:
    """The outcome of downloading one :class:`SelectedFile`."""

    path: str
    bytes_written: int | None
    error: str | None = None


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


def _relative_path(row: dict[str, Any]) -> str | None:
    uri = row.get("URI")
    if isinstance(uri, str) and uri:
        path = _relative_path_from_uri(uri)
        if path:
            return path
    name = row.get("Name")
    return name if isinstance(name, str) and name else None


def _size(row: dict[str, Any]) -> int | None:
    value = row.get("Size")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _selected(path: str, globs: Sequence[str], patterns: Sequence[re.Pattern[str]]) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatchcase(path, g) or fnmatchcase(name, g) for g in globs) or any(
        p.search(path) for p in patterns
    )


def select_resource_files(
    rows: Iterable[dict[str, Any]],
    *,
    globs: Sequence[str],
    patterns: Sequence[re.Pattern[str]],
) -> list[SelectedFile]:
    """Keep the file rows that any glob or regex selects.

    A glob matches the path inside the resource or the bare file name, so
    ``x.json`` finds a nested ``a/b/x.json``; matching is case-sensitive on
    every platform. A regex is searched in the path. A path listed twice is
    kept once.

    Args:
        rows: Raw file rows from :meth:`ResourceService.list_file_rows`.
        globs: Shell-style patterns.
        patterns: Compiled regular expressions.

    Returns:
        The selected files, sorted by path.
    """
    selected: dict[str, SelectedFile] = {}
    for row in rows:
        path = _relative_path(row)
        if path is None or path in selected or not _selected(path, globs, patterns):
            continue
        selected[path] = SelectedFile(path=path, size=_size(row))
    return [selected[path] for path in sorted(selected)]


class _ResourceFilesDownloadMixin(BaseService):
    def find_resource_files(
        self,
        ref: ResourceRef,
        *,
        globs: Sequence[str],
        patterns: Sequence[re.Pattern[str]],
    ) -> list[SelectedFile]:
        """List a resource's files and keep the ones a glob or regex selects.

        See :func:`select_resource_files` for how a file is matched.
        """
        rows = ResourceService(self.client).list_file_rows(ref.parent, ref.resource_label)
        return select_resource_files(rows, globs=globs, patterns=patterns)

    def download_resource_files(
        self,
        ref: ResourceRef,
        files: Sequence[SelectedFile],
        output_dir: Path,
        *,
        on_file_done: Callable[[FileDownloadResult], None] | None = None,
    ) -> list[FileDownloadResult]:
        """Download each file to ``output_dir`` under its path inside the resource.

        A path the server reports that would land outside ``output_dir`` (an
        absolute path, a ``..`` segment) or cannot be written verbatim on
        every platform fails that file only, as does any other error for one
        file; the rest still download. An authentication error stops the
        whole download, since every later file would fail the same way.

        Args:
            ref: The resource the files belong to.
            files: Files from :meth:`find_resource_files`.
            output_dir: Directory the relative paths are joined onto.
            on_file_done: Called after each file, failed or not.

        Returns:
            One result per file, in order.
        """
        results: list[FileDownloadResult] = []
        for selected in files:
            result = self._download_one(ref, selected, output_dir)
            results.append(result)
            if on_file_done is not None:
                on_file_done(result)
        return results

    def _download_one(
        self, ref: ResourceRef, selected: SelectedFile, output_dir: Path
    ) -> FileDownloadResult:
        try:
            dest = _safe_output_path(output_dir, selected.path, selected.path)
            url = HierarchyService.build_resource_path(ref, "files", *selected.path.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            streamed = stream_to_file(self.client, url, dest)
        except AuthenticationError:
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
