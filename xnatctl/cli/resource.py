"""Resource commands for xnatctl."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import ParamSpec, TypeVar

import click

from xnatctl.cli.common import (
    Context,
    apply_filter,
    apply_sort_limit,
    default_project_from_context,
    global_options,
    handle_errors,
    list_options,
    require_auth,
    resolve_columns,
)
from xnatctl.core.exceptions import ClientRequestError, XNATCtlError
from xnatctl.core.output import (
    OutputFormat,
    create_progress,
    print_error,
    print_json,
    print_output,
    print_success,
)
from xnatctl.core.validation import (
    validate_project_id,
    validate_resource_label,
    validate_scan_id,
    validate_session_id,
    validate_subject_id,
)
from xnatctl.models.hierarchy import (
    ExperimentRef,
    HierarchyParentRef,
    ProjectRef,
    ResourceRef,
    ScanRef,
    SubjectRef,
)
from xnatctl.models.progress import TransferItemResult, TransferSummary, transfer_status
from xnatctl.services.admin import AdminService
from xnatctl.services.downloads import DownloadService, SelectedFile, stream_to_file
from xnatctl.services.hierarchy import HierarchyService

P = ParamSpec("P")
R = TypeVar("R")


@click.group()
def resource() -> None:
    """Manage XNAT resources."""
    pass


def _resolve_resource_parent(
    *,
    session_id: str | None,
    project_id: str | None,
    subject: str | None,
    scan: str | None,
) -> HierarchyParentRef:
    if session_id is not None:
        if subject:
            raise click.UsageError("--subject cannot be combined with a session argument")
        experiment = ExperimentRef(experiment=session_id, project_id=project_id)
        if scan:
            return ScanRef(experiment=experiment, scan_id=scan)
        return experiment
    if scan:
        raise click.UsageError("--scan requires a session argument")
    if subject:
        if not project_id:
            raise click.UsageError("--subject requires --project")
        return SubjectRef(subject=subject, project_id=project_id)
    if project_id:
        return ProjectRef(project_id=project_id)
    raise click.UsageError(
        "Provide a SESSION argument, or --project [--subject] for project/subject-scope resources"
    )


def _validate_resource_list_scope(
    ctx: click.Context,
    param: click.Parameter,
    session_id: str | None,
) -> str | None:
    del param
    project_id = ctx.params.get("project_id")
    subject = ctx.params.get("subject")
    scan = ctx.params.get("scan")
    if project_id and session_id:
        raise click.UsageError("Use either SESSION_ID or --project, not both")
    if subject and session_id:
        raise click.UsageError("--subject cannot be combined with SESSION_ID")
    if subject and not project_id:
        raise click.UsageError("--subject requires --project")
    if project_id and scan:
        raise click.UsageError("--scan can only be used with SESSION_ID")
    if not project_id and not session_id:
        raise click.UsageError("Provide SESSION_ID or --project PROJECT_ID")
    return session_id


@resource.command("list")
@click.option("--project", "-P", "project_id", help="List resources at project scope")
@click.option("--subject", "-S", help="List resources at subject scope (requires --project)")
@click.option("--scan", help="Scope to specific scan")
@click.argument("session_id", required=False, callback=_validate_resource_list_scope)
@list_options
@global_options
@handle_errors
@require_auth
def resource_list(
    ctx: Context,
    session_id: str | None,
    project_id: str | None,
    subject: str | None,
    scan: str | None,
    filter_expr: str | None,
    limit: int | None,
    sort_by: str | None,
    columns: str | None,
) -> None:
    """List resources at project, subject, session, or scan level.

    \b
    Example:
        xnatctl resource list --project MYPROJ
        xnatctl resource list --project MYPROJ --subject SUB01
        xnatctl resource list XNAT_E00001
        xnatctl resource list XNAT_E00001 --scan 1
        xnatctl resource list XNAT_E00001 --filter 'format:DICOM' --limit 5
    """
    from xnatctl.services.resources import ResourceService

    client = ctx.get_client()

    if project_id:
        project_id = validate_project_id(project_id)
    if subject:
        subject = validate_subject_id(subject)
    if session_id is not None:
        session_id = validate_session_id(session_id)
    if scan:
        scan = validate_scan_id(scan)

    resource_parent = _resolve_resource_parent(
        session_id=session_id, project_id=project_id, subject=subject, scan=scan
    )

    results = ResourceService(client).list_rows(resource_parent)

    resources = []
    for r in results:
        resources.append(
            {
                "label": r.get("label", ""),
                "format": r.get("format", ""),
                "file_count": r.get("file_count", ""),
                "file_size": r.get("file_size", ""),
                "content": r.get("content", ""),
            }
        )

    resources = apply_filter(resources, filter_expr)
    resources = apply_sort_limit(resources, sort_by, limit)

    default_columns = ["label", "format", "file_count", "file_size", "content"]
    print_output(
        resources,
        format=ctx.output_format,
        columns=resolve_columns(default_columns, columns),
        column_labels={
            "label": "Label",
            "format": "Format",
            "file_count": "Files",
            "file_size": "Size",
            "content": "Content",
        },
        quiet=ctx.quiet,
        id_field="label",
    )


@resource.command("show")
@click.argument("session_id")
@click.argument("resource_label")
@click.option("--scan", help="Scope to specific scan")
@global_options
@handle_errors
@require_auth
def resource_show(ctx: Context, session_id: str, resource_label: str, scan: str | None) -> None:
    """Show resource details and files.

    \b
    Example:
        xnatctl resource show XNAT_E00001 DICOM
        xnatctl resource show XNAT_E00001 DICOM --scan 1
    """
    from xnatctl.services.resources import ResourceService

    session_id = validate_session_id(session_id)
    resource_label = validate_resource_label(resource_label)
    service = ResourceService(ctx.get_client())
    experiment_ref = ExperimentRef(experiment=session_id)

    resource_parent: HierarchyParentRef
    if scan:
        scan = validate_scan_id(scan)
        resource_parent = ScanRef(experiment=experiment_ref, scan_id=scan)
    else:
        resource_parent = experiment_ref

    # Get resource info from the collection endpoint. The direct
    # /resources/{label} endpoint often returns XML catalogs instead of JSON.
    results = service.list_rows(resource_parent)
    resource_data = next((row for row in results if row.get("label") == resource_label), None)

    if resource_data is None:
        print_error(f"Resource not found: {resource_label}")
        raise SystemExit(1)

    try:
        files = service.list_file_rows(resource_parent, resource_label)
    except (XNATCtlError, ValueError) as exc:
        click.echo(f"Warning: could not list files: {exc}", err=True)
        files = []

    output = {
        "label": resource_data.get("label", resource_label),
        "format": resource_data.get("format", ""),
        "content": resource_data.get("content", ""),
        "file_count": resource_data.get("file_count", len(files)),
        "file_size": resource_data.get("file_size", ""),
        "files": [f.get("Name", "") for f in files[:20]],
    }

    if len(files) > 20:
        output["files_truncated"] = True
        output["total_files"] = len(files)

    print_output(
        output,
        format=ctx.output_format,
        quiet=ctx.quiet,
        id_field="label",
    )


@resource.command("upload")
@click.option(
    "--project",
    "-P",
    "project_id",
    help=(
        "Project ID: project-scope target when no session is given, or "
        "label-based session resolution (defaults to profile default_project) "
        "when a session is given"
    ),
)
@click.option("--subject", "-S", help="Upload to a subject-scope resource (requires --project)")
@click.argument("session_id", required=False)
@click.argument("resource_label", required=False)
@click.argument("path", required=False, type=click.Path(exists=True))
@click.option("--scan", help="Upload to scan resource (requires a session)")
@click.option("--content", help="Content type/description")
@click.option("--format", "file_format", help="File format (e.g., DICOM, NIFTI)")
@global_options
@handle_errors
@require_auth
def resource_upload(
    ctx: Context,
    project_id: str | None,
    subject: str | None,
    session_id: str | None,
    resource_label: str | None,
    path: str | None,
    scan: str | None,
    content: str | None,
    file_format: str | None,
) -> None:
    """Upload file or directory to a resource at any hierarchy level.

    NOTE: This command PUTs files directly to the resource catalog and BYPASSES
    XNAT project-level DICOM anonymization scripts and pipelines. Use
    ``xnatctl session upload`` or ``xnatctl session upload-exam`` when
    anonymization is required.

    Directories are zipped and extracted server-side.

    \b
    Example:
        xnatctl resource upload XNAT_E00001 BIDS ./bids_data
        xnatctl resource upload XNAT_E00001 NIFTI ./file.nii.gz
        xnatctl resource upload XNAT_E00001 DICOM ./dicoms --scan 1
        xnatctl resource upload --project CLM01_UCA_4 SESSION_LABEL DICOM ./file.dcm --scan 1
        xnatctl resource upload -P MYPROJ TEMPLATEFLOW ./tpl_data
        xnatctl resource upload -P MYPROJ -S SUB01 QC ./qc.json
    """
    from xnatctl.services.resources import ResourceService

    if path is None:
        path = resource_label
        resource_label = session_id
        session_id = None
    if resource_label is None or path is None:
        raise click.UsageError("Provide RESOURCE_LABEL and PATH (with a session or --project).")

    if project_id:
        project_id = validate_project_id(project_id)
    if subject:
        subject = validate_subject_id(subject)
    if session_id is not None:
        session_id = validate_session_id(session_id)
        project_id = project_id or default_project_from_context(ctx)
    if scan:
        scan = validate_scan_id(scan)
    resource_label = validate_resource_label(resource_label)
    input_path = Path(path)
    client = ctx.get_client()
    service = ResourceService(client)

    parent = _resolve_resource_parent(
        session_id=session_id, project_id=project_id, subject=subject, scan=scan
    )

    upload_start = time.time()
    is_directory = input_path.is_dir()
    files_field = None if is_directory else 1
    bytes_field = None if is_directory else input_path.stat().st_size

    try:
        service.create(
            resource_label=resource_label,
            parent=parent,
            format=file_format,
            content=content,
        )
    except ClientRequestError as exc:
        if exc.status_code != 409:
            raise

    try:
        with create_progress() as progress:
            if is_directory:
                task = progress.add_task("Creating archive...", total=None)
                progress.update(task, description="Uploading...")
                service.upload_directory(
                    resource_label=resource_label,
                    directory_path=input_path,
                    parent=parent,
                    overwrite=False,
                )
                progress.update(task, description="Done")
            else:
                task = progress.add_task(f"Uploading {input_path.name}...", total=100)
                service.upload_file(
                    resource_label=resource_label,
                    file_path=input_path,
                    parent=parent,
                    extract=False,
                    overwrite=False,
                )
                progress.update(task, completed=100)
    except Exception as exc:
        if ctx.output_format == OutputFormat.JSON:
            TransferSummary(
                operation="upload",
                session_id=session_id,
                project=project_id,
                source=str(input_path),
                files=None,
                bytes=None,
                duration_seconds=round(time.time() - upload_start, 3),
                status="failed",
                items=[TransferItemResult(id=resource_label, status="failed", error=str(exc))],
            ).emit()
        raise click.ClickException(f"Upload failed: {exc}") from exc

    if ctx.output_format == OutputFormat.JSON:
        TransferSummary(
            operation="upload",
            session_id=session_id,
            project=project_id,
            source=str(input_path),
            files=files_field,
            bytes=bytes_field,
            duration_seconds=round(time.time() - upload_start, 3),
            status="success",
            items=[TransferItemResult(id=resource_label, status="success")],
        ).emit()
    else:
        print_success(f"Uploaded to {resource_label}")


@resource.command("refresh")
@click.argument("uri")
@click.option(
    "--options",
    multiple=True,
    type=click.Choice(["checksum", "delete", "append", "populateStats"]),
    help="Refresh options (can repeat).",
)
@global_options
@handle_errors
@require_auth
def resource_refresh(ctx: Context, uri: str, options: tuple[str, ...]) -> None:
    """Refresh a single XNAT resource catalog by archive URI.

    \b
    Example:
        xnatctl resource refresh \\
          /archive/projects/MYPROJ/subjects/SUBJ/experiments/EXP/scans/1/resources/DICOM \\
          --options append --options populateStats
    """
    options_str = ",".join(options) if options else None
    resp = AdminService(ctx.get_client()).refresh_catalog(uri, options_str)
    if resp.status_code != 200:
        raise click.ClickException(f"Refresh failed [{resp.status_code}]: {resp.text}")
    payload = {"resource": uri, "options": list(options), "status": "ok"}
    print_output(
        payload,
        format=ctx.output_format,
        quiet=ctx.quiet,
        id_field="resource",
    )


def _reject_empty_output_file(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Refuse ``--output-file ""`` while parsing, before any login.

    Only the empty string: a name made of spaces is a valid POSIX filename.
    """
    del ctx, param
    if value == "":
        raise click.BadParameter("cannot be empty")
    return value


