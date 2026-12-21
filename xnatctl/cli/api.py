"""Raw API access commands for xnatctl.

Provides direct access to XNAT REST endpoints as an escape hatch.
"""

from __future__ import annotations

import json as json_module
import os
import re
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import click
import httpx

from xnatctl.cli.common import (
    Context,
    global_options,
    handle_errors,
    require_auth,
)
from xnatctl.core.exceptions import (
    RequestTimeoutError,
    RetryExhaustedError,
    ServerError,
    ServerUnreachableError,
    XNATConnectionError,
)
from xnatctl.core.output import OutputFormat, print_json, print_output, print_warning

_PARAMS_HELP = (
    "Query parameters as key=value (can repeat). "
    "Values appear in the URL query string and may be logged by the XNAT "
    "server's access log. Do not use for secrets; pass credentials via "
    "-d / --file JSON body instead."
)

_STDIN_SENTINEL = "-"

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _expand_env(raw: str) -> str:
    referenced: set[str] = set()
    for braced, bare in _ENV_VAR_RE.findall(raw):
        name = braced or bare
        if name:
            referenced.add(name)
    if referenced:
        missing = sorted(name for name in referenced if name not in os.environ)
        if missing:
            print_warning(f"Environment variable(s) not set: {', '.join(missing)}")
    return os.path.expandvars(raw)


def _read_body(
    data: str | None,
    file_path: str | None,
) -> tuple[bytes | str | None, object, bytes | None, str | None]:
    """Resolve the request body from ``-d``, ``--file``, or stdin.

    Handles three input shapes:

    * ``-d <string>``: env-vars are expanded, then the JSON-or-raw decision
      tree is applied. JSON-decodable input becomes ``json_body``; anything
      else becomes the raw string ``body``.
    * ``--file <path>``: file contents are read as bytes. UTF-8 decoded input
      passes through the same JSON-or-raw branch. Non-UTF-8 bytes are sent
      as raw bytes (binary-safe). Env-var expansion is NOT applied to file
      contents.
    * ``-d -`` or ``--file -``: stdin is read once as bytes and follows the
      same UTF-8 / JSON-or-raw branch as ``--file``. Env-var expansion is NOT
      applied to stdin bytes. Specifying both ``-d -`` and ``--file -`` is a
      usage error.

    Args:
        data: Value of the ``-d`` / ``--data`` option (may be the literal
            ``-`` sentinel for stdin).
        file_path: Value of the ``--file`` option (may be the literal ``-``
            sentinel for stdin).

    Returns:
        ``(body, json_body, raw_bytes, decoded_text)``. ``body`` /
        ``json_body`` are the values passed to the HTTP client; at most
        one is non-None. ``raw_bytes`` and ``decoded_text`` carry the
        underlying bytes and UTF-8 decode (when available) for callers
        that need to drive content-type detection or send the body
        verbatim under an explicit ``Content-Type``. ``(None, None,
        None, None)`` indicates no body was given.

    Raises:
        click.UsageError: If both ``-d -`` and ``--file -`` are passed.
    """
    data_is_stdin = data == _STDIN_SENTINEL
    file_is_stdin = file_path == _STDIN_SENTINEL

    if data_is_stdin and file_is_stdin:
        raise click.UsageError("cannot combine -d - and --file -")

    body: bytes | str | None = None
    json_body: object = None
    raw_bytes: bytes | None = None
    decoded_text: str | None = None

    if data_is_stdin or file_is_stdin:
        raw_bytes = sys.stdin.buffer.read()
        try:
            decoded_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            body = raw_bytes
        else:
            try:
                json_body = json_module.loads(decoded_text)
            except json_module.JSONDecodeError:
                body = decoded_text
        return body, json_body, raw_bytes, decoded_text

    if file_path:
        with open(file_path, "rb") as f:
            raw_bytes = f.read()
        try:
            decoded_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            body = raw_bytes
        else:
            try:
                json_body = json_module.loads(decoded_text)
            except json_module.JSONDecodeError:
                body = decoded_text
        return body, json_body, raw_bytes, decoded_text

    if data:
        expanded = _expand_env(data)
        decoded_text = expanded
        try:
            json_body = json_module.loads(expanded)
        except json_module.JSONDecodeError:
            body = expanded
        return body, json_body, raw_bytes, decoded_text

    return None, None, None, None


