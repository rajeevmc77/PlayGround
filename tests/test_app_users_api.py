"""The directory users JSON API (/api/users) and the /users page built from it."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httplib2
import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

os.environ.setdefault("SESSION_SECRET", "test-secret")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as directory_app  # noqa: E402

ASHA = {
    "name": "asha Rao",
    "emails": ["asha@aot-technologies.com"],
    "addresses": ["1 Main St, Pune"],
    "photo": "https://photos.example/asha.jpg",
}
BEN = {"name": "Ben Kurian", "emails": ["ben@aot-technologies.com"], "addresses": [], "photo": None}
FAKE_CREDENTIALS = object()


def _forbidden() -> HttpError:
    body = b'{"error": {"code": 403, "message": "Forbidden"}}'
    return HttpError(resp=httplib2.Response({"status": 403}), content=body)


@pytest.fixture
def signed_in_client(monkeypatch):
    calls = []

    def fake_get_directory_users(creds):
        calls.append(creds)
        return True, [BEN, ASHA], "People API", None

    monkeypatch.setattr(directory_app, "get_directory_users", fake_get_directory_users)
    directory_app.app.dependency_overrides[directory_app.session_credentials] = lambda: (
        FAKE_CREDENTIALS
    )
    yield TestClient(directory_app.app), calls
    directory_app.app.dependency_overrides.clear()


@pytest.fixture
def signed_out_client():
    directory_app.app.dependency_overrides[directory_app.session_credentials] = lambda: None
    yield TestClient(directory_app.app)
    directory_app.app.dependency_overrides.clear()


def test_api_users_returns_domain_source_count_and_users_sorted_by_name(signed_in_client):
    client, calls = signed_in_client

    response = client.get("/api/users")

    assert response.status_code == 200
    assert response.json() == {
        "domain": "aot-technologies.com",
        "source": "People API",
        "active_only": False,
        "count": 2,
        "users": [ASHA, BEN],
    }
    assert calls == [FAKE_CREDENTIALS]


def test_api_users_with_empty_directory_is_an_empty_list(signed_in_client, monkeypatch):
    client, _ = signed_in_client
    monkeypatch.setattr(
        directory_app, "get_directory_users", lambda creds: (True, [], "Admin SDK", None)
    )

    body = client.get("/api/users").json()

    assert body["count"] == 0
    assert body["users"] == []
    assert body["source"] == "Admin SDK"


def test_api_users_signed_out_is_401_with_login_url(signed_out_client):
    response = signed_out_client.get("/api/users")

    assert response.status_code == 401
    assert response.json() == {"detail": "Not signed in", "login_url": "/login"}


def test_api_users_when_both_apis_refuse_is_403_with_each_reason(signed_in_client, monkeypatch):
    client, _ = signed_in_client
    monkeypatch.setattr(
        directory_app,
        "get_directory_users",
        lambda creds: (False, [], None, (_forbidden(), RuntimeError("admin down"))),
    )

    response = client.get("/api/users")

    assert response.status_code == 403
    body = response.json()
    assert body["detail"] == "The signed-in account could not list the directory"
    assert body["people_api_error"].startswith("HTTP 403: Forbidden")
    assert body["admin_sdk_error"] == "RuntimeError('admin down')"


def test_users_page_signed_out_redirects_to_login(signed_out_client):
    response = signed_out_client.get("/users", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/login"


def test_users_page_loads_its_rows_from_the_api(signed_in_client):
    client, calls = signed_in_client

    response = client.get("/users")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    assert 'from "/static/users_page.mjs"' in page
    assert "fetch(apiUrl(location.search))" in page
    assert "<th>Photo</th><th>Name</th><th>Email(s)</th><th>Address(es)</th>" in page
    assert calls == []  # the page itself does not call Google; its script calls /api/users


def test_users_page_script_writes_user_text_as_text_not_html(signed_in_client):
    client, _ = signed_in_client

    page = client.get("/users").text

    assert "textContent" in page
    assert "innerHTML" not in page


def test_users_page_helpers_are_served_as_javascript(signed_in_client):
    client, _ = signed_in_client

    response = client.get("/static/users_page.mjs")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    assert "export function rowCells" in response.text


def test_session_credentials_is_none_without_a_session():
    assert directory_app.session_credentials(SimpleNamespace(session={}, headers={})) is None


def test_session_credentials_rebuilds_credentials_from_the_session():
    request = SimpleNamespace(
        session={
            "credentials": {
                "token": "t",
                "refresh_token": "r",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "c",
                "client_secret": "s",
                "scopes": ["openid"],
            }
        },
        headers={},
    )

    creds = directory_app.session_credentials(request)

    assert creds.token == "t"
    assert creds.refresh_token == "r"


def _request(authorization, session=None):
    return SimpleNamespace(session=session or {}, headers={"authorization": authorization})


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_session_credentials_accepts_a_bearer_token(scheme):
    creds = directory_app.session_credentials(_request(f"{scheme} g-token"))

    assert creds.token == "g-token"
    assert creds.refresh_token is None


def test_session_credentials_prefers_the_session_over_a_bearer_token():
    session = {"credentials": {"token": "session-token"}}

    creds = directory_app.session_credentials(_request("Bearer g-token", session))

    assert creds.token == "session-token"


@pytest.mark.parametrize("authorization", ["Basic abc", "Bearer ", "Bearer", "Bearer    ", ""])
def test_session_credentials_ignores_other_schemes_and_empty_bearer(authorization):
    assert directory_app.session_credentials(_request(authorization)) is None


def test_api_users_with_bearer_token_calls_google_with_it(monkeypatch):
    calls = []

    def fake_get_directory_users(creds):
        calls.append(creds)
        return True, [ASHA], "People API", None

    monkeypatch.setattr(directory_app, "get_directory_users", fake_get_directory_users)

    response = TestClient(directory_app.app).get(
        "/api/users", headers={"Authorization": "Bearer g-token"}
    )

    assert response.status_code == 200
    assert [creds.token for creds in calls] == ["g-token"]


ACTIVE_EMAILS = {"asha@aot-technologies.com"}


def test_api_users_active_only_keeps_users_with_an_active_email(signed_in_client, monkeypatch):
    client, _ = signed_in_client
    monkeypatch.setattr(
        directory_app, "fetch_active_emails", lambda creds: (True, ACTIVE_EMAILS, None)
    )

    body = client.get("/api/users?active_only=true").json()

    assert body["active_only"] is True
    assert body["count"] == 1
    assert body["users"] == [ASHA]


def test_api_users_without_flag_lists_everyone_and_skips_the_status_lookup(
    signed_in_client, monkeypatch
):
    client, _ = signed_in_client

    def must_not_be_called(creds):
        raise AssertionError("status lookup is only for active_only")

    monkeypatch.setattr(directory_app, "fetch_active_emails", must_not_be_called)

    body = client.get("/api/users").json()

    assert body["active_only"] is False
    assert body["count"] == 2


def test_api_users_active_only_without_admin_access_is_403_saying_why(
    signed_in_client, monkeypatch
):
    client, _ = signed_in_client
    monkeypatch.setattr(
        directory_app, "fetch_active_emails", lambda creds: (False, set(), _forbidden())
    )

    response = client.get("/api/users?active_only=true")

    assert response.status_code == 403
    body = response.json()
    assert body["detail"] == (
        "Listing only active accounts needs Admin SDK access, "
        "which the signed-in account does not have"
    )
    assert body["admin_sdk_error"].startswith("HTTP 403: Forbidden")


def _fake_admin(pages, calls):
    """An Admin SDK service stand-in: users().list(**kwargs).execute() returns the next page."""

    def list_users(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(execute=lambda: pages[len(calls) - 1])

    return SimpleNamespace(users=lambda: SimpleNamespace(list=list_users))


def test_fetch_active_emails_skips_suspended_and_archived_and_follows_pages(monkeypatch):
    calls = []
    pages = [
        {
            "users": [
                {
                    "primaryEmail": "Asha@aot-technologies.com",
                    "emails": [{"address": "asha.rao@aot-technologies.com"}],
                },
                {"primaryEmail": "gone@aot-technologies.com", "suspended": True},
            ],
            "nextPageToken": "p2",
        },
        {
            "users": [
                {"primaryEmail": "old@aot-technologies.com", "archived": True},
                {"primaryEmail": "ben@aot-technologies.com"},
            ]
        },
    ]
    monkeypatch.setattr(directory_app, "build", lambda *_args, **_kwargs: _fake_admin(pages, calls))

    ok, emails, err = directory_app.fetch_active_emails(FAKE_CREDENTIALS)

    assert ok is True
    assert err is None
    assert emails == {
        "asha@aot-technologies.com",
        "asha.rao@aot-technologies.com",
        "ben@aot-technologies.com",
    }
    assert calls[0]["domain"] == "aot-technologies.com"
    assert calls[1]["pageToken"] == "p2"


def test_fetch_active_emails_reports_a_refused_admin_sdk(monkeypatch):
    class _Refusing:
        def users(self):
            raise _forbidden()

    monkeypatch.setattr(directory_app, "build", lambda *_args, **_kwargs: _Refusing())

    ok, emails, err = directory_app.fetch_active_emails(FAKE_CREDENTIALS)

    assert ok is False
    assert emails == set()
    assert isinstance(err, HttpError)


def test_users_page_offers_the_active_only_switch(signed_in_client):
    client, _ = signed_in_client

    page = client.get("/users").text

    assert '<a id="switch" href="/users?active_only=true">Show only active accounts</a>' in page
    assert "switchLink(location.search)" in page


EXPIRED = {"detail": "Your Google sign-in has expired", "login_url": "/login"}


def _expired(*_args, **_kwargs):
    raise RefreshError("no refresh token")


def test_api_users_expired_sign_in_while_listing_is_401(signed_in_client, monkeypatch):
    client, _ = signed_in_client
    monkeypatch.setattr(directory_app, "get_directory_users", _expired)

    response = client.get("/api/users")

    assert response.status_code == 401
    assert response.json() == EXPIRED


def test_api_users_expired_sign_in_during_the_status_lookup_is_401(signed_in_client, monkeypatch):
    client, _ = signed_in_client
    monkeypatch.setattr(directory_app, "fetch_active_emails", _expired)

    response = client.get("/api/users?active_only=true")

    assert response.status_code == 401
    assert response.json() == EXPIRED


class _ExpiredService:
    """A Google API service whose every request fails to refresh its token."""

    def people(self):
        return self

    def listDirectoryPeople(self, **_kwargs):
        return SimpleNamespace(execute=_expired)


def test_api_users_with_a_rejected_bearer_token_is_401(monkeypatch):
    monkeypatch.setattr(directory_app, "build", lambda *_args, **_kwargs: _ExpiredService())

    response = TestClient(directory_app.app).get(
        "/api/users", headers={"Authorization": "Bearer stale"}
    )

    assert response.status_code == 401
    assert response.json() == EXPIRED