def _reject_empty_globs(
    ctx: click.Context, param: click.Parameter, values: tuple[str, ...]
) -> tuple[str, ...]:
    del ctx, param
    if "" in values:
        raise click.BadParameter("cannot be empty")
    return values


def _compile_greps(
    ctx: click.Context, param: click.Parameter, values: tuple[str, ...]
) -> tuple[re.Pattern[str], ...]:
    del ctx, param
    compiled = []
    for value in values:
        if value == "":
            raise click.BadParameter("cannot be empty")
        try:
            compiled.append(re.compile(value))
        except re.error as e:
            raise click.BadParameter(f"Invalid regex {value!r}: {e}") from e
    return tuple(compiled)


def _check_download_mode(f: Callable[P, R]) -> Callable[P, R]:
    """Check the whole-ZIP and selected-files options agree, before any login.

    ``--output-file`` is required only without ``--include``/``--grep``, which
    Click cannot express, so the check runs here, outside ``require_auth``:
    a command that cannot run still fails with a usage error and no login.
    """

    @wraps(f)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        selecting = bool(kwargs.get("includes") or kwargs.get("greps"))
        if selecting and kwargs.get("out") is not None:
            raise click.UsageError(
                "--output-file downloads the whole resource as one ZIP; "
                "with --include/--grep, name a directory with --out"
            )
        if not selecting:
            if kwargs.get("out_dir") is not None or kwargs.get("dry_run"):
                raise click.UsageError("--out and --dry-run need --include or --grep")
            if kwargs.get("out") is None:
                raise click.UsageError(
                    "Missing option '--output-file' / '-f' (or select files with --include/--grep)."
                )
        return f(*args, **kwargs)

    return wrapper