_EXTENSION_CONTENT_TYPES: dict[str, str] = {
    ".json": "application/json",
    ".txt": "text/plain",
    ".xml": "application/xml",
}


def _split_param(param: str) -> tuple[str, str] | None:
    depth = 0
    for i, ch in enumerate(param):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif ch == "=" and depth == 0:
            return param[:i], param[i + 1 :]
    return None


def _is_text_content_type(content_type: str) -> bool:
    ct = content_type.lower().split(";")[0].strip()
    if ct.startswith("text/"):
        return True
    return ct in {
        "application/json",
        "application/xml",
        "application/xhtml+xml",
        "application/javascript",
    }


def _detect_content_type(
    file_path: Path | str | None,
    raw_bytes: bytes | None,
    decoded_text: str | None,
) -> str | None:
    """Auto-detect a request ``Content-Type`` from a file body.

    Args:
        file_path: Path supplied via ``--file``, or ``None`` when no
            file is in use.
        raw_bytes: The file's bytes as read from disk, or ``None`` when
            no file is in use.  Reserved for future content-sniffing
            extensions; not inspected by the current rule set.
        decoded_text: The file's UTF-8 decoded text, or ``None`` when
            decoding failed.  ``None`` always maps to
            ``application/octet-stream`` regardless of extension.

    Returns:
        A MIME type string when detection succeeds, or ``None`` when the
        caller should fall back to the existing behavior.
    """
    del raw_bytes
    if file_path is None:
        return None
    if decoded_text is None:
        return "application/octet-stream"
    ext = os.path.splitext(os.fspath(file_path))[1].lower()
    if ext in _EXTENSION_CONTENT_TYPES:
        return _EXTENSION_CONTENT_TYPES[ext]
    return "application/octet-stream"


def _build_query_string(params: tuple[str, ...]) -> str:
    parts: list[str] = []
    for param in params:
        result = _split_param(param)
        if result is not None:
            key, value = result
            encoded_value = quote(value, safe=":/[]@!$&'()*+,;=-._~")
            parts.append(f"{key}={encoded_value}")
    return "&".join(parts)


_RESOURCE_FILES_RE = re.compile(r"/resources/[^/?]+/files(?=/[^/?])")


def _param_value(params: tuple[str, ...], key: str) -> str | None:
    for param in params:
        result = _split_param(param)
        if result is not None and result[0].lower() == key.lower():
            return result[1]
    return None


def _is_resource_file_path(path: str) -> bool:
    return _RESOURCE_FILES_RE.search(path.split("?", 1)[0]) is not None


def _maybe_add_inbody(path: str, params: tuple[str, ...], *, has_body: bool) -> tuple[str, ...]:
    inbody_value = _param_value(params, "inbody")

    if inbody_value is not None and inbody_value.lower() == "true" and not has_body:
        raise click.UsageError(
            "inbody=true set but no request body supplied; "
            "pass --file <file> or -d <data> (use '-' for stdin)"
        )

    if inbody_value is None and has_body and _is_resource_file_path(path):
        click.echo(
            "note: added inbody=true for resource file write "
            "(pass --params inbody=... to override)",
            err=True,
        )
        return (*params, "inbody=true")

    return params


@click.group()
def api() -> None:
    """Raw API access (escape hatch).

    Execute requests directly against XNAT REST endpoints.

    \b
    Examples:

        xnatctl api get /data/projects

        xnatctl api get /data/projects/MYPROJ/subjects --params columns=ID,label

        xnatctl api post /data/services/import --file payload.json
    """
    pass


