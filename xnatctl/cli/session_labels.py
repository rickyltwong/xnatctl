"""``session normalize-labels`` -- standardize experiment labels for a project.

Split out from ``session.py`` like ``session_query.py`` and
``session_upload.py``; ``xnatctl/cli/main.py`` registers it on the
``session`` group.
"""

from __future__ import annotations

import click

from xnatctl.cli.common import (
    Context,
    confirm_destructive,
    global_options,
    handle_errors,
    require_auth,
    require_project_from_context,
)
from xnatctl.core.output import print_success
from xnatctl.core.validation import validate_project_id
from xnatctl.services.session_labels import SessionLabelService


@click.command("normalize-labels")
@click.option("--project", "-P", help="Project ID (defaults to profile default_project)")
@click.option(
    "--subject-pattern",
    help="Only normalize experiments whose subject label matches this regex",
)
@confirm_destructive("Rename experiment labels to the standardized convention?")
@global_options
@handle_errors
@require_auth
def session_normalize_labels(
    ctx: Context, project: str | None, subject_pattern: str | None, dry_run: bool
) -> None:
    """Normalize experiment labels to {SUBJECT}_{VISIT:02d}_SE{SESSION:02d}_{MODALITY}.

    Recomputes each experiment's target label from its subject, imaging
    date, same-day time ordering, and modality (derived from its
    ``xsiType``), then renames any experiment whose current label does not
    already match. An experiment already at its target label is left alone
    (no rewrite). Two experiments that would compute the same target label
    are both refused rather than either one being renamed silently, and an
    experiment whose target collides with another experiment's *current*
    label (outside this run's rename set) is refused the same way.

    Each rename is confirmed through its XNAT workflow, not the HTTP
    reply: relabelling moves the session's archive directory, which for a
    large session takes hours, and the next rename waits for it.

    Run ``subject rename`` first if this project's subjects still need
    their own labels normalized -- this command only touches experiment
    labels, using subjects' current labels as-is. ``--subject-pattern``
    limits the pass to subjects whose label matches a regex, so subjects
    still outside the project's naming convention are left untouched.

    \b
    Example:
        xnatctl session normalize-labels -P MYPROJ --dry-run
        xnatctl session normalize-labels -P MYPROJ --yes
        xnatctl session normalize-labels -P MYPROJ --subject-pattern '^MYPROJ_' --yes
    """
    project = validate_project_id(require_project_from_context(ctx, project))
    service = SessionLabelService(ctx.get_client())
    plan = service.plan_label_normalization(project, subject_pattern=subject_pattern)

    renames = plan["renames"]
    skipped = plan["skipped"]
    prefix = "[DRY-RUN] " if dry_run else ""

    if renames:
        click.echo(f"{prefix}Renames ({len(renames)}):")
        for item in renames:
            click.echo(f"  {item['old_label']} -> {item['new_label']}")

    if skipped:
        click.echo(f"\nSkipped ({len(skipped)}):")
        for item in skipped:
            click.echo(f"  {item['label']}: {item['reason']}")

    if dry_run:
        return

    result = service.apply_label_normalization(plan)
    if result["failed"]:
        click.echo(f"\nFailed ({len(result['failed'])}):", err=True)
        for f in result["failed"]:
            click.echo(f"  {f['old_label']} -> {f['new_label']}: {f['error']}", err=True)
    for r in result["unconfirmed"]:
        click.echo("\nNot confirmed finished on XNAT, so the run stopped:", err=True)
        click.echo(f"  {r['old_label']} -> {r['new_label']}: {r['error']}", err=True)
    if result["not_started"]:
        click.echo(
            f"\nNot started ({len(result['not_started'])}); run again once XNAT finishes:",
            err=True,
        )
        for r in result["not_started"]:
            click.echo(f"  {r['old_label']} -> {r['new_label']}", err=True)
    if result["failed"] or result["unconfirmed"]:
        raise SystemExit(1)

    print_success(f"Renamed {result['renamed']} experiment label(s), skipped {len(skipped)}")