@resource.command("download")
@click.option("--project", "-P", "project_id", help="Download a project-scope resource")
@click.option("--subject", "-S", help="Download a subject-scope resource (requires --project)")
@click.argument("session_id", required=False)
@click.argument("resource_label", required=False)
@click.option(
    "--output-file",
    "-f",
    "out",
    type=click.Path(),
    default=None,
    callback=_reject_empty_output_file,
    help="Output ZIP path for the whole resource (required without --include/--grep)",
)
@click.option(
    "--include",
    "includes",
    multiple=True,
    metavar="GLOB",
    callback=_reject_empty_globs,
    help=(
        "Download only files whose whole path in the resource, or whole file name, "
        "matches this glob (repeatable). '*' also matches '/' and dotfiles; "
        "'anat/*' matches only a top-level anat/, '*/anat/*' one at any depth"
    ),
)
@click.option(
    "--grep",
    "greps",
    multiple=True,
    metavar="REGEX",
    callback=_compile_greps,
    help="Download only files whose path in the resource matches this regex (repeatable)",
)
@click.option(
    "--out",
    "out_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Output directory for --include/--grep (default: current directory)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="With --include/--grep, list the matching files and their sizes without downloading",
)
@click.option("--scan", help="Download from scan resource (requires a session)")
@global_options
@handle_errors
@_check_download_mode
@require_auth
def resource_download(
    ctx: Context,
    project_id: str | None,
    subject: str | None,
    session_id: str | None,
    resource_label: str | None,
    out: str | None,
    includes: tuple[str, ...],
    greps: tuple[re.Pattern[str], ...],
    out_dir: str | None,
    dry_run: bool,
    scan: str | None,
) -> None:
    """Download a resource as ZIP, or selected files from it, at any hierarchy level.

    Without --include/--grep the whole resource is written as one ZIP to
    --output-file. With them, only the matching files are downloaded, each
    under its path in the resource below --out, so a BIDS layout is kept.
    A file is checked against the server's MD5 when the listing has one; a
    file that differs is kept and reported as failed. A file whose path
    cannot be written safely below --out is refused, and --dry-run shows it.

    \b
    Example:
        xnatctl resource download XNAT_E00001 BIDS --output-file ./bids.zip
        xnatctl resource download XNAT_E00001 DICOM -f ./dicom.zip --scan 1
        xnatctl resource download -P MYPROJ TEMPLATEFLOW -f ./tf.zip
        xnatctl resource download -P MYPROJ -S SUB01 QC -f ./qc.zip
        xnatctl resource download XNAT_E00001 BIDS --include '*neuromel*' --out ./bids
        xnatctl resource download XNAT_E00001 BIDS --include '*_T1w.nii.gz' \\
            --include '*_T1w.json' --out ./bids
        xnatctl resource download XNAT_E00001 BIDS --grep 'neuromel|T1w' --dry-run
    """
    if resource_label is None:
        session_id, resource_label = None, session_id
    if resource_label is None:
        raise click.UsageError("Missing RESOURCE_LABEL.")

    if project_id:
        project_id = validate_project_id(project_id)
    if subject:
        subject = validate_subject_id(subject)
    if session_id is not None:
        session_id = validate_session_id(session_id)
    if scan:
        scan = validate_scan_id(scan)
    resource_label = validate_resource_label(resource_label)

    parent = _resolve_resource_parent(
        session_id=session_id, project_id=project_id, subject=subject, scan=scan
    )
    ref = ResourceRef(parent=parent, resource_label=resource_label)

    if out is None:
        _download_selected_files(
            ctx,
            ref=ref,
            includes=includes,
            greps=greps,
            out_dir=Path(out_dir if out_dir is not None else "."),
            dry_run=dry_run,
            session_id=session_id,
            project_id=project_id,
        )
        return

    out_path = Path(out)
    client = ctx.get_client()
    url = HierarchyService.build_resource_path(ref, "files")

    out_path.parent.mkdir(parents=True, exist_ok=True)

    download_start = time.time()
    try:
        with create_progress() as progress:
            task = progress.add_task(f"Downloading {resource_label}...", total=100)

            def on_progress(written: int, total: int | None) -> None:
                if total:
                    progress.update(task, completed=int(written / total * 100))

            streamed = stream_to_file(
                client, url, out_path, params={"format": "zip"}, progress_cb=on_progress
            )

            progress.update(task, completed=100)
    except Exception as exc:
        if ctx.output_format == OutputFormat.JSON:
            TransferSummary(
                operation="download",
                session_id=session_id,
                project=project_id,
                output_dir=str(out_path),
                files=None,
                bytes=None,
                duration_seconds=round(time.time() - download_start, 3),
                status="failed",
                items=[TransferItemResult(id=resource_label, status="failed", error=str(exc))],
            ).emit()
        raise

    if ctx.output_format == OutputFormat.JSON:
        TransferSummary(
            operation="download",
            session_id=session_id,
            project=project_id,
            output_dir=str(out_path),
            files=1,
            bytes=streamed.bytes_written,
            duration_seconds=round(time.time() - download_start, 3),
            status="success",
            items=[TransferItemResult(id=resource_label, status="success")],
        ).emit()
    else:
        print_success(f"Downloaded to {out_path}")