@api.command("get")
@click.argument("path")
@click.option(
    "--params",
    multiple=True,
    help=_PARAMS_HELP,
)
@global_options
@handle_errors
@require_auth
def api_get(
    ctx: Context,
    path: str,
    params: tuple[str, ...],
) -> None:
    """GET request to any XNAT endpoint.

    \b
    Examples:

        xnatctl api get /data/projects

        xnatctl api get /data/projects/MYPROJ/subjects --params columns=ID,label

        xnatctl api get /xapi/users -o json
    """
    client = ctx.get_client()

    qs = _build_query_string(params)
    url = f"{path}?{qs}" if qs else path

    resp = client.get(url)

    try:
        data = resp.json()
    except (json_module.JSONDecodeError, UnicodeDecodeError):
        if ctx.output_format == OutputFormat.JSON:
            print_warning(
                f"Response from {path} is not JSON; emitting raw body. "
                "Pipe through `jq -e` if you need strict-JSON validation."
            )
        content_type = resp.headers.get("content-type", "")
        if _is_text_content_type(content_type):
            click.echo(resp.text)
        else:
            click.echo(resp.content, nl=False)
        return

    if ctx.output_format == OutputFormat.JSON:
        print_json(data)
        return

    if isinstance(data, dict) and "ResultSet" in data:
        results = data.get("ResultSet", {}).get("Result", [])
        if results and isinstance(results, list):
            columns = list(results[0].keys()) if results else []
            print_output(results, format=ctx.output_format, columns=columns)
        else:
            print_json(data)
    elif isinstance(data, list):
        if data and isinstance(data[0], dict):
            columns = list(data[0].keys())
            print_output(data, format=ctx.output_format, columns=columns)
        else:
            print_json(data)
    else:
        print_json(data)


@api.command("post")
@click.argument("path")
@click.option(
    "--params",
    multiple=True,
    help=_PARAMS_HELP,
)
@click.option(
    "--data",
    "-d",
    help=(
        "Request body (JSON string). Use '-' to read the body from stdin. "
        "Supports ${VAR} / $VAR expansion from the environment."
    ),
)
@click.option(
    "--file",
    "file_path",
    help="Read body from file. Use '-' to read from stdin.",
)
@click.option(
    "--content-type",
    "-t",
    "content_type",
    default=None,
    help=(
        "Override request Content-Type (e.g. text/plain for XNAT XSync "
        "endpoints that return 415 on application/json). Auto-detected "
        "from file extension when --file is used (.json, .txt, .xml; other "
        "extensions or non-UTF-8 content fall back to "
        "application/octet-stream)."
    ),
)
@global_options
@handle_errors
@require_auth
def api_post(
    ctx: Context,
    path: str,
    params: tuple[str, ...],
    data: str | None,
    file_path: str | None,
    content_type: str | None,
) -> None:
    """POST request to any XNAT endpoint.

    Binary files (DICOM, ZIP archives, vendor blobs, etc.) are supported via
    ``--file``: payloads that are not valid
    UTF-8 are sent as raw bytes without text decoding. Pass ``-d -`` or
    ``--file -`` to read the body from stdin (keeps secrets out of argv and
    shell history).

    Use ``--content-type/-t`` to send a non-JSON body.  This is required for
    XNAT XSync endpoints (e.g. ``/xapi/xsync/credentials/...``) which
    respond with ``415 Unsupported Media Type`` unless the request is sent
    as ``text/plain``.

    \b
    Examples:

        xnatctl api post /data/projects --data '{"ID": "NEWPROJ"}'

        xnatctl api post /data/services/import --file payload.json

        echo '{"k":"v"}' | xnatctl api post /data/endpoint -d -

        printf 'user:pass' | xnatctl api post \\
            /xapi/xsync/credentials/check/projects/PROJ -d - -t text/plain
    """
    client = ctx.get_client()

    qs = _build_query_string(params)
    url = f"{path}?{qs}" if qs else path

    body, json_body, raw_bytes, decoded_text = _read_body(data, file_path)

    # Stdin sentinel (--file -) has no extension to detect from; treat as no file.
    detect_file = None if file_path == _STDIN_SENTINEL else file_path
    effective_type = content_type or _detect_content_type(detect_file, raw_bytes, decoded_text)
    headers: dict[str, str] | None = None

    if content_type is not None:
        if json_body is not None and body is None:
            body = decoded_text
            json_body = None
        headers = {"Content-Type": content_type}
    elif effective_type is not None and effective_type != "application/json":
        if json_body is not None and body is None:
            body = decoded_text
            json_body = None
        headers = {"Content-Type": effective_type}

    resp = client.post(
        url,
        json=json_body,
        data=body,
        headers=headers,
    )

    click.echo(f"[{resp.status_code}] POST {path}", err=True)
    try:
        result = resp.json()
        print_json(result)
    except (json_module.JSONDecodeError, UnicodeDecodeError):
        if resp.text:
            click.echo(resp.text)


