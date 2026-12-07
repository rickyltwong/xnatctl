"""Server URL and port validation.

Covers the network-facing side of a profile or CLI option: the XNAT server
URL (:func:`validate_server_url`, :func:`validate_url_or_none`) and a TCP
port (:func:`validate_port`).
"""

from __future__ import annotations

from urllib.parse import urlparse

from xnatctl.core.exceptions import InvalidPortError, InvalidURLError
from xnatctl.core.redact import redact_url_userinfo

MIN_PORT = 1
MAX_PORT = 65535

ALLOWED_URL_SCHEMES = {"http", "https"}


def validate_server_url(url: str) -> str:
    """Validate XNAT server URL and return normalized form.

    Args:
        url: Server URL to validate.

    Returns:
        Normalized URL (trailing slash removed).

    Raises:
        InvalidURLError: If URL is malformed or uses unsupported scheme.
    """
    if not url or not isinstance(url, str):
        raise InvalidURLError(str(url), "URL cannot be empty")

    url = url.strip()
    if not url:
        raise InvalidURLError(url, "URL cannot be empty")

    safe = redact_url_userinfo(url)

    try:
        parsed = urlparse(url)
    except ValueError as e:
        raise InvalidURLError(safe, f"Failed to parse URL: {redact_url_userinfo(str(e))}") from e

    if not parsed.scheme:
        raise InvalidURLError(safe, "URL must include scheme (http:// or https://)")

    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES:
        raise InvalidURLError(
            safe,
            f"Unsupported scheme '{parsed.scheme}'. Use http or https.",
        )

    if not parsed.netloc:
        raise InvalidURLError(safe, "URL must include hostname")

    if parsed.username or parsed.password:
        raise InvalidURLError(
            safe,
            "Do not embed credentials in the URL. Use a profile, "
            "XNAT_USER/XNAT_PASS, or `xnatctl auth login`.",
        )

    return url.rstrip("/")


def validate_url_or_none(url: str | None) -> str | None:
    """Validate URL if provided, or return None."""
    if url is None or (isinstance(url, str) and not url.strip()):
        return None
    return validate_server_url(url)


def validate_port(port: int | str | None, allow_none: bool = False) -> int | None:
    """Validate port number.

    Args:
        port: Port number to validate.
        allow_none: If True, None is a valid value.

    Returns:
        Validated port number or None.

    Raises:
        InvalidPortError: If port is invalid.
    """
    if port is None:
        if allow_none:
            return None
        raise InvalidPortError(port)

    try:
        port_int = int(port)
    except (ValueError, TypeError) as e:
        raise InvalidPortError(port) from e

    if port_int < MIN_PORT or port_int > MAX_PORT:
        raise InvalidPortError(port)

    return port_int