def _download_selected_files(
    ctx: Context,
    *,
    ref: ResourceRef,
    includes: tuple[str, ...],
    greps: tuple[re.Pattern[str], ...],
    out_dir: Path,
    dry_run: bool,
    session_id: str | None,
    project_id: str | None,
) -> None:
    service = DownloadService(ctx.get_client())
    start = time.time()
    json_summary = ctx.output_format == OutputFormat.JSON and not dry_run

    def emit_summary(items: list[TransferItemResult], *, files: int, byte_count: int) -> None:
        failed = sum(1 for item in items if item.status == "failed")
        TransferSummary(
            operation="download",
            session_id=session_id,
            project=project_id,
            output_dir=str(out_dir),
            files=files,
            bytes=byte_count,
            duration_seconds=round(time.time() - start, 3),
            status=transfer_status(succeeded=files, failed=failed),
            items=items,
        ).emit()

    def emit_failed(error: str) -> None:
        emit_summary(
            [TransferItemResult(id=ref.resource_label, status="failed", error=error)],
            files=0,
            byte_count=0,
        )

    try:
        files = service.find_resource_files(ref, globs=includes, patterns=greps, output_dir=out_dir)
    except Exception as exc:
        if json_summary:
            emit_failed(str(exc))
        raise

    if not files:
        filters = [
            *(f"--include {g!r}" for g in includes),
            *(f"--grep {p.pattern!r}" for p in greps),
        ]
        message = f"No file in resource {ref.resource_label} matches {' or '.join(filters)}"
        if json_summary:
            emit_failed(message)
        print_error(message)
        raise SystemExit(1)

    if dry_run:
        _print_selected_files_plan(
            ctx,
            ref=ref,
            files=files,
            out_dir=out_dir,
            session_id=session_id,
            project_id=project_id,
        )
        return

    with create_progress() as progress:
        task = progress.add_task(f"Downloading {ref.resource_label}...", total=len(files))
        outcome = service.download_resource_files(
            ref, files, out_dir, on_file_done=lambda _result: progress.advance(task)
        )

    results = outcome.results
    succeeded = sum(1 for r in results if r.error is None)
    if json_summary:
        emit_summary(
            [
                TransferItemResult(
                    id=r.path, status="failed" if r.error else "success", error=r.error
                )
                for r in results
            ],
            files=succeeded,
            # Only the files counted in ``files``: one kept after an MD5
            # difference is written but failed, so it is in neither.
            byte_count=sum(r.bytes_written or 0 for r in results if r.error is None),
        )

    failed = [r for r in results if r.error is not None and not r.not_attempted]
    if failed:
        print_error(f"Failed to download {len(failed)} of {_files(len(results))}:")
        for r in failed:
            click.echo(f"  - {_shown(r.path)}: {_shown(r.error or '')}", err=True)
    if outcome.stopped_by is not None:
        not_attempted = sum(1 for r in results if r.not_attempted)
        click.echo(
            f"Stopped after {len(results) - not_attempted} of {_files(len(results))}; "
            f"{not_attempted} not attempted.",
            err=True,
        )
        raise outcome.stopped_by
    if failed:
        raise SystemExit(1)

    if not json_summary:
        print_success(f"Downloaded {_files(succeeded)} to {out_dir}")