_timeout_option = click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=None,
    help="Read timeout in seconds: how long to wait for XNAT's answer "
    "(default: the profile's timeout).",
)


def _may_have_run(error: Exception) -> bool:
    """False only when XNAT never got the request, or refused it before running it."""
    cause = error.last_error if isinstance(error, RetryExhaustedError) else error
    if isinstance(cause, ServerUnreachableError | RequestTimeoutError):
        return False
    # The retry policy treats 429 and 503 as refusals before the request runs.
    return not (isinstance(cause, ServerError) and cause.status_code in (429, 503))


def _send_once(
    verb: str, doing: str, path: str, send: Callable[[], httpx.Response]
) -> httpx.Response:
    """Send a request that is never repeated, and say what to check when its outcome is open.

    ``send`` must pass ``max_retries=0``. After a read timeout or a server
    error XNAT may still be running the request, so a second send could run
    it twice.
    """
    resource = path.split("?", 1)[0]
    files = _RESOURCE_FILES_RE.search(resource)
    if files:
        # A GET of the file itself would download it; list the resource's files instead.
        resource = resource[: files.end()]
    # Inside double quotes cmd.exe and PowerShell keep spaces and "&" literal.
    quoted = f'"{resource}"' if os.name == "nt" else shlex.quote(resource)
    unclear = (
        f"No further {verb} was sent after this. XNAT may still be {doing}. "
        "Check before running it again, with the same profile, for example: "
        f"xnatctl api get {quoted}"
    )
    try:
        return send()
    except (XNATConnectionError, ServerError) as e:
        if _may_have_run(e):
            e.hint = unclear
        raise
    except KeyboardInterrupt:
        print_warning(unclear)
        raise


