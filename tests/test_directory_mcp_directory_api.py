import traceback

import anyio
import httpx
import pytest

from directory_mcp.directory_api import (
    AppUnreachable,
    DirectoryApi,
    DirectoryRefused,
    GoogleSignInExpired,
)

BASE = "http://localhost:8000"
TOKEN = "google-secret-token"
UNREACHABLE = f"The web app is not reachable at {BASE}. Start it with: source start.sh"
EXPIRED = (
    "Your Google sign-in has expired or was revoked. "
    "Reconnect aot-directory from Claude's /mcp menu."
)


def fetch_users(handler, active_only=False, base_url=BASE):
    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await DirectoryApi(base_url, client).users(TOKEN, active_only)

    return anyio.run(call)


def answering(status, **response):
    return lambda request: httpx.Response(status, **response)


def failing(error_type, message="boom"):
    def handler(request):
        raise error_type(message, request=request)

    return handler


def sent_request(**options):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    fetch_users(handler, **options)
    return seen[0]


def test_sends_bearer_token_and_no_flag_by_default():
    request = sent_request()

    assert request.method == "GET"
    assert str(request.url) == f"{BASE}/api/users"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_passes_active_only_true():
    request = sent_request(active_only=True)

    assert str(request.url) == f"{BASE}/api/users?active_only=true"


def test_trailing_slash_on_base_url_does_not_double_up():
    request = sent_request(base_url=f"{BASE}/")

    assert str(request.url) == f"{BASE}/api/users"


def test_returns_body_on_200():
    body = {"count": 1, "users": [{"name": "Ann"}]}

    assert fetch_users(answering(200, json=body)) == body


def test_401_is_google_sign_in_expired():
    body = {"detail": "Your Google sign-in has expired", "login_url": "/login"}

    with pytest.raises(GoogleSignInExpired) as raised:
        fetch_users(answering(401, json=body))

    assert str(raised.value) == EXPIRED


def test_google_sign_in_expired_needs_no_arguments():
    assert str(GoogleSignInExpired()) == EXPIRED


@pytest.mark.parametrize(
    ("reasons", "suffix"),
    [
        ({}, ""),
        ({"people_api_error": "no people"}, " (no people)"),
        ({"admin_sdk_error": "no admin"}, " (no admin)"),
        ({"admin_sdk_error": "no admin", "people_api_error": "no people"},
         " (no people) (no admin)"),
    ],
)  # fmt: skip
def test_403_carries_detail_and_each_reason(reasons, suffix):
    body = {"detail": "Could not list", **reasons}

    with pytest.raises(DirectoryRefused) as raised:
        fetch_users(answering(403, json=body))

    assert str(raised.value) == f"The directory refused the request: Could not list{suffix}"


@pytest.mark.parametrize(
    "error_type",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError],
)
def test_connection_error_is_app_unreachable(error_type):
    with pytest.raises(AppUnreachable) as raised:
        fetch_users(failing(error_type))

    assert str(raised.value) == UNREACHABLE


def test_transport_error_quoting_the_token_stays_out_of_the_traceback():
    handler = failing(httpx.LocalProtocolError, f"Illegal header value b'Bearer {TOKEN}'")

    with pytest.raises(AppUnreachable) as raised:
        fetch_users(handler)

    assert TOKEN not in "".join(traceback.format_exception(raised.value))


@pytest.mark.parametrize("status", [302, 404, 500])
def test_other_status_is_refused_with_status(status):
    with pytest.raises(DirectoryRefused) as raised:
        fetch_users(answering(status, text="nope"))

    assert str(raised.value) == f"The directory answered HTTP {status}"


@pytest.mark.parametrize("status", [200, 403])
@pytest.mark.parametrize("content", [b"", b"<html>proxy page</html>", b"\xff\xfe\x00", b"[1]"])
def test_body_that_is_not_a_json_object_is_refused_with_status(status, content):
    with pytest.raises(DirectoryRefused) as raised:
        fetch_users(answering(status, content=content))

    assert str(raised.value) == f"The directory answered HTTP {status}"
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


def test_403_without_a_detail_is_refused_with_status():
    with pytest.raises(DirectoryRefused) as raised:
        fetch_users(answering(403, json={"message": "blocked"}))

    assert str(raised.value) == "The directory answered HTTP 403"
