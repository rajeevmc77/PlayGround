import base64
import json
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest

from directory_mcp.oauth.google import (
    GoogleGrant,
    GoogleOAuth,
    GoogleSignInError,
    GoogleUnreachable,
    is_domain_account,
    load_google_client,
)

REDIRECT = "https://localhost:8443/google/callback"
UNREACHABLE = "Could not reach Google. Try again in a moment."
NOW = 1_000.0


def _id_token(**overrides) -> str:
    claims = {
        "aud": "client-1",
        "email": "asha@aot-technologies.com",
        "email_verified": True,
        "hd": "aot-technologies.com",
        **overrides,
    }
    claims = {name: value for name, value in claims.items() if value is not None}

    def segment(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{segment({'alg': 'none'})}.{segment(claims)}."


def _tokens(**overrides) -> dict:
    return {
        "access_token": "access-secret",
        "refresh_token": "refresh-secret",
        "expires_in": 3600,
        "id_token": _id_token(),
        **overrides,
    }


def _call(handler, action):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            google = GoogleOAuth("client-1", "client-secret", REDIRECT, http, lambda: NOW)
            return await action(google)

    return anyio.run(run)


def _answering(status: int = 200, **response):
    return lambda request: httpx.Response(status, **response)


def _exchange(handler) -> GoogleGrant:
    return _call(handler, lambda google: google.exchange_code("code-secret"))


def _refresh(handler, refresh_token: str | None = "refresh-secret") -> GoogleGrant:
    grant = GoogleGrant("old-access", refresh_token, 5.0, "Asha@x.com", "x.com")
    return _call(handler, lambda google: google.refresh(grant))


def _recording(requests: list, body: dict):
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=body)

    return handler


def _form(request: httpx.Request) -> dict:
    return {name: values[0] for name, values in parse_qs(request.content.decode()).items()}


def test_authorize_url_has_client_scopes_state_and_domain_hint():
    async def build(google):
        return google.authorize_url("state&1")

    url = urlsplit(_call(_answering(), build))

    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://accounts.google.com/o/oauth2/v2/auth"
    )
    assert parse_qs(url.query) == {
        "response_type": ["code"],
        "client_id": ["client-1"],
        "redirect_uri": [REDIRECT],
        "state": ["state&1"],
        "scope": [
            "openid email https://www.googleapis.com/auth/directory.readonly "
            "https://www.googleapis.com/auth/admin.directory.user.readonly"
        ],
        "hd": ["aot-technologies.com"],
        "access_type": ["offline"],
        "prompt": ["consent"],
    }


def test_exchange_code_posts_code_and_returns_grant_with_email():
    requests = []

    grant = _exchange(_recording(requests, _tokens()))

    assert grant == GoogleGrant(
        "access-secret",
        "refresh-secret",
        NOW + 3600,
        "asha@aot-technologies.com",
        "aot-technologies.com",
    )
    [request] = requests
    assert (request.method, str(request.url)) == ("POST", "https://oauth2.googleapis.com/token")
    assert _form(request) == {
        "grant_type": "authorization_code",
        "code": "code-secret",
        "client_id": "client-1",
        "client_secret": "client-secret",
        "redirect_uri": REDIRECT,
    }


def test_exchange_code_without_refresh_token_or_hosted_domain():
    body = _tokens(id_token=_id_token(hd=None))
    del body["refresh_token"]

    grant = _exchange(_answering(json=body))

    assert (grant.refresh_token, grant.hosted_domain) == (None, "")


def test_grant_repr_hides_tokens():
    shown = repr(_exchange(_answering(json=_tokens())))

    assert "access-secret" not in shown
    assert "refresh-secret" not in shown


@pytest.mark.parametrize(
    "id_token",
    [
        None,
        "",
        42,
        "not-a-jwt",
        "a.b.c",
        _id_token(aud="someone-else"),
        _id_token(aud=None),
        _id_token(email=None),
        _id_token(email=""),
        _id_token(email_verified=False),
        _id_token(email_verified="false"),
        _id_token(email_verified=None),
    ],
)
def test_exchange_code_rejects_an_unusable_id_token(id_token):
    with pytest.raises(GoogleSignInError) as caught:
        _exchange(_answering(json=_tokens(id_token=id_token)))

    assert not isinstance(caught.value, GoogleUnreachable)
    quoted = id_token if isinstance(id_token, str) and id_token else "access-secret"
    _assert_no_leak(caught.value, quoted)