@api.command("put")
@click.argument("path")
@click.option(
    "--params",
    multiple=True,
    help=_PARAMS_HELP,
)
@click.option(
    "--data",
    "-d",
    help=(
        "Request body (JSON string). Use '-' to read the body from stdin. "
        "Supports ${VAR} / $VAR expansion from the environment."
    ),
)
@click.option(
    "--file",
    "file_path",
    help="Read body from file. Use '-' to read from stdin.",
)
@click.option(
    "--content-type",
    "-t",
    "content_type",
    default=None,
    help=(
        "Override request Content-Type (e.g. text/plain for XNAT XSync "
        "endpoints that return 415 on application/json). Auto-detected "
        "from file extension when --file is used (.json, .txt, .xml; other "
        "extensions or non-UTF-8 content fall back to "
        "application/octet-stream)."
    ),
)
@_timeout_option
@global_options
@handle_errors
@require_auth
def api_put(
    ctx: Context,
    path: str,
    params: tuple[str, ...],
    data: str | None,
    file_path: str | None,
    content_type: str | None,
    timeout: int | None,
) -> None:
    """PUT request to any XNAT endpoint.

    The request is not repeated after a timeout or a server error: XNAT may
    still be applying it, so check before running it again.

    Binary files (DICOM, ZIP archives, vendor blobs, etc.) are supported via
    ``--file``: payloads that are not valid
    UTF-8 are sent as raw bytes without text decoding. Pass ``-d -`` or
    ``--file -`` to read the body from stdin (keeps secrets out of argv and
    shell history).

    Use ``--content-type/-t`` to send a non-JSON body.  This is required
    for XNAT XSync endpoints (e.g.
    ``/xapi/xsync/credentials/save/projects/PROJ``) which respond with
    ``415 Unsupported Media Type`` unless the request is sent as
    ``text/plain``.

    Writing a file to a resource endpoint
    (``/resources/<label>/files/<name>``) requires ``?inbody=true`` for a
    raw body; xnatctl adds it automatically when a body is supplied (a note
    is printed to stderr). Pass ``--params inbody=false`` to opt out.

    \b
    Examples:

        xnatctl api put /data/projects/MYPROJ --data '{"description": "Updated"}'

        echo '{"description": "x"}' | xnatctl api put /data/projects/MYPROJ -d -

        xnatctl api put /data/projects/PROJ/resources/BIDS/files/params.json --file params.json

        xnatctl api put /data/projects/PROJ --file project.xml

        xnatctl api put /xapi/xsync/credentials/save/projects/PROJ \\
            --file ./creds.txt -t text/plain
    """
    client = ctx.get_client()

    body, json_body, raw_bytes, decoded_text = _read_body(data, file_path)
    has_body = body is not None or json_body is not None

    params = _maybe_add_inbody(path, params, has_body=has_body)

    qs = _build_query_string(params)
    url = f"{path}?{qs}" if qs else path

    detect_file = None if file_path == _STDIN_SENTINEL else file_path
    effective_type = content_type or _detect_content_type(detect_file, raw_bytes, decoded_text)
    headers: dict[str, str] | None = None

    if content_type is not None:
        if json_body is not None and body is None:
            body = decoded_text
            json_body = None
        headers = {"Content-Type": content_type}
    elif effective_type is not None and effective_type != "application/json":
        if json_body is not None and body is None:
            body = decoded_text
            json_body = None
        headers = {"Content-Type": effective_type}

    resp = _send_once(
        "PUT",
        "applying it",
        path,
        lambda: client.put(
            url, json=json_body, data=body, headers=headers, timeout=timeout, max_retries=0
        ),
    )

    click.echo(f"[{resp.status_code}] PUT {path}", err=True)
    try:
        result = resp.json()
        print_json(result)
    except (json_module.JSONDecodeError, UnicodeDecodeError):
        if resp.text:
            click.echo(resp.text)


@api.command("delete")
@click.argument("path")
@click.option(
    "--params",
    multiple=True,
    help=_PARAMS_HELP,
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    help="Skip confirmation",
)
@_timeout_option
@global_options
@handle_errors
@require_auth
def api_delete(
    ctx: Context,
    path: str,
    params: tuple[str, ...],
    yes: bool,
    timeout: int | None,
) -> None:
    """DELETE request to any XNAT endpoint.

    The request is not repeated after a timeout or a server error: XNAT may
    still be deleting, so check before running it again.

    \b
    Examples:

        xnatctl api delete /data/projects/MYPROJ/subjects/SUB001 --yes
    """
    if not yes:
        click.confirm(f"Delete {path}?", abort=True, err=True)

    client = ctx.get_client()

    qs = _build_query_string(params)
    url = f"{path}?{qs}" if qs else path

    resp = _send_once(
        "DELETE",
        "deleting",
        path,
        lambda: client.delete(url, timeout=timeout, max_retries=0),
    )

    if resp.status_code in (200, 204):
        click.echo(f"Deleted: {path}", err=True)
    else:
        try:
            result = resp.json()
            print_json(result)
        except (json_module.JSONDecodeError, UnicodeDecodeError):
            click.echo(resp.text)
