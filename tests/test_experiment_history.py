from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from conftest import HistoryClock

from xnatctl.core.exceptions import (
    NetworkError,
    OperationError,
    PermissionDeniedError,
    RetryExhaustedError,
    ServerError,
)
from xnatctl.services.experiment_history import (
    UnconfirmedChangeError,
    change_and_confirm,
)

MOVED = "Modified subject"
ANON = "Anonymization post subject change"
MINE = object()


def _event(event_id: int, action: str, status: str, reason: object = MINE) -> dict[str, Any]:
    return {"event_id": event_id, "event_action": action, "event_status": status, "reason": reason}


class FakeXnat:
    """History reads served in turn after the change is sent; the last one repeats.

    A read is a list of events (``MINE`` rows carry the sent reason; an
    entry that is not a dict is served as is), an exception to raise, or a
    raw body. Before the change is sent, the
    history read returns ``preflight``.
    """

    def __init__(self, *reads: object, preflight: object = None) -> None:
        self.reads = reads
        self.preflight = {"events": []} if preflight is None else preflight
        self.tag: str | None = None
        self.request_timeout: int | None = None
        self.sent = 0
        self.history_reads = 0
        self.client = MagicMock()
        self.client.get_json.side_effect = self._get_json

    def send(self, tag: str, timeout: int) -> None:
        self.tag = tag
        self.request_timeout = timeout
        self.sent += 1

    def _get_json(self, path: str, **_: object) -> object:
        read = self.preflight
        if self.tag is not None:
            self.history_reads += 1
            read = self.reads[min(self.history_reads, len(self.reads)) - 1]
        if isinstance(read, Exception):
            raise read
        if not isinstance(read, list):
            return read
        return {
            "events": [
                {
                    **{k: v for k, v in e.items() if k != "reason"},
                    "event_reason": self.tag if e["reason"] is MINE else e["reason"],
                }
                if isinstance(e, dict)
                else e
                for e in read
            ]
        }


def _confirm(
    xnat: FakeXnat,
    send: Callable[[str, int], object] | None = None,
    *,
    timeout: float = 3600,
    appear: float = 120,
    poll: float = 30,
    follow_up: str | None = None,
) -> None:
    change_and_confirm(
        xnat.client,
        "E1",
        send or xnat.send,
        operation="merge",
        what="subject change of E1",
        action=MOVED,
        timeout=timeout,
        appear=appear,
        poll=poll,
        follow_up=follow_up,
    )


def _times_out(
    xnat: FakeXnat, clock: HistoryClock, after: float = 60
) -> Callable[[str, int], None]:
    def send(tag: str, timeout: int) -> None:
        xnat.send(tag, timeout)
        clock.now += after
        raise NetworkError("https://x", "read timed out")

    return send