def _print_selected_files_plan(
    ctx: Context,
    *,
    ref: ResourceRef,
    files: list[SelectedFile],
    out_dir: Path,
    session_id: str | None,
    project_id: str | None,
) -> None:
    rows = [{"path": f.path, "size": f.size, "error": f.error} for f in files]
    refused = sum(1 for f in files if f.error is not None)
    if ctx.output_format == OutputFormat.JSON:
        print_json(
            {
                "operation": "download",
                "dry_run": True,
                "session_id": session_id,
                "project": project_id,
                "resource": ref.resource_label,
                "output_dir": str(out_dir),
                "files": rows,
            }
        )
    elif ctx.quiet:
        # Quiet output feeds scripts: only the paths a real run would fetch.
        print_output([row for row in rows if row["error"] is None], quiet=True, id_field="path")
    else:
        print_output(
            [
                {"path": _shown(f.path), "size": f.size, "error": f.error and _shown(f.error)}
                for f in files
            ],
            format=ctx.output_format,
            columns=["path", "size", "error"] if refused else ["path", "size"],
            column_labels={"path": "Path", "size": "Bytes", "error": "Refused"},
        )
    total_mb = sum(f.size or 0 for f in files if f.error is None) / (1024 * 1024)
    click.echo(
        f"[DRY-RUN] Would download {_files(len(files) - refused)} ({total_mb:.1f} MB) to {out_dir}",
        err=True,
    )
    if refused:
        click.echo(f"{refused} of {_files(len(files))} would be refused.", err=True)
        raise SystemExit(1)


def _files(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def _shown(text: str) -> str:
    """*text* as it is safe to echo: Python-escaped if any character is unprintable.

    A server's file path can carry a newline or a terminal escape sequence;
    echoed raw, it would break a one-line-per-file list or drive the terminal.
    """
    return text if text.isprintable() else repr(text)