@pytest.mark.parametrize(
    "response",
    [
        {"status": 400, "json": {"error": "invalid_grant", "error_description": "body-secret"}},
        {"status": 302},
        {"status": 200, "text": "body-secret"},
        {"status": 200, "json": ["body-secret"]},
        {"status": 200, "json": {"expires_in": 3600}},
        {"status": 200, "json": _tokens(access_token="")},
        {"status": 200, "json": _tokens(expires_in="body-secret")},
    ],
)
@pytest.mark.parametrize("call", [_exchange, _refresh])
def test_google_rejection_or_unusable_answer_raises(call, response):
    with pytest.raises(GoogleSignInError) as caught:
        call(_answering(**response))

    assert not isinstance(caught.value, GoogleUnreachable)
    _assert_no_leak(caught.value, "body-secret", "code-secret", "refresh-secret")


@pytest.mark.parametrize("status", [500, 503])
@pytest.mark.parametrize("call", [_exchange, _refresh])
def test_google_server_error_is_unreachable(call, status):
    with pytest.raises(GoogleUnreachable) as caught:
        call(_answering(status, text="body-secret"))

    assert str(caught.value) == UNREACHABLE
    _assert_no_leak(caught.value, "body-secret")


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
@pytest.mark.parametrize("call", [_exchange, _refresh])
def test_transport_failure_is_unreachable(call, error):
    def handler(request):
        raise error("quoting client-secret", request=request)

    with pytest.raises(GoogleUnreachable) as caught:
        call(handler)

    assert str(caught.value) == UNREACHABLE
    _assert_no_leak(caught.value, "client-secret")


def _assert_no_leak(error: Exception, *secrets: str):
    """No secret in the message of `error` or of anything a traceback would print with it."""
    shown = []
    while error is not None:
        shown.append(str(error))
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    assert not [secret for secret in secrets if secret in " ".join(shown)]


def test_refresh_returns_new_access_token_keeping_refresh_and_email():
    requests = []

    grant = _refresh(_recording(requests, {"access_token": "new-access", "expires_in": 60}))

    assert grant == GoogleGrant("new-access", "refresh-secret", NOW + 60, "Asha@x.com", "x.com")
    assert _form(requests[0]) == {
        "grant_type": "refresh_token",
        "refresh_token": "refresh-secret",
        "client_id": "client-1",
        "client_secret": "client-secret",
    }


def test_refresh_takes_a_rotated_refresh_token():
    body = {"access_token": "new-access", "expires_in": 60, "refresh_token": "rotated"}

    assert _refresh(_answering(json=body)).refresh_token == "rotated"


def test_refresh_without_refresh_token_raises():
    requests = []

    with pytest.raises(GoogleSignInError):
        _refresh(_recording(requests, _tokens()), refresh_token=None)

    assert requests == []


@pytest.mark.parametrize(
    ("email", "hosted_domain", "expected"),
    [
        ("Asha@AOT-Technologies.com", "AOT-technologies.COM", True),
        ("asha@aot-technologies.com", "", False),
        ("a@gmail.com", "aot-technologies.com", False),
        ("a@gmail.com", "", False),
        ("a@aot-technologies.com.evil.io", "aot-technologies.com", False),
        ("a@evil-aot-technologies.com", "aot-technologies.com", False),
        ("asha@aot-technologies.com", "evil.io", False),
    ],
)
def test_is_domain_account(email, hosted_domain, expected):
    grant = GoogleGrant("access", None, 0.0, email, hosted_domain)

    assert is_domain_account(grant) is expected


def test_load_google_client_reads_web_section(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"web": {"client_id": "id-1", "client_secret": "s-1"}}))

    assert load_google_client(path) == ("id-1", "s-1")


def test_load_google_client_rejects_a_desktop_client(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"installed": {"client_id": "id-1", "client_secret": "s-1"}}))

    with pytest.raises(KeyError):
        load_google_client(path)