class TestSending:
    def test_a_clean_reply_is_confirmed_from_the_tagged_workflow(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        _confirm(xnat)

        assert xnat.sent == 1
        assert xnat.tag is not None and xnat.tag.startswith("xnatctl merge ")
        assert xnat.request_timeout == 3600
        before, after = xnat.client.get_json.call_args_list
        assert before.kwargs == {"timeout": 60, "max_retries": None}
        assert after.kwargs == {"timeout": 60, "max_retries": 0}

    def test_the_request_may_take_the_whole_budget(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        _confirm(xnat, timeout=14400)

        assert xnat.request_timeout == 14400

    def test_a_5xx_reply_is_confirmed_from_history_not_resent(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        def server_error(tag: str, timeout: int) -> None:
            xnat.send(tag, timeout)
            raise ServerError(504, "PUT", "/data/experiments/E1")

        _confirm(xnat, server_error)

        assert xnat.sent == 1
        assert xnat.history_reads == 1

    @pytest.mark.parametrize(
        "error",
        [
            RetryExhaustedError("request", 1, ServerError(429, "PUT", "/x")),
            ServerError(429, "PUT", "/x"),
        ],
        ids=["after-the-retry-ladder", "bare"],
    )
    def test_a_rate_limited_change_is_a_refusal(self, error: Exception) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        def refused(tag: str, timeout: int) -> None:
            xnat.send(tag, timeout)
            raise error

        with pytest.raises(type(error)):
            _confirm(xnat, refused)
        assert xnat.history_reads == 0

    @pytest.mark.parametrize("status", [502, 503])
    def test_a_5xx_after_the_retry_ladder_is_confirmed_from_history(self, status: int) -> None:
        # A proxy can send 503 after forwarding the request.
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        def server_error(tag: str, timeout: int) -> None:
            xnat.send(tag, timeout)
            raise RetryExhaustedError("request", 1, ServerError(status, "PUT", "/x"))

        _confirm(xnat, server_error)

        assert xnat.history_reads == 1

    def test_each_change_gets_its_own_reason(self) -> None:
        tags = []
        for _ in range(2):
            xnat = FakeXnat([_event(10, MOVED, "Complete")])
            _confirm(xnat)
            tags.append(xnat.tag)

        assert tags[0] != tags[1]

    def test_an_unreadable_history_means_nothing_is_sent(self) -> None:
        xnat = FakeXnat(preflight={"unexpected": True})

        with pytest.raises(OperationError, match="was not sent"):
            _confirm(xnat)
        assert xnat.sent == 0

    def test_a_history_with_an_entry_that_is_not_an_object_means_nothing_is_sent(self) -> None:
        xnat = FakeXnat(preflight={"events": [7]})

        with pytest.raises(OperationError, match="was not sent: .*not an object"):
            _confirm(xnat)
        assert xnat.sent == 0

    def test_a_history_error_before_sending_propagates_and_nothing_is_sent(self) -> None:
        xnat = FakeXnat(preflight=ServerError(502, "GET", "/history"))

        with pytest.raises(ServerError):
            _confirm(xnat)
        assert xnat.sent == 0

    def test_a_refused_request_propagates_without_waiting(self, history_clock) -> None:
        xnat = FakeXnat([])

        def refused(tag: str, timeout: int) -> None:
            raise PermissionDeniedError("experiment", "edit")

        with pytest.raises(PermissionDeniedError):
            _confirm(xnat, refused)
        assert xnat.history_reads == 0
        assert history_clock.sleeps == []


class TestWhichWorkflowsCount:
    def test_workflows_from_other_requests_are_ignored(self) -> None:
        xnat = FakeXnat(
            [
                _event(9, MOVED, "In Progress", reason="someone else"),
                _event(10, MOVED, "Complete"),
                _event(11, ANON, "Failed", reason=None),
            ]
        )

        _confirm(xnat)

    def test_every_workflow_carrying_the_reason_must_complete(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete"), _event(11, MOVED, "Failed")])

        with pytest.raises(OperationError, match="did not complete") as info:
            _confirm(xnat)
        assert not isinstance(info.value, UnconfirmedChangeError)
        assert "Modified subject 11" in str(info.value)

    @pytest.mark.parametrize("lost_reply", [False, True], ids=["clean-reply", "lost-reply"])
    def test_the_change_s_own_workflow_must_be_among_them(
        self, history_clock, lost_reply: bool
    ) -> None:
        xnat = FakeXnat([_event(11, ANON, "Complete")])
        send = _times_out(xnat, history_clock) if lost_reply else None

        with pytest.raises(UnconfirmedChangeError, match="no 'Modified subject' workflow"):
            _confirm(xnat, send, timeout=300, follow_up=ANON)

    def test_a_failure_ends_the_wait_at_once(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete"), _event(11, ANON, "Failed")])

        with pytest.raises(OperationError, match="did not complete") as info:
            _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)
        assert not isinstance(info.value, UnconfirmedChangeError)
        assert xnat.history_reads == 1
        assert history_clock.sleeps == []

    def test_a_failure_while_another_workflow_runs_is_unconfirmed_at_once(
        self, history_clock
    ) -> None:
        xnat = FakeXnat([_event(10, MOVED, "In Progress"), _event(11, ANON, "Failed")])

        with pytest.raises(UnconfirmedChangeError, match="failed while XNAT was still running"):
            _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)
        assert xnat.history_reads == 1
        assert history_clock.sleeps == []

    def test_a_workflow_read_complete_then_failed_fails_the_change(self, history_clock) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "Complete")],
            [_event(10, MOVED, "Failed"), _event(11, ANON, "Complete")],
        )

        with pytest.raises(OperationError, match="'Modified subject 10': 'failed'") as info:
            _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)
        assert not isinstance(info.value, UnconfirmedChangeError)

    def test_a_read_missing_a_running_workflow_does_not_confirm(self) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "Complete"), _event(12, "Other step", "In Progress")],
            [_event(10, MOVED, "Complete")],
        )

        with pytest.raises(UnconfirmedChangeError, match="'Other step 12': 'in progress'"):
            _confirm(xnat, timeout=300)

    def test_an_unfinished_workflow_that_drops_out_is_not_finished(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "In Progress")], [])

        with pytest.raises(UnconfirmedChangeError, match="in progress"):
            _confirm(xnat, timeout=300)


