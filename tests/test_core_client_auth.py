from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from xnatctl.core.client import XNATClient
from xnatctl.core.exceptions import (
    NetworkError,
    PermissionDeniedError,
    ResourceNotFoundError,
    SessionExpiredError,
)


def _make_response(status_code: int) -> httpx.Response:
    req = httpx.Request("GET", "https://example.org/data/user")
    return httpx.Response(status_code, request=req, json={"ok": True})


def _make_text_response(path: str, text: str, status_code: int = 200) -> httpx.Response:
    req = httpx.Request("GET", f"https://example.org{path}")
    return httpx.Response(status_code, request=req, text=text)


def test_request_auto_reauth_retries_once_on_401(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
    )

    mock_httpx = MagicMock()
    mock_httpx.request = MagicMock(side_effect=[_make_response(401), _make_response(200)])
    monkeypatch.setattr(client, "_get_client", MagicMock(return_value=mock_httpx))

    def fake_authenticate() -> str:
        client.session_token = "new-token"
        return "new-token"

    monkeypatch.setattr(client, "authenticate", MagicMock(side_effect=fake_authenticate))

    resp = client.get("/data/user")

    assert resp.status_code == 200
    client.authenticate.assert_called_once()
    assert mock_httpx.request.call_count == 2

    cookie_sets = [
        c.args for c in mock_httpx.cookies.set.call_args_list if c.args[:1] == ("JSESSIONID",)
    ]
    assert cookie_sets[0] == ("JSESSIONID", "old-token")
    assert cookie_sets[1] == ("JSESSIONID", "new-token")


def test_request_raises_session_expired_when_auto_reauth_disabled(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=False,
        max_retries=0,
    )

    mock_httpx = MagicMock()
    mock_httpx.request = MagicMock(return_value=_make_response(401))
    monkeypatch.setattr(client, "_get_client", MagicMock(return_value=mock_httpx))

    with pytest.raises(SessionExpiredError) as excinfo:
        client.get("/data/user")

    err = excinfo.value
    assert err.details["status_code"] == 401
    assert err.details["method"] == "GET"
    assert err.details["path"] == "/data/user"


def test_request_raises_session_expired_when_no_creds(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
    )

    mock_httpx = MagicMock()
    mock_httpx.request = MagicMock(return_value=_make_response(401))
    monkeypatch.setattr(client, "_get_client", MagicMock(return_value=mock_httpx))

    with pytest.raises(SessionExpiredError):
        client.get("/data/user")


def test_request_raises_permission_denied_on_403_without_reauth(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="token",
        auto_reauth=True,
        max_retries=0,
    )

    mock_httpx = MagicMock()
    mock_httpx.request = MagicMock(return_value=_make_response(403))
    monkeypatch.setattr(client, "_get_client", MagicMock(return_value=mock_httpx))
    monkeypatch.setattr(client, "authenticate", MagicMock())

    with pytest.raises(PermissionDeniedError) as excinfo:
        client.get("/data/user")

    client.authenticate.assert_not_called()
    err = excinfo.value
    assert err.details["status_code"] == 403
    assert err.details["method"] == "GET"
    assert err.details["path"] == "/data/user"


def test_request_raises_resource_not_found_on_404_with_status_details(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="token",
        max_retries=0,
    )

    mock_httpx = MagicMock()
    mock_httpx.request = MagicMock(return_value=_make_response(404))
    monkeypatch.setattr(client, "_get_client", MagicMock(return_value=mock_httpx))

    with pytest.raises(ResourceNotFoundError) as excinfo:
        client.get("/data/user")

    err = excinfo.value
    assert err.details["status_code"] == 404
    assert err.details["method"] == "GET"
    assert err.details["path"] == "/data/user"


def test_whoami_uses_current_username_endpoint_and_preserves_username_hint(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="Ricky_Wong",
        session_token="token",
    )

    def fake_get(path: str, **kwargs):
        if path == "/xapi/users/username":
            return _make_text_response(path, "ricky_wong")
        raise AssertionError(f"unexpected path: {path}")

    def fake_get_json(path: str, **kwargs):
        if path == "/xapi/users/ricky_wong":
            return {
                "username": "ricky_wong",
                "firstName": "Ricky",
                "lastName": "Wong",
                "email": "ricky@example.org",
                "enabled": True,
            }
        raise AssertionError(f"unexpected path: {path}")

    monkeypatch.setattr(client, "get", fake_get)
    monkeypatch.setattr(client, "get_json", fake_get_json)

    result = client.whoami()

    assert result.model_dump() == {
        "username": "Ricky_Wong",
        "firstname": "Ricky",
        "lastname": "Wong",
        "email": "ricky@example.org",
        "enabled": True,
    }


def test_whoami_normalizes_explicit_null_name_and_email_fields(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="svc_account",
        session_token="token",
    )

    def fake_get(path: str, **kwargs):
        if path == "/xapi/users/username":
            return _make_text_response(path, "svc_account")
        raise AssertionError(f"unexpected path: {path}")

    def fake_get_json(path: str, **kwargs):
        if path == "/xapi/users/svc_account":
            return {
                "username": "svc_account",
                "firstName": None,
                "lastName": None,
                "email": None,
                "enabled": False,
            }
        raise AssertionError(f"unexpected path: {path}")

    monkeypatch.setattr(client, "get", fake_get)
    monkeypatch.setattr(client, "get_json", fake_get_json)

    result = client.whoami()

    assert result.model_dump() == {
        "username": "svc_account",
        "firstname": "",
        "lastname": "",
        "email": "",
        "enabled": False,
    }


