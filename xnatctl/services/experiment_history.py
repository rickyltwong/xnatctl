"""Sending an experiment change and confirming it from the experiment's history.

XNAT runs some experiment changes inside the HTTP request that starts
them, and they can take hours: a rename moves the session's archive
directory, and a subject change can re-run the project's anonymization over
every file. A proxy can time the request out while XNAT keeps working, so
these changes are never resent after a timeout or server error; they are
confirmed from the workflow records instead.

Each change carries a unique ``event_reason``. XNAT stores it on the
workflows the request starts with the request's own event details -- the
change itself, and the anonymization a subject change re-runs -- and lists
it in the experiment's history, so this change's records are told apart
from any other work on the experiment.

Two XNAT 1.9 behaviours limit what the history shows. The anonymization
after a subject change is recorded only when it ends: while it runs, the
history shows the subject change complete and nothing else, so a caller
whose change may be followed by it names it as ``follow_up``. XNAT
decides whether to run it during the request, so after a lost reply
nothing seen from outside shows whether it ran: a success then needs its
record. Where XNAT does not run it (an experiment that is not an image
session, or the site setting rerunProjectAnonOnRename off), or it ends in
an unexpected error and leaves no record, a lost reply is never confirmed:
the wait ends unconfirmed when the timeout runs out (or, if the request
itself used it up, after one more read of the history). The
anonymization a label rename re-runs carries no reason, and the rename
still completes if it fails, so a confirmed rename says nothing about it.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from time import monotonic, sleep
from typing import TYPE_CHECKING
from uuid import uuid4

from xnatctl.core.exceptions import (
    HTTPResponseError,
    OperationError,
    RetryExhaustedError,
    ServerError,
    XNATConnectionError,
    XNATCtlError,
)
from xnatctl.core.retry import PERMANENT_TRANSPORT_ERRORS
from xnatctl.core.validation import quote_path_segment

if TYPE_CHECKING:
    from xnatctl.core.client import XNATClient

logger = logging.getLogger(__name__)

HISTORY_READ_TIMEOUT_SECONDS = 60

# Read failures worth retrying: the next read can succeed. ValueError covers
# a body that is not JSON or not a usable history document (e.g. a proxy
# error page, or a row for this change with no usable event_id). A
# connection error caused by a redirect loop or a malformed URL is not.
_TRANSIENT_READ_ERRORS = (XNATConnectionError, ServerError, ValueError)

# A rate limit answers before a request runs, so a change answered 429 was
# not made. The client's retry policy also counts 503 as sent before
# running, but a proxy can send 503 after forwarding the request (an
# upstream reset before the reply), so here a 503 leaves the outcome open.
_REFUSED_BEFORE_RUNNING = frozenset({429})

Workflows = dict[int, tuple[str, str]]
# History entries that may belong to this change but cannot be read: what
# is wrong with each, and whether it shows a failed status.
Unreadable = list[tuple[str, bool]]


class UnconfirmedChangeError(OperationError):
    """A change to an experiment could not be confirmed finished.

    XNAT may still be working on it. Acting on the same experiment, or on a
    label the change is vacating, could race it, so callers stop rather than
    move on to the next item.
    """


def is_finished(status: str) -> bool:
    """Whether a lower-cased workflow status is terminal."""
    return status == "complete" or _is_failed(status)


def _is_failed(status: str) -> bool:
    return status.startswith("failed")


def _refused_before_running(exc: Exception) -> bool:
    status = exc.last_error if isinstance(exc, RetryExhaustedError) else exc
    return isinstance(status, HTTPResponseError) and status.status_code in _REFUSED_BEFORE_RUNNING


def _worth_retrying(exc: Exception) -> bool:
    return isinstance(exc, _TRANSIENT_READ_ERRORS) and not isinstance(
        exc.__cause__, PERMANENT_TRANSPORT_ERRORS
    )


def _history_events(
    client: XNATClient, exp_id: str, timeout: int, max_retries: int | None = 0
) -> list[object]:
    body = client.get_json(
        f"/data/experiments/{quote_path_segment(exp_id)}/history",
        timeout=timeout,
        max_retries=max_retries,
    )
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        raise ValueError("the history response has no events list")
    return events


def _tagged_workflows(
    client: XNATClient, exp_id: str, tag: str, timeout: int
) -> tuple[Workflows, Unreadable]:
    """Return the history rows carrying ``tag``, and those of them that cannot be read.

    Rows are ``{event_id: (action, status)}``; an entry that is not an
    object, or a row with no usable or a repeated ``event_id``, cannot be
    read. A read with such entries cannot be trusted to show every workflow's
    state, but a failure it shows is still a failure.

    Raises:
        ValueError: If the response is not a history document.
    """
    found: Workflows = {}
    unreadable: Unreadable = []
    for event in _history_events(client, exp_id, timeout):
        if not isinstance(event, dict):
            unreadable.append((f"a history entry that is not an object: {event!r:.80}", False))
            continue
        if event.get("event_reason") != tag:
            continue
        action, status = (
            str(event.get("event_action") or ""),
            str(event.get("event_status") or "").lower(),
        )
        event_id = _event_id(event.get("event_id"))
        if event_id is None:
            why = f"event_id {event.get('event_id')!r:.40}"
        elif event_id in found:
            why = f"workflow {event_id} listed twice"
        else:
            found[event_id] = (action, status)
            continue
        unreadable.append((f"{why} ({action}: {status})", _is_failed(status)))
    return found, unreadable


def _event_id(raw: object) -> int | None:
    """A workflow ID (a non-negative integer, or one written in decimal digits), else None."""
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and raw.isascii() and raw.isdigit():
        try:
            return int(raw)
        except ValueError:  # more digits than Python converts
            return None
    return None


def change_and_confirm(
    client: XNATClient,
    exp_id: str,
    send: Callable[[str, int], object],
    *,
    operation: str,
    what: str,
    action: str,
    timeout: float,
    appear: float,
    poll: float,
    follow_up: str | None = None,
) -> None:
    """Send one change to an experiment, then confirm it from the experiment's history.

    ``send(reason, read_timeout)`` makes the request with the
    ``event_reason`` and read timeout it is given. It must not parse the
    reply's body, or resend the request after a timeout or server error;
    the client's resend after a 401 is safe, since XNAT refuses a request
    without a valid session before running it. The read timeout is the
    whole ``timeout``: XNAT does the work inside the request, so a clean
    reply means it has finished. A timeout, a dropped connection or a 5xx
    leaves the outcome open, so the history decides. A 429, which a rate
    limit sends before the request runs, and XNAT's other errors mean the
    change was refused, and they propagate. The history is read once
    before sending (with the client's usual retries), so a change whose
    history cannot be read, or has an entry that is not an object, is
    never sent.

    The change is confirmed once one history read shows every workflow
    carrying its reason complete, an ``action`` workflow (the change
    itself) among them. ``follow_up`` names the action of a workflow XNAT
    may run after the change and records only when it ends; after a
    request that did not return cleanly, a success also needs a workflow
    with that action. A failed read, one that no longer lists a workflow
    already seen, or one with a row for the change that cannot be read
    never confirms a success. A workflow seen failed ends the wait at once.

    ``timeout`` bounds the wait, from sending the change to confirming it;
    a reply already in flight when it passes is still used, and the history
    is read at least once after the request even if the request used it
    up. ``appear`` bounds the wait, after the request, for the change's
    first workflow.

    Raises:
        UnconfirmedChangeError: If the change is not confirmed finished in
            time, its history cannot be read after it was sent, or one of
            its workflows failed while another was still running. XNAT may
            still be working on the experiment.
        OperationError: If the change was sent and its workflows ended, one
            in a failure; or, with nothing sent, if the history before
            sending is not a history document. Any other error reading the
            history before sending, and XNAT refusing the request, propagate
            with nothing changed.
    """
    try:
        events = _history_events(client, exp_id, HISTORY_READ_TIMEOUT_SECONDS, max_retries=None)
        if not all(isinstance(event, dict) for event in events):
            # Such an entry would keep every later read from confirming.
            raise ValueError("the history has an entry that is not an object")
    except ValueError as exc:
        raise OperationError(operation, f"{what} was not sent: {exc}") from exc

    deadline = monotonic() + timeout
    tag = f"xnatctl {operation} {uuid4().hex}"
    request_error: XNATCtlError | None = None
    try:
        send(tag, max(1, math.ceil(timeout)))
    except (XNATConnectionError, ServerError) as exc:
        if _refused_before_running(exc):
            raise
        request_error = exc
        logger.info("%s did not return cleanly (%s); confirming from history", what, exc)

    workflows = _wait_until_finished(
        client,
        exp_id,
        tag,
        operation=operation,
        what=what,
        action=action,
        timeout=timeout,
        deadline=deadline,
        appear_by=min(deadline, monotonic() + appear),
        poll=poll,
        follow_up=None if request_error is None else follow_up,
        request_error=request_error,
    )
    states = {f"{a} {wid}": s for wid, (a, s) in sorted(workflows.items())}
    failed = {name: s for name, s in states.items() if _is_failed(s)}
    if not failed:
        return
    if not all(is_finished(s) for s in states.values()):
        raise UnconfirmedChangeError(
            operation,
            f"{what} failed while XNAT was still running part of it: {states}; "
            "XNAT may still be running it",
        )
    raise OperationError(operation, f"{what} did not complete: {failed}")


def _wait_until_finished(
    client: XNATClient,
    exp_id: str,
    tag: str,
    *,
    operation: str,
    what: str,
    action: str,
    timeout: float,
    deadline: float,
    appear_by: float,
    poll: float,
    follow_up: str | None,
    request_error: XNATCtlError | None,
) -> Workflows:
    """Poll the ``tag`` workflows until they confirm the change or one fails; return them.

    Returns the last state read of every ``tag`` workflow seen: all
    complete in one read that lists them all, an ``action`` and (if given)
    a ``follow_up`` workflow among them; or as soon as one is failed.

    Raises:
        UnconfirmedChangeError: If none appeared by ``appear_by``, they are
            not confirmed finished by ``deadline``, a read fails for a
            reason a retry will not fix, or a read shows a failure beside a
            row whose state cannot be read.
    """
    seen: Workflows = {}
    read_error: XNATCtlError | ValueError | None = None
    # A request that used up the wait still gets one read of the history.
    late_read = monotonic() >= appear_by
    while (now := monotonic()) < (limit := deadline if seen else appear_by) or late_read:
        read_timeout = _read_timeout(
            HISTORY_READ_TIMEOUT_SECONDS if late_read else limit - now,
            HISTORY_READ_TIMEOUT_SECONDS,
        )
        late_read = False
        try:
            rows, unreadable = _tagged_workflows(client, exp_id, tag, read_timeout)
        except (XNATCtlError, ValueError) as exc:
            if not _worth_retrying(exc):
                raise UnconfirmedChangeError(
                    operation,
                    f"{what} could not be confirmed: reading the experiment's history "
                    f"failed ({exc}); XNAT may still be running it",
                ) from exc
            read_error = exc
        else:
            read_error = None
            missing = seen.keys() - rows.keys()
            new = rows.keys() - seen.keys()
            if new:
                logger.info("%s: watching workflow(s) %s", what, sorted(new))
            seen.update(rows)
            failed = any(_is_failed(s) for _a, s in seen.values())
            if unreadable:
                problems = "; ".join(why for why, _failed in unreadable)
                if failed or any(row_failed for _why, row_failed in unreadable):
                    states = {f"{a} {wid}": s for wid, (a, s) in sorted(seen.items())}
                    raise UnconfirmedChangeError(
                        operation,
                        f"{what} failed, and part of its history cannot be read: {states}; "
                        f"{problems}; XNAT may still be running it",
                    )
                read_error = ValueError(f"rows for this change cannot be read: {problems}")
            elif failed or (not missing and _confirms(rows, action, follow_up)):
                return seen
        pause = poll if seen else min(poll, 5.0)
        limit = deadline if seen else appear_by
        sleep(max(0.0, min(pause, limit - monotonic())))
    raise UnconfirmedChangeError(
        operation, _unconfirmed(what, timeout, seen, action, follow_up, request_error, read_error)
    )


def _confirms(rows: Workflows, action: str, follow_up: str | None) -> bool:
    """Whether one read shows the change done: all complete, with the actions it needs."""
    actions = {a for a, _s in rows.values()}
    return (
        all(s == "complete" for _a, s in rows.values())
        and action in actions
        and (follow_up is None or follow_up in actions)
    )


def _read_timeout(remaining: float, cap: int) -> int:
    """A read timeout of at most ``cap`` seconds that ends near ``remaining``."""
    return max(1, min(cap, math.ceil(remaining)))


def _unconfirmed(
    what: str,
    timeout: float,
    workflows: Workflows,
    action: str,
    follow_up: str | None,
    request_error: XNATCtlError | None,
    read_error: XNATCtlError | ValueError | None,
) -> str:
    if workflows:
        states = {f"{a} {wid}": s for wid, (a, s) in sorted(workflows.items())}
        actions = {a for a, _s in workflows.values()}
        message = f"{what} is not confirmed finished after {timeout:.0f}s: {states}"
        if action not in actions:
            message += f"; no {action!r} workflow"
        if follow_up is not None and follow_up not in actions:
            message += f"; no {follow_up!r} workflow, which XNAT records only when it ends"
    else:
        message = f"{what} could not be confirmed: no workflow for it appeared in its history"
    if request_error is not None:
        message += f"; the request failed ({request_error})"
    if read_error is not None:
        message += f"; the last history read failed ({read_error})"
    return message + "; XNAT may still be running it"
