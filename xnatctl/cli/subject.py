"""Subject commands for xnatctl."""

from __future__ import annotations

import json
import logging

import click

from xnatctl.cli.common import (
    Context,
    apply_filter,
    apply_sort_limit,
    batch_option,
    confirm_destructive,
    default_project_from_context,
    global_options,
    handle_errors,
    list_options,
    require_auth,
    require_project_from_context,
    resolve_columns,
)
from xnatctl.core.exceptions import (
    ConfigurationError,
    ResourceNotFoundError,
    XNATCtlError,
)
from xnatctl.core.logging import FILE_ONLY_ATTR
from xnatctl.core.output import print_error, print_output, print_success
from xnatctl.core.validation import (
    validate_project_id,
    validate_regex_pattern,
    validate_subject_id,
)
from xnatctl.models.hierarchy import SubjectRef
from xnatctl.services.experiment_history import UnconfirmedChangeError
from xnatctl.services.hierarchy import HierarchyService
from xnatctl.services.subjects import (
    RenameRule,
    SubjectRenameRun,
    SubjectService,
    plan_pattern_renames,
)

logger = logging.getLogger(__name__)


def _targets_field(expr: str | None, field: str) -> bool:
    if not expr:
        return False
    return expr.split(":", 1)[0].strip() == field


def _projects_in_patterns_file(path: str) -> set[str]:
    with open(path) as f:
        data = json.load(f)

    patterns = data.get("patterns")
    if not isinstance(patterns, list):
        return set()

    projects: set[str] = set()
    for raw in patterns:
        if not isinstance(raw, dict):
            continue
        proj = raw.get("project")
        if isinstance(proj, str):
            proj = proj.strip()
            if proj:
                projects.add(proj)

    return projects


def _load_patterns_file(*, path: str, project: str) -> list[RenameRule]:
    with open(path) as f:
        data = json.load(f)

    patterns = data.get("patterns")
    if not isinstance(patterns, list):
        raise ValueError("patterns file must contain a top-level 'patterns' list")

    compiled: list[RenameRule] = []
    for raw in patterns:
        if not isinstance(raw, dict):
            continue
        rule_project = str(raw.get("project", ""))
        match = str(raw.get("match", ""))
        to = str(raw.get("to", ""))
        if not rule_project or not match or not to or rule_project != project:
            continue
        compiled.append((validate_regex_pattern(match), to, raw.get("description")))

    if not compiled:
        raise ValueError(f"no patterns found for project '{project}'")

    return compiled


def _rename_project(ctx: Context, project: str | None, patterns_file: str | None) -> str:
    if not project:
        project = default_project_from_context(ctx)
        if not project and patterns_file:
            try:
                projects = _projects_in_patterns_file(patterns_file)
            except (OSError, json.JSONDecodeError) as e:
                raise click.ClickException(f"Failed to read patterns file: {e}") from e

            if len(projects) == 1:
                project = next(iter(projects))
            elif len(projects) > 1:
                profile_name = ctx.profile_name or (
                    ctx.config.default_profile if ctx.config else "default"
                )
                raise click.ClickException(
                    "Project required. Pass --project/-P or set default_project in profile "
                    f"'{profile_name}'. Patterns file contains multiple projects: {', '.join(sorted(projects))}"
                )
        project = require_project_from_context(ctx, project)

    return validate_project_id(require_project_from_context(ctx, project))


def _apply(
    run: SubjectRenameRun, label: str, target: object, description: str | None, quiet: bool
) -> None:
    outcome = run.apply(label, target)
    if quiet or outcome.action not in ("renamed", "merged"):
        return
    if run.dry_run:
        if description:
            click.echo(f"  Rule: {description}")
    elif outcome.action == "merged":
        desc = f" ({description})" if description else ""
        click.echo(f"  Merged {label} -> {target} ({outcome.experiments_moved} experiments){desc}")
    elif description:
        click.echo(f"  Renamed {label} -> {target} ({description})")