def test_whoami_missing_payload_username_falls_back_without_losing_other_fields(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="jdoe",
        session_token="token",
    )

    def fake_get(path: str, **kwargs):
        if path == "/xapi/users/username":
            return _make_text_response(path, "jdoe")
        raise AssertionError(f"unexpected path: {path}")

    def fake_get_json(path: str, **kwargs):
        if path == "/xapi/users/jdoe":
            return {
                "username": None,
                "firstName": "Jane",
                "lastName": "Doe",
                "enabled": True,
            }
        raise AssertionError(f"unexpected path: {path}")

    monkeypatch.setattr(client, "get", fake_get)
    monkeypatch.setattr(client, "get_json", fake_get_json)

    result = client.whoami()

    assert result.username == "jdoe"
    assert result.firstname == "Jane"
    assert result.enabled is True


def test_whoami_defaults_enabled_to_false_for_a_genuinely_unusable_payload(monkeypatch):
    client = XNATClient(
        base_url="https://example.org",
        username="jdoe",
        session_token="token",
    )

    def fake_get(path: str, **kwargs):
        if path == "/xapi/users/username":
            return _make_text_response(path, "jdoe")
        raise AssertionError(f"unexpected path: {path}")

    def fake_get_json(path: str, **kwargs):
        if path == "/xapi/users/jdoe":
            return {
                "username": "jdoe",
                "firstName": "Jane",
                "enabled": {"unexpected": "shape"},
            }
        raise AssertionError(f"unexpected path: {path}")

    monkeypatch.setattr(client, "get", fake_get)
    monkeypatch.setattr(client, "get_json", fake_get_json)

    result = client.whoami()

    assert result.username == "jdoe"
    assert result.enabled is False


def test_whoami_falls_back_to_username_hint_when_current_user_endpoints_unavailable(
    monkeypatch,
):
    client = XNATClient(
        base_url="https://example.org",
        username="Ricky_Wong",
        session_token="token",
    )

    def fake_get(path: str, **kwargs):
        raise NetworkError("https://example.org", "connection refused")

    monkeypatch.setattr(client, "get", fake_get)
    monkeypatch.setattr(client, "get_json", MagicMock(side_effect=AssertionError("unused")))

    result = client.whoami()

    assert result.model_dump() == {
        "username": "Ricky_Wong",
        "firstname": "",
        "lastname": "",
        "email": "",
        "enabled": True,
    }


def _redirected_then_refused(sent: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        if request.url.path == "/data/JSESSION":
            return httpx.Response(200, text="FRESH")
        if request.method == "DELETE":
            return httpx.Response(303, headers={"Location": "/data/result"})
        return httpx.Response(401)

    return handler


def test_a_401_after_a_redirect_to_get_does_not_resend_the_delete() -> None:
    # The 303 may mean the DELETE already ran; the 401 refused only the GET.
    sent: list[str] = []
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
        transport=httpx.MockTransport(_redirected_then_refused(sent)),
    )

    with pytest.raises(SessionExpiredError):
        client.delete("/data/experiments/E1")

    assert sent == ["DELETE /data/experiments/E1", "GET /data/result"]


def test_a_401_on_the_delete_itself_still_reauthenticates() -> None:
    sent: list[str] = []
    answers = iter([httpx.Response(401), httpx.Response(200)])

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        if request.url.path == "/data/JSESSION":
            return httpx.Response(200, text="FRESH")
        return next(answers)

    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
        transport=httpx.MockTransport(handler),
    )

    assert client.delete("/data/experiments/E1").status_code == 200
    assert sent == [
        "DELETE /data/experiments/E1",
        "POST /data/JSESSION",
        "DELETE /data/experiments/E1",
    ]


def test_a_stream_redirected_to_get_does_not_resend_after_a_401() -> None:
    sent: list[str] = []
    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
        transport=httpx.MockTransport(_redirected_then_refused(sent)),
    )

    with pytest.raises(SessionExpiredError):
        with client.stream("DELETE", "/data/experiments/E1"):
            pass

    assert sent == ["DELETE /data/experiments/E1", "GET /data/result"]


def test_a_401_after_a_307_still_reauthenticates_and_resends() -> None:
    # A 307 keeps the DELETE, so the 401 refused the DELETE itself.
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        if request.url.path == "/data/JSESSION":
            return httpx.Response(200, text="FRESH")
        if request.url.path == "/data/experiments/E1":
            return httpx.Response(307, headers={"Location": "/data/moved/E1"})
        refused_before = sent.count("DELETE /data/moved/E1") == 1
        return httpx.Response(401 if refused_before else 200)

    client = XNATClient(
        base_url="https://example.org",
        username="user",
        password="pass",
        session_token="old-token",
        auto_reauth=True,
        max_retries=0,
        transport=httpx.MockTransport(handler),
    )

    assert client.delete("/data/experiments/E1").status_code == 200
    assert sent == [
        "DELETE /data/experiments/E1",
        "DELETE /data/moved/E1",
        "POST /data/JSESSION",
        "DELETE /data/experiments/E1",
        "DELETE /data/moved/E1",
    ]
