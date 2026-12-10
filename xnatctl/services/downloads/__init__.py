"""Download service for XNAT download operations.

Composes the mixins in the sibling modules into the single public
:class:`DownloadService`, and re-exports the names consumers import from
this package (``xnatctl.services.downloads``) today.
"""

from __future__ import annotations

from ..resources import ResourceService as ResourceService
from ..sessions import SessionService as SessionService
from .resource_files import (
    FileDownloadResult,
    ResourceFilesDownload,
    SelectedFile,
    _ResourceFilesDownloadMixin,
    select_resource_files,
)
from .resource_scan import _ResourceScanDownloadMixin
from .session import DownloadOutcome, ScanResult, _SessionDownloadMixin
from .shared import _safe_output_path as _safe_output_path
from .transport import StreamedFile, stream_to_file
from .verification import _VerificationMixin

__all__ = [
    "DownloadOutcome",
    "DownloadService",
    "FileDownloadResult",
    "ResourceFilesDownload",
    "ScanResult",
    "SelectedFile",
    "StreamedFile",
    "select_resource_files",
    "stream_to_file",
]


class DownloadService(
    _SessionDownloadMixin,
    _ResourceScanDownloadMixin,
    _ResourceFilesDownloadMixin,
    _VerificationMixin,
):
    """Service for XNAT download operations."""