def _rename_by_patterns_file(run: SubjectRenameRun, patterns_file: str, quiet: bool) -> None:
    try:
        rules = _load_patterns_file(path=patterns_file, project=run.project)
    except (OSError, json.JSONDecodeError, ValueError, ConfigurationError) as e:
        print_error(f"Failed to load patterns file: {e}")
        raise SystemExit(1) from e

    for label, target, description in plan_pattern_renames(run.subject_labels, rules, run.project):
        _apply(run, label, target, description, quiet)


def _rename_by_mapping(run: SubjectRenameRun, mapping: str, quiet: bool) -> None:
    with open(mapping) as f:
        rename_map = json.load(f)

    for old_label, new_label in rename_map.items():
        _apply(run, old_label, new_label, None, quiet)


def _rename_by_pattern(run: SubjectRenameRun, pattern: str, to_template: str, quiet: bool) -> None:
    regex = validate_regex_pattern(pattern)
    for label, target, _ in plan_pattern_renames(
        run.subject_labels, [(regex, to_template, None)], run.project
    ):
        _apply(run, label, target, None, quiet)


def _print_rename_report(run: SubjectRenameRun) -> None:
    prefix = "[DRY-RUN] " if run.dry_run else ""

    if run.renamed:
        click.echo(f"\n{prefix}Renamed ({len(run.renamed)}):")
        for old, new in run.renamed.items():
            click.echo(f"  {old} -> {new}")

    if run.merged:
        click.echo(f"\n{prefix}Merged ({len(run.merged)}):")
        for old, new in run.merged.items():
            click.echo(f"  {old} -> {new}")

    if run.skipped:
        click.echo(f"\nSkipped ({len(run.skipped)}):")
        for label, reason in run.skipped:
            click.echo(f"  {label}: {reason}")

    _print_failed(run)

    if run.stopped is not None:
        label, reason = run.stopped
        click.echo(f"\nStopped at {label}, so no later subject was changed: {reason}", err=True)
        return

    if not run.dry_run and not run.failed:
        print_success(
            f"Renamed: {len(run.renamed)}, Merged: {len(run.merged)}, Skipped: {len(run.skipped)}"
        )


def _print_failed(run: SubjectRenameRun) -> None:
    if run.failed:
        click.echo(f"\nFailed ({len(run.failed)}):", err=True)
        for label, reason in run.failed:
            click.echo(f"  {label}: {reason}", err=True)


@click.group()
def subject() -> None:
    """Manage XNAT subjects."""
    pass


@subject.command("list")
@click.option("--project", "-P", help="Project ID (defaults to profile default_project)")
@list_options
@global_options
@handle_errors
@require_auth
def subject_list(
    ctx: Context,
    project: str | None,
    filter_expr: str | None,
    limit: int | None,
    sort_by: str | None,
    columns: str | None,
) -> None:
    """List subjects in a project.

    \b
    The "sessions" column (a per-subject session count) is only computed
    for 50 or fewer subjects, to bound the extra per-subject API calls it
    costs. A --filter on id/label always narrows the working set BEFORE
    that cap is checked -- even when --sort-by targets "sessions" -- so a
    narrow --filter still gets session counts on a large project. When the
    cap is exceeded and neither --filter nor --sort-by needs "sessions",
    the column is dropped (not left blank) and a note goes to stderr;
    --filter/--sort-by ON "sessions" itself has nothing to narrow the
    project by first, so those raise an error instead if the count is still
    too big after any other filtering.

    \b
    Example:
        xnatctl subject list --project MYPROJ
        xnatctl subject list -P MYPROJ -q  # IDs only
        xnatctl subject list -P MYPROJ --filter 'label:SUB*' --sort-by label --limit 10
    """
    project = validate_project_id(require_project_from_context(ctx, project))
    service = SubjectService(ctx.get_client())

    results = service.list_rows(project, columns="ID,label,src")

    subjects = [{"id": r.get("ID", ""), "label": r.get("label", "")} for r in results]

    filter_targets_sessions = _targets_field(filter_expr, "sessions")
    sort_targets_sessions = _targets_field(sort_by, "sessions")
    needs_sessions_for_controls = filter_targets_sessions or sort_targets_sessions
    if not filter_targets_sessions:
        subjects = apply_filter(subjects, filter_expr)

    enriched = False
    if ctx.quiet:
        if needs_sessions_for_controls:
            raise click.UsageError(
                "--filter/--sort-by 'sessions' is not available with --quiet -- "
                "the sessions column is never computed in quiet mode."
            )
    elif len(subjects) <= 50:
        for subj in subjects:
            try:
                subj["sessions"] = len(service.experiment_rows(project, subj["id"]))
            except Exception:
                logger.exception(
                    "Counting sessions of subject %s failed",
                    subj.get("id"),
                    extra={FILE_ONLY_ATTR: True},
                )
                subj["sessions"] = "?"
        enriched = True
    elif needs_sessions_for_controls:
        raise click.UsageError(
            f"--filter/--sort-by 'sessions' needs the project's subject count to be "
            f"50 or fewer after any other filtering (currently {len(subjects)}). "
            "Narrow further with --filter on id/label, or use 'subject show' per-subject."
        )
    else:
        click.echo(
            f"session counts omitted: project has {len(subjects)} subjects "
            "(> 50); narrow with --filter to see them",
            err=True,
        )

    if filter_targets_sessions:
        subjects = apply_filter(subjects, filter_expr)
    subjects = apply_sort_limit(subjects, sort_by, limit)

    if ctx.quiet:
        default_columns = ["id", "label"]
    else:
        default_columns = ["id", "label", "sessions"] if enriched else ["id", "label"]
    print_output(
        subjects,
        format=ctx.output_format,
        columns=resolve_columns(default_columns, columns),
        column_labels={"id": "ID", "label": "Label", "sessions": "Sessions"},
        quiet=ctx.quiet,
        id_field="label",
    )