class TestFollowUp:
    def test_after_a_clean_reply_no_follow_up_row_is_needed(self) -> None:
        # XNAT answers only after the follow-up ends and is recorded, so a
        # clean reply with none in the history means none ran.
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        _confirm(xnat, follow_up=ANON)

        assert xnat.history_reads == 1

    def test_after_a_lost_reply_the_follow_up_is_waited_for(self, history_clock) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "Complete")],
            [_event(10, MOVED, "Complete")],
            [_event(10, MOVED, "Complete"), _event(11, ANON, "Complete")],
        )

        _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)

        assert xnat.history_reads == 3
        assert history_clock.sleeps == [30, 30]

    def test_a_follow_up_that_never_shows_leaves_it_unconfirmed(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        with pytest.raises(UnconfirmedChangeError, match="records only when it ends"):
            _confirm(xnat, _times_out(xnat, history_clock), timeout=300, follow_up=ANON)

    def test_a_failed_follow_up_fails_the_change(self, history_clock) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "Complete")],
            [_event(10, MOVED, "Complete"), _event(11, ANON, "Failed")],
        )

        with pytest.raises(OperationError, match="did not complete") as info:
            _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)
        assert not isinstance(info.value, UnconfirmedChangeError)

    def test_after_a_lost_reply_without_a_follow_up_one_read_confirms(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")])

        _confirm(xnat, _times_out(xnat, history_clock))

        assert xnat.history_reads == 1
        assert history_clock.sleeps == []

    def test_a_failed_read_does_not_confirm(self, history_clock) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "Complete")],
            NetworkError("https://x", "reset"),
            [_event(10, MOVED, "Complete"), _event(11, ANON, "Complete")],
        )

        _confirm(xnat, _times_out(xnat, history_clock), follow_up=ANON)

        assert xnat.history_reads == 3

    def test_a_read_that_no_longer_lists_a_workflow_does_not_confirm(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")], [_event(11, ANON, "Complete")])

        with pytest.raises(UnconfirmedChangeError, match="not confirmed finished"):
            _confirm(xnat, _times_out(xnat, history_clock), timeout=300, follow_up=ANON)

    def test_reads_that_keep_failing_leave_it_unconfirmed(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete")], NetworkError("https://x", "reset"))

        with pytest.raises(UnconfirmedChangeError, match="last history read failed"):
            _confirm(xnat, _times_out(xnat, history_clock), timeout=300, follow_up=ANON)


class TestReadFailures:
    @pytest.mark.parametrize(
        "failure",
        [
            NetworkError("https://x", "reset"),
            ServerError(502, "GET", "/history"),
            ValueError("not JSON"),
            {"unexpected": True},
        ],
        ids=["network", "server-error", "not-json", "not-a-history"],
    )
    def test_a_transient_failure_is_retried(self, failure: object) -> None:
        xnat = FakeXnat(failure, [_event(10, MOVED, "Complete")])

        _confirm(xnat)

        assert xnat.history_reads == 2

    @pytest.mark.parametrize(
        "bad_row",
        [
            {"event_action": MOVED, "event_status": "In Progress", "reason": MINE},
            _event("x", MOVED, "In Progress"),  # type: ignore[arg-type]
            _event(float("inf"), MOVED, "In Progress"),  # type: ignore[arg-type]
            _event(True, MOVED, "Complete"),
            _event(9.5, MOVED, "Complete"),  # type: ignore[arg-type]
            _event("9.5", MOVED, "Complete"),  # type: ignore[arg-type]
            _event(-1, MOVED, "Complete"),
            _event(10, MOVED, "In Progress"),
        ],
        ids=[
            "no-id",
            "not-a-number",
            "infinite",
            "boolean",
            "fraction",
            "fraction-as-text",
            "negative",
            "repeated",
        ],
    )
    def test_a_snapshot_with_an_unusable_row_of_this_change_is_not_trusted(
        self, bad_row: dict[str, Any]
    ) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete"), bad_row], [_event(10, MOVED, "Complete")])

        _confirm(xnat)

        assert xnat.history_reads == 2

    @pytest.mark.parametrize(
        "rows",
        [
            [_event("x", MOVED, "Complete"), _event(11, ANON, "Failed")],  # type: ignore[arg-type]
            [_event(10, MOVED, "Complete"), _event("x", ANON, "Failed")],  # type: ignore[arg-type]
            [_event(10, MOVED, "Complete"), _event(10, ANON, "Failed")],
            [_event("9" * 5000, MOVED, "Complete"), _event(11, ANON, "Failed")],  # type: ignore[arg-type]
        ],
        ids=["beside-a-failure", "a-failed-row", "repeated-as-failed", "beside-a-too-long-id"],
    )
    def test_a_failure_beside_an_unreadable_row_stops_at_once_as_unconfirmed(
        self, history_clock, rows: list[dict[str, Any]]
    ) -> None:
        xnat = FakeXnat(rows, [_event(10, MOVED, "Complete")])

        with pytest.raises(UnconfirmedChangeError, match="part of its history cannot be read"):
            _confirm(xnat)
        assert xnat.history_reads == 1
        assert history_clock.sleeps == []

    def test_a_history_entry_that_is_not_an_object_is_not_trusted(self) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Complete"), 7], [_event(10, MOVED, "Complete")])

        _confirm(xnat)

        assert xnat.history_reads == 2

    def test_an_id_written_as_text_is_used(self) -> None:
        xnat = FakeXnat([_event("10", MOVED, "Complete")])  # type: ignore[arg-type]

        _confirm(xnat)

        assert xnat.history_reads == 1

    def test_a_connection_error_a_retry_cannot_fix_stops_at_once(self, history_clock) -> None:
        loop = NetworkError("https://x", "TooManyRedirects")
        loop.__cause__ = httpx.TooManyRedirects("redirect loop")
        xnat = FakeXnat([_event(10, MOVED, "In Progress")], loop)

        with pytest.raises(UnconfirmedChangeError, match="reading the experiment's history"):
            _confirm(xnat)
        assert xnat.history_reads == 2

    def test_a_refused_read_stops_at_once_as_unconfirmed(self, history_clock) -> None:
        xnat = FakeXnat(
            [_event(10, MOVED, "In Progress")], PermissionDeniedError("history", "read")
        )

        with pytest.raises(UnconfirmedChangeError, match="reading the experiment's history"):
            _confirm(xnat)
        assert xnat.history_reads == 2


class TestDeadlines:
    def test_no_workflow_after_a_clean_reply_is_unconfirmed(self, history_clock) -> None:
        xnat = FakeXnat([])

        with pytest.raises(UnconfirmedChangeError, match="no workflow for it appeared"):
            _confirm(xnat, appear=12)
        assert sum(history_clock.sleeps) == 12

    def test_no_workflow_after_a_failed_request_names_the_failure(self, history_clock) -> None:
        xnat = FakeXnat([])

        with pytest.raises(UnconfirmedChangeError, match="read timed out"):
            _confirm(xnat, _times_out(xnat, history_clock))

    def test_one_deadline_covers_the_request_and_the_wait(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Running")])

        with pytest.raises(UnconfirmedChangeError, match="not confirmed finished after 100s"):
            _confirm(xnat, _times_out(xnat, history_clock, after=60), timeout=100)

        assert history_clock.now <= 100
        last_read = xnat.client.get_json.call_args
        assert last_read.kwargs["timeout"] <= 100 - 60

    def test_reads_while_waiting_for_the_first_workflow_end_with_that_wait(
        self, history_clock
    ) -> None:
        xnat = FakeXnat([])

        with pytest.raises(UnconfirmedChangeError):
            _confirm(xnat, appear=3)

        assert [c.kwargs["timeout"] for c in xnat.client.get_json.call_args_list[1:]] == [3]

    @pytest.mark.parametrize(("status", "confirmed"), [("Complete", True), ("In Progress", False)])
    def test_a_request_that_used_up_the_wait_still_gets_one_read(
        self, history_clock, status: str, confirmed: bool
    ) -> None:
        xnat = FakeXnat([_event(10, MOVED, status)])
        send = _times_out(xnat, history_clock, after=600)

        if confirmed:
            _confirm(xnat, send, timeout=600)
        else:
            with pytest.raises(UnconfirmedChangeError, match="not confirmed finished after 600s"):
                _confirm(xnat, send, timeout=600)

        assert xnat.history_reads == 1
        assert xnat.client.get_json.call_args.kwargs["timeout"] == 60
        assert sum(history_clock.sleeps) == 0

    def test_sleeps_never_run_past_the_deadline(self, history_clock) -> None:
        xnat = FakeXnat([_event(10, MOVED, "Running")])

        with pytest.raises(UnconfirmedChangeError):
            _confirm(xnat, timeout=100)

        assert history_clock.sleeps == [30, 30, 30, 10]
