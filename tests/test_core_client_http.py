from __future__ import annotations

import logging
from collections.abc import Callable
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from xnatctl.core.client import XNATClient
from xnatctl.core.exceptions import (
    AuthenticationError,
    NetworkError,
    RetryExhaustedError,
    ServerUnreachableError,
)
from xnatctl.core.exceptions import (
    RequestTimeoutError as XNATTimeoutError,
)
from xnatctl.core.logging import DetailsWithheldError

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("xnatctl.core.client.time.sleep", lambda _s: None)


def make_client(
    handler: Handler,
    *,
    max_retries: int = 3,
    **kwargs: object,
) -> tuple[XNATClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    client = XNATClient(
        base_url="https://xnat.example.org",
        max_retries=max_retries,
        transport=httpx.MockTransport(recording),
        **kwargs,
    )
    return client, calls


def query_of(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(urlparse(str(request.url)).query)


class TestTransportSeam:
    def test_transport_kwarg_is_used_for_requests(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, json={"ok": True}))

        resp = client.get("/data/projects")

        assert resp.status_code == 200
        assert resp.json() == {"ok": True}
        assert len(calls) == 1
        assert calls[0].url.path == "/data/projects"

    def test_transport_defaults_to_none(self) -> None:
        client = XNATClient(base_url="https://xnat.example.org")
        assert client.transport is None

    def test_base_url_is_applied_to_relative_paths(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, json={}))

        client.get("/data/projects")

        assert str(calls[0].url).startswith("https://xnat.example.org/data/projects")


class TestGetJson:
    def test_injects_format_json(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, json={"a": 1}))

        data = client.get_json("/data/projects")

        assert data == {"a": 1}
        assert query_of(calls[0])["format"] == ["json"]

    def test_preserves_caller_params(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, json={}))

        client.get_json("/data/projects", params={"columns": "ID"})

        q = query_of(calls[0])
        assert q["columns"] == ["ID"]
        assert q["format"] == ["json"]


class TestPing:
    def test_returns_version_and_hits_buildinfo(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, text="1.8.10"))

        result = client.ping()

        assert calls[0].url.path == "/xapi/siteConfig/buildInfo/version"
        assert result.version == "1.8.10"
        assert result.status == "ok"