@subject.command("show")
@click.argument("subject_id")
@click.option("--project", "-P", help="Project ID (defaults to profile default_project)")
@global_options
@handle_errors
@require_auth
def subject_show(ctx: Context, subject_id: str, project: str | None) -> None:
    """Show subject details.

    \b
    Example:
        xnatctl subject show SUB001 --project MYPROJ
    """
    project = validate_project_id(require_project_from_context(ctx, project))
    subject_id = validate_subject_id(subject_id)
    client = ctx.get_client()
    hierarchy = HierarchyService(client)
    service = SubjectService(client)

    try:
        resolved = hierarchy.resolve_subject(SubjectRef(subject=subject_id, project_id=project))
    except ResourceNotFoundError:
        print_error(f"Subject not found: {subject_id}")
        raise SystemExit(1) from None

    try:
        sessions = service.experiment_rows(project, resolved.subject_id)
        session_labels = [s.get("label", s.get("ID", "")) for s in sessions]
    except (XNATCtlError, ValueError) as exc:
        click.echo(f"Warning: could not list sessions: {exc}", err=True)
        session_labels = []

    # Projects this subject is shared into, beyond its primary one --
    # GET /data/subjects/{id}/projects returns every assigned project
    # (primary included), so the primary is filtered back out here.
    try:
        share_rows = service.list_shares(resolved.subject_id)
        shared_projects = [
            (
                f"{r.get('ID', '')} (as {r.get('label')})"
                if r.get("label") != resolved.subject_label
                else str(r.get("ID", ""))
            )
            for r in share_rows
            if r.get("ID") != (resolved.project_id or project)
        ]
    except (XNATCtlError, ValueError) as exc:
        click.echo(f"Warning: could not list shared projects: {exc}", err=True)
        shared_projects = []

    output = {
        "id": resolved.subject_id,
        "label": resolved.subject_label or subject_id,
        "project": resolved.project_id or project,
        "session_count": len(session_labels),
        "sessions": session_labels[:10],
        "shared_projects": shared_projects,
    }

    if len(session_labels) > 10:
        output["sessions_truncated"] = True

    print_output(
        output,
        format=ctx.output_format,
        quiet=ctx.quiet,
        id_field="label",
    )


@subject.command("delete")
@click.argument("subject_id", required=False)
@click.option("--project", "-P", help="Project ID (defaults to profile default_project)")
@batch_option
@confirm_destructive("Delete this subject and all its sessions?")
@global_options
@handle_errors
@require_auth
def subject_delete(
    ctx: Context,
    subject_id: str | None,
    project: str | None,
    batch_ids: list[str] | None,
    dry_run: bool,
) -> None:
    """Delete one or more subjects.

    \b
    Example:
        xnatctl subject delete SUB001 --project MYPROJ
        xnatctl subject delete SUB001 -P MYPROJ --dry-run
        xnatctl subject list -P MYPROJ -q | xnatctl subject delete -P MYPROJ --batch - --yes
    """
    if subject_id and batch_ids is not None:
        raise click.UsageError("provide SUBJECT_ID or --batch, not both")
    ids = batch_ids if batch_ids is not None else ([subject_id] if subject_id else None)
    if not ids:
        raise click.UsageError("provide SUBJECT_ID or --batch")

    project = validate_project_id(require_project_from_context(ctx, project))
    validated_ids = [validate_subject_id(raw_id) for raw_id in ids]
    service = SubjectService(ctx.get_client())

    isolate_failures = len(validated_ids) > 1
    failed: list[tuple[str, str]] = []
    for sid in validated_ids:
        if dry_run:
            click.echo(f"Would delete subject: {sid} from project: {project}", err=True)
            continue

        try:
            resp = service.delete_raw(project, sid)
        except Exception as e:
            if not isolate_failures:
                raise
            failed.append((sid, str(e)))
            continue

        if resp.status_code in (200, 204):
            print_success(f"Deleted subject: {sid}")
        else:
            failed.append((sid, resp.text))

    if failed:
        noun = "subject" if len(failed) == 1 else "subjects"
        print_error(f"Failed to delete {len(failed)} {noun}:")
        for sid, error in failed:
            click.echo(f"  - {sid}: {error}", err=True)
        raise SystemExit(1)


@subject.command("rename")
@click.option("--project", "-P", help="Project ID (defaults to profile default_project)")
@click.option(
    "--patterns-file",
    type=click.Path(exists=True),
    help="JSON file with per-project rename patterns (first match wins)",
)
@click.option(
    "--mapping", type=click.Path(exists=True), help="JSON file with old->new label mapping"
)
@click.option("--pattern", help="Regex pattern with capture groups")
@click.option("--to", "to_template", help="Template for new label (use {1}, {2} for groups)")
@click.option("--dry-run", is_flag=True, help="Preview changes without applying")
@global_options
@handle_errors
@require_auth
def subject_rename(
    ctx: Context,
    project: str | None,
    patterns_file: str | None,
    mapping: str | None,
    pattern: str | None,
    to_template: str | None,
    dry_run: bool,
) -> None:
    """Rename subjects using mapping file or pattern.

    Supports merging when target subject already exists.

    \b
    Examples:
        # Using mapping file
        xnatctl subject rename -P MYPROJ --mapping renames.json

        # Using pattern (merges SUB001_visit1, SUB001_visit2 into SUB001)
        xnatctl subject rename -P MYPROJ --pattern "^(\\w+)_visit\\d+$" --to "{1}"

        # Using a patterns file (rules are filtered by -P project)
        xnatctl subject rename -P MYPROJ --patterns-file patterns.json --dry-run
    """
    project = _rename_project(ctx, project, patterns_file)
    subject_svc = SubjectService(ctx.get_client())

    if patterns_file:
        if mapping or pattern or to_template:
            print_error("Use only one of: --patterns-file, --mapping, or --pattern/--to")
            raise SystemExit(1)
    elif not mapping and not (pattern and to_template):
        print_error("Must provide --patterns-file, --mapping file, or --pattern with --to template")
        raise SystemExit(1)

    run = subject_svc.rename_run(project, dry_run=dry_run)

    try:
        if patterns_file:
            _rename_by_patterns_file(run, patterns_file, ctx.quiet)
        elif mapping:
            _rename_by_mapping(run, mapping, ctx.quiet)
        elif pattern and to_template:
            _rename_by_pattern(run, pattern, to_template, ctx.quiet)
    except UnconfirmedChangeError:
        pass
    except Exception:
        # The error ends the command; the merges that failed before it
        # would otherwise go unreported.
        _print_failed(run)
        raise

    _print_rename_report(run)
    if run.stopped is not None or run.failed:
        raise SystemExit(1)