class TestWhoami:
    def test_resolves_username_from_xapi_endpoint(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/xapi/users/username":
                return httpx.Response(200, text="jdoe")
            if request.url.path == "/xapi/users/jdoe":
                return httpx.Response(
                    200,
                    json={
                        "username": "jdoe",
                        "firstName": "Jane",
                        "lastName": "Doe",
                        "email": "jdoe@example.org",
                        "enabled": True,
                    },
                )
            return httpx.Response(404)

        client, _ = make_client(handler)

        info = client.whoami()

        assert info.username == "jdoe"
        assert info.firstname == "Jane"
        assert info.email == "jdoe@example.org"

    def test_html_response_is_not_treated_as_a_username(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/xapi/users/username":
                return httpx.Response(200, text="<html><body>Login</body></html>")
            return httpx.Response(404)

        client, _ = make_client(handler, username="configured")

        assert client.whoami().username == "configured"

    def test_falls_back_to_unknown_without_configured_username(self) -> None:
        client, _ = make_client(lambda _r: httpx.Response(404))

        info = client.whoami()

        assert info.username == "unknown"
        assert info.enabled is False


class TestTransportFailureMapping:
    def test_connect_error_retries_then_raises_retry_exhausted(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client, calls = make_client(handler, max_retries=1)

        with pytest.raises(RetryExhaustedError):
            client.get("/data/projects")

        assert len(calls) == 2, "initial attempt plus one retry"

    def test_connect_error_with_no_retries_still_raises_typed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client, calls = make_client(handler, max_retries=0)

        with pytest.raises(RetryExhaustedError):
            client.get("/data/projects")

        assert len(calls) == 1

    def test_connect_timeout_fails_fast_without_retrying(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("connect timed out", request=request)

        client, calls = make_client(handler, max_retries=3)

        with pytest.raises(XNATTimeoutError):
            client.get("/data/projects")

        assert len(calls) == 1, "connect timeout must not be retried"

    def test_connect_timeout_is_not_swallowed_by_the_timeout_branch(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("connect timed out", request=request)

        client, _ = make_client(handler, max_retries=3)

        with pytest.raises(XNATTimeoutError) as exc:
            client.get("/data/projects")

        assert not isinstance(exc.value, NetworkError)

    def test_read_timeout_is_retried_then_raises_retry_exhausted(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("read timed out", request=request)

        client, calls = make_client(handler, max_retries=2)

        with pytest.raises(RetryExhaustedError):
            client.get("/data/projects")

        assert len(calls) == 3, "initial attempt plus two retries"

    @pytest.mark.parametrize(
        "failure",
        [
            lambda request: httpx.Response(500, text="boom"),
            lambda request: httpx.Response(504, text="gateway timeout"),
            lambda request: (_ for _ in ()).throw(
                httpx.ReadTimeout("read timed out", request=request)
            ),
        ],
        ids=["500", "504", "read-timeout"],
    )
    @pytest.mark.parametrize("method", ["delete", "put"])
    def test_a_write_with_no_retries_is_sent_once(self, failure: Handler, method: str) -> None:
        # The per-call override beats the client's budget of 3.
        client, calls = make_client(failure, max_retries=3)

        with pytest.raises(RetryExhaustedError):
            getattr(client, method)("/data/experiments/E1", max_retries=0)

        assert len(calls) == 1

    def test_recovers_when_the_transport_stops_failing(self) -> None:
        attempts = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(200, json={"ok": True})

        client, calls = make_client(handler, max_retries=3)

        assert client.get("/data/projects").json() == {"ok": True}
        assert len(calls) == 3


class TestAuthenticate:
    def test_posts_to_jsession_and_stores_token(self) -> None:
        client, calls = make_client(
            lambda _r: httpx.Response(200, text="ABC123SESSION"),
            username="user",
            password="pass",
        )

        token = client.authenticate()

        assert token == "ABC123SESSION"
        assert client.session_token == "ABC123SESSION"
        assert client.is_authenticated
        assert calls[0].method == "POST"
        assert calls[0].url.path == "/data/JSESSION"

    def test_requires_credentials(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, text="X"))

        with pytest.raises(AuthenticationError):
            client.authenticate()

        assert calls == [], "no request is made without credentials"

    def test_non_200_raises_authentication_error(self) -> None:
        client, _ = make_client(
            lambda _r: httpx.Response(500, text="boom"),
            username="user",
            password="pass",
        )

        with pytest.raises(AuthenticationError):
            client.authenticate()

    def test_html_body_is_treated_as_invalid_credentials(self) -> None:
        client, _ = make_client(
            lambda _r: httpx.Response(200, text="<html><body>Login failed</body></html>"),
            username="user",
            password="bad",
        )

        with pytest.raises(AuthenticationError, match="Invalid credentials"):
            client.authenticate()

    def test_connect_timeout_maps_to_typed_timeout(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("connect timed out", request=request)

        client, _ = make_client(handler, username="user", password="pass")

        with pytest.raises(XNATTimeoutError):
            client.authenticate()

    def test_connect_error_maps_to_server_unreachable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client, _ = make_client(handler, username="user", password="pass")

        with pytest.raises(ServerUnreachableError):
            client.authenticate()

    def test_read_timeout_maps_to_network_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        client, _ = make_client(handler, username="user", password="pass")

        with pytest.raises(NetworkError):
            client.authenticate()


class TestSessionWiring:
    def test_session_token_is_sent_as_jsessionid_cookie(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, json={}))
        client.session_token = "TOK"

        client.get("/data/projects")

        assert "JSESSIONID=TOK" in calls[0].headers.get("cookie", "")

    def test_basic_auth_used_when_no_session_token(self) -> None:
        client, calls = make_client(
            lambda _r: httpx.Response(200, json={}),
            username="user",
            password="pass",
        )

        client.get("/data/projects")

        assert calls[0].headers.get("authorization", "").startswith("Basic ")

    def test_session_token_takes_precedence_over_basic_auth(self) -> None:
        client, calls = make_client(
            lambda _r: httpx.Response(200, json={}),
            username="user",
            password="pass",
        )
        client.session_token = "TOK"

        client.get("/data/projects")

        assert "authorization" not in calls[0].headers

    def test_invalidate_session_deletes_and_clears_token(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, text=""))
        client.session_token = "TOK"

        client.invalidate_session()

        assert client.session_token is None
        assert not client.is_authenticated
        assert calls[0].method == "DELETE"
        assert calls[0].url.path == "/data/JSESSION"

    def test_invalidate_session_clears_token_even_if_logout_fails(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client, _ = make_client(handler)
        client.session_token = "TOK"

        client.invalidate_session()

        assert client.session_token is None

    def test_invalidate_session_survives_any_transport_failure_and_logs_no_token(self) -> None:
        token = "TOK" + "-SECRET"

        def handler(_request: httpx.Request) -> httpx.Response:
            raise RuntimeError(f"bad cookie JSESSIONID={token}")

        client, _ = make_client(handler)
        client.session_token = token
        records: list[logging.LogRecord] = []

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        capture = Capture()
        client_logger = logging.getLogger("xnatctl.core.client")
        client_logger.addHandler(capture)
        try:
            client.invalidate_session()
        finally:
            client_logger.removeHandler(capture)

        assert client.session_token is None
        (record,) = records
        assert record.exc_info is not None
        assert isinstance(record.exc_info[1], DetailsWithheldError)
        assert str(record.exc_info[1]) == "RuntimeError"
        assert token not in logging.Formatter().format(record)

    def test_invalidate_session_is_a_noop_without_a_token(self) -> None:
        client, calls = make_client(lambda _r: httpx.Response(200, text=""))

        client.invalidate_session()

        assert calls == []

    def test_close_is_idempotent(self) -> None:
        client, _ = make_client(lambda _r: httpx.Response(200, json={}))
        client.get("/data/projects")

        client.close()
        client.close()

        assert client._client is None

    def test_context_manager_closes_the_client(self) -> None:
        client, _ = make_client(lambda _r: httpx.Response(200, json={}))

        with client as c:
            c.get("/data/projects")

        assert client._client is None


class TestNoHttpxExceptionEscapes:
    @staticmethod
    def _transport_exceptions() -> list[type[httpx.HTTPError]]:
        def leaves(cls: type) -> list[type]:
            subs = cls.__subclasses__()
            return [cls] if not subs else [leaf for sub in subs for leaf in leaves(sub)]

        return [c for c in leaves(httpx.RequestError) if not issubclass(c, httpx.HTTPStatusError)]

    def test_the_enumeration_is_not_empty(self) -> None:
        found = self._transport_exceptions()

        assert len(found) >= 8, f"only found {[c.__name__ for c in found]}"
        assert httpx.TooManyRedirects in found, "the regression case must be covered"

    @pytest.mark.parametrize("exc_type", _transport_exceptions.__func__(), ids=lambda c: c.__name__)
    def test_it_is_translated(self, exc_type: type[httpx.HTTPError]) -> None:
        from xnatctl.core.exceptions import XNATCtlError

        def handler(_request: httpx.Request) -> httpx.Response:
            raise exc_type("simulated")

        client, _ = make_client(handler, max_retries=1)

        with pytest.raises(XNATCtlError):
            client.get_json("/data/projects")

    def test_a_redirect_loop_is_not_retried(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.TooManyRedirects("simulated")

        client, calls = make_client(handler, max_retries=3)

        with pytest.raises(NetworkError):
            client.get_json("/data/projects")

        assert len(calls) == 1
