from dataclasses import replace
from functools import partial
from urllib.parse import parse_qs, urlsplit

import anyio
import pytest
from mcp.server.auth.provider import AuthorizationParams, RegistrationError, TokenError
from mcp.shared.auth import OAuthClientInformationFull

from directory_mcp.oauth.google import GoogleGrant, GoogleSignInError, GoogleUnreachable
from directory_mcp.oauth.provider import DirectoryOAuthProvider

NOW = 1_000_000.0
DAY = 24 * 3600
EMAIL = "asha@aot-technologies.com"
CALLBACK = "http://localhost:5555/callback"
RESOURCE = "https://localhost:8443/mcp"
GOOGLE = "https://google.test/auth?state="


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeGoogle:
    """Answers every call with `grant` / `refreshed`, or raises `failure` when one is set."""

    def __init__(self):
        self.grant = GoogleGrant(
            "google-access", "google-refresh", NOW + 3600, EMAIL, "aot-technologies.com"
        )
        self.refreshed = replace(self.grant, access_token="google-access-2", expires_at=NOW + 7200)
        self.failure: Exception | None = None
        self.refresh_calls = 0
        self.while_refreshing = None

    def authorize_url(self, state: str) -> str:
        return GOOGLE + state

    async def exchange_code(self, code: str) -> GoogleGrant:
        if self.failure:
            raise self.failure
        return self.grant

    async def refresh(self, grant: GoogleGrant) -> GoogleGrant:
        self.refresh_calls += 1
        if self.while_refreshing:
            await self.while_refreshing()
        if self.failure:
            raise self.failure
        return self.refreshed


class Flow:
    """A client going through the provider the way the SDK's endpoints drive it."""

    def __init__(self):
        self.clock = Clock()
        self.google = FakeGoogle()
        self.provider = DirectoryOAuthProvider(self.google, self.clock)
        self.client = _client()

    async def start(self, state: str | None = "client-state", scopes=None) -> str:
        """Starts a sign-in; returns the state sent to Google."""
        params = AuthorizationParams(
            state=state,
            scopes=scopes,
            code_challenge="challenge",
            redirect_uri=CALLBACK,
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE,
        )
        return (await self.provider.authorize(self.client, params)).removeprefix(GOOGLE)

    async def callback(self, state: str, code: str | None = "g", error: str | None = None) -> dict:
        """The query the browser carries back to the client."""
        url = await self.provider.complete_google_sign_in(state, code, error)
        assert url.startswith(CALLBACK + "?")
        return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}

    async def code(self) -> str:
        return (await self.callback(await self.start()))["code"]

    async def load_code(self, code: str):
        return await self.provider.load_authorization_code(self.client, code)

    async def sign_in(self):
        loaded = await self.load_code(await self.code())
        return await self.provider.exchange_authorization_code(self.client, loaded)

    async def load_refresh(self, token: str):
        return await self.provider.load_refresh_token(self.client, token)

    async def rotate(self, tokens):
        loaded = await self.load_refresh(tokens.refresh_token)
        return await self.provider.exchange_refresh_token(self.client, loaded, loaded.scopes)


def _client(client_id: str = "client-1", redirect_uris=(CALLBACK,), **fields):
    return OAuthClientInformationFull(
        client_id=client_id, redirect_uris=list(redirect_uris), **fields
    )


def _run(scenario):
    return anyio.run(partial(scenario, Flow()))


# --- registration


def test_register_without_scope_gets_directory_read():
    async def scenario(flow):
        await flow.provider.register_client(flow.client)
        assert (await flow.provider.get_client("client-1")).scope == "directory.read"
        assert await flow.provider.get_client("nobody") is None

    _run(scenario)


def test_register_keeps_the_scope_a_client_asked_for():
    async def scenario(flow):
        await flow.provider.register_client(_client(scope="directory.read other"))
        assert (await flow.provider.get_client("client-1")).scope == "directory.read other"

    _run(scenario)


@pytest.mark.parametrize(
    "uri",
    [
        "http://localhost:5555/callback",
        "https://localhost/callback",
        "http://127.0.0.1:1/cb",
        "http://[::1]:3/cb",
    ],
)
def test_register_accepts_loopback_redirects(uri):
    async def scenario(flow):
        await flow.provider.register_client(_client(redirect_uris=[uri]))
        assert await flow.provider.get_client("client-1")

    _run(scenario)


@pytest.mark.parametrize(
    "uris",
    [
        [],
        ["https://evil.io/cb"],
        ["http://localhost.evil.io/cb"],
        ["http://localhost./cb"],
        ["http://localhost@evil.io/cb"],
        ["http://localhost:80@evil.io/cb"],
        ["http://evil.io\\@localhost/cb"],
        ["http://127.0.0.2/cb"],
        ["cursor://localhost/cb"],
        ["javascript:alert(1)"],
        [CALLBACK, "https://evil.io/cb"],
    ],
)
def test_register_refuses_any_redirect_off_this_machine(uris):
    async def scenario(flow):
        with pytest.raises(RegistrationError) as refused:
            await flow.provider.register_client(_client(redirect_uris=uris))
        assert refused.value.error == "invalid_redirect_uri"
        assert refused.value.error_description
        assert await flow.provider.get_client("client-1") is None

    _run(scenario)


# --- Google sign-in


def test_authorize_redirects_to_google_with_a_fresh_state():
    async def scenario(flow):
        first, second = await flow.start(), await flow.start()
        assert first != second
        assert "client-state" not in (first, second)
        assert min(len(first), len(second)) >= 43

    _run(scenario)


def test_callback_issues_code_and_returns_client_redirect_with_state():
    async def scenario(flow):
        answer = await flow.callback(await flow.start())
        assert answer.keys() == {"code", "state"}
        assert answer["state"] == "client-state"
        loaded = await flow.load_code(answer["code"])
        assert loaded.code_challenge == "challenge"
        assert str(loaded.redirect_uri) == CALLBACK
        assert loaded.redirect_uri_provided_explicitly
        assert (loaded.client_id, loaded.scopes) == ("client-1", ["directory.read"])
        assert (loaded.resource, loaded.subject) == (RESOURCE, EMAIL)

    _run(scenario)


def test_callback_sends_no_state_when_the_client_sent_none():
    async def scenario(flow):
        assert (await flow.callback(await flow.start(state=None))).keys() == {"code"}

    _run(scenario)


def test_callback_unknown_state_is_none():
    async def scenario(flow):
        assert await flow.provider.complete_google_sign_in("made-up", "g", None) is None

    _run(scenario)


def test_callback_after_600s_is_none():
    async def scenario(flow):
        in_time, late = await flow.start(), await flow.start()
        flow.clock.now = NOW + 599
        assert "code" in await flow.callback(in_time)
        flow.clock.now = NOW + 600
        assert await flow.provider.complete_google_sign_in(late, "g", None) is None

    _run(scenario)


def test_callback_google_error_redirects_access_denied():
    async def scenario(flow):
        answer = await flow.callback(await flow.start(), code=None, error="access_denied")
        assert answer == {"error": "access_denied", "state": "client-state"}

    _run(scenario)


def test_callback_google_error_wins_over_a_code():
    async def scenario(flow):
        answer = await flow.callback(await flow.start(), code="g", error="server_error")
        assert answer == {"error": "access_denied", "state": "client-state"}

    _run(scenario)


@pytest.mark.parametrize("code", [None, ""])
def test_callback_without_a_code_redirects_access_denied(code):
    async def scenario(flow):
        answer = await flow.callback(await flow.start(), code=code)
        assert answer == {"error": "access_denied", "state": "client-state"}

    _run(scenario)


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (GoogleSignInError("refused"), "access_denied"),
        (GoogleUnreachable(), "temporarily_unavailable"),
    ],
)
def test_callback_failed_exchange_tells_the_client_why(failure, error):
    async def scenario(flow):
        flow.google.failure = failure
        answer = await flow.callback(await flow.start())
        assert answer == {"error": error, "state": "client-state"}

    _run(scenario)


@pytest.mark.parametrize(
    "outsider", [{"email": "asha@gmail.com"}, {"hosted_domain": ""}, {"hosted_domain": "evil.io"}]
)
def test_callback_outside_domain_redirects_access_denied(outsider):
    async def scenario(flow):
        flow.google.grant = replace(flow.google.grant, **outsider)
        answer = await flow.callback(await flow.start())
        assert answer == {"error": "access_denied", "state": "client-state"}

    _run(scenario)


@pytest.mark.parametrize("failure", [None, GoogleUnreachable()])
def test_a_pending_sign_in_is_single_use_even_when_it_fails(failure):
    async def scenario(flow):
        state = await flow.start()
        flow.google.failure = failure
        await flow.callback(state)
        flow.google.failure = None
        assert await flow.provider.complete_google_sign_in(state, "g", None) is None

    _run(scenario)


# --- code exchange


def test_code_exchange_returns_tokens_and_code_is_single_use():
    async def scenario(flow):
        code = await flow.code()
        loaded = await flow.load_code(code)
        tokens = await flow.provider.exchange_authorization_code(flow.client, loaded)
        assert (tokens.expires_in, tokens.scope) == (3600, "directory.read")
        assert len({code, tokens.access_token, tokens.refresh_token}) == 3
        assert "google" not in tokens.model_dump_json()

        access = await flow.provider.load_access_token(tokens.access_token)
        assert (access.client_id, access.scopes) == ("client-1", ["directory.read"])
        assert (access.resource, access.subject) == (RESOURCE, EMAIL)
        refresh = await flow.load_refresh(tokens.refresh_token)
        assert (refresh.client_id, refresh.scopes) == ("client-1", ["directory.read"])
        assert (refresh.resource, refresh.subject) == (RESOURCE, EMAIL)

        assert await flow.load_code(code) is None
        with pytest.raises(TokenError) as reused:
            await flow.provider.exchange_authorization_code(flow.client, loaded)
        assert reused.value.error == "invalid_grant"

    _run(scenario)


def test_code_expires_after_300s():
    async def scenario(flow):
        code = await flow.code()
        flow.clock.now = NOW + 299
        loaded = await flow.load_code(code)
        assert loaded.expires_at == NOW + 300
        flow.clock.now = NOW + 300
        assert await flow.load_code(code) is None
        with pytest.raises(TokenError):
            await flow.provider.exchange_authorization_code(flow.client, loaded)

    _run(scenario)


def test_code_from_another_client_is_not_loaded():
    async def scenario(flow):
        code = await flow.code()
        other = _client("client-2")
        assert await flow.provider.load_authorization_code(other, code) is None
        loaded = await flow.load_code(code)
        with pytest.raises(TokenError):
            await flow.provider.exchange_authorization_code(other, loaded)
        assert await flow.load_code(code), "another client's attempt must not use the code up"

    _run(scenario)


# --- access and refresh tokens


def test_access_token_expires_after_3600s():
    async def scenario(flow):
        tokens = await flow.sign_in()
        flow.clock.now = NOW + 3599
        access = await flow.provider.load_access_token(tokens.access_token)
        assert access.expires_at == NOW + 3600
        flow.clock.now = NOW + 3600
        assert await flow.provider.load_access_token(tokens.access_token) is None
        assert await flow.provider.load_access_token("made-up") is None

    _run(scenario)


def test_refresh_token_lasts_30_days():
    async def scenario(flow):
        tokens = await flow.sign_in()
        flow.clock.now = NOW + 30 * DAY - 1
        loaded = await flow.load_refresh(tokens.refresh_token)
        assert loaded.expires_at == NOW + 30 * DAY
        flow.clock.now = NOW + 30 * DAY
        assert await flow.load_refresh(tokens.refresh_token) is None
        with pytest.raises(TokenError):
            await flow.provider.exchange_refresh_token(flow.client, loaded, loaded.scopes)

    _run(scenario)


def test_refresh_token_from_another_client_is_not_loaded():
    async def scenario(flow):
        tokens = await flow.sign_in()
        other = _client("client-2")
        assert await flow.provider.load_refresh_token(other, tokens.refresh_token) is None

    _run(scenario)


def test_refresh_rotates_tokens_and_old_refresh_token_dies():
    async def scenario(flow):
        old = await flow.sign_in()
        loaded = await flow.load_refresh(old.refresh_token)
        flow.clock.now = NOW + 100
        new = await flow.provider.exchange_refresh_token(flow.client, loaded, loaded.scopes)

        assert not {new.access_token, new.refresh_token} & {old.access_token, old.refresh_token}
        assert await flow.load_refresh(old.refresh_token) is None
        assert await flow.provider.load_access_token(old.access_token) is None
        with pytest.raises(TokenError) as reused:
            await flow.provider.exchange_refresh_token(flow.client, loaded, loaded.scopes)
        assert reused.value.error == "invalid_grant"

        access = await flow.provider.load_access_token(new.access_token)
        assert access.expires_at == NOW + 3700
        assert (access.resource, access.subject) == (RESOURCE, EMAIL)
        refresh = await flow.load_refresh(new.refresh_token)
        assert refresh.expires_at == NOW + 100 + 30 * DAY
        assert (refresh.resource, refresh.subject) == (RESOURCE, EMAIL)
        assert await flow.provider.google_access_token(new.access_token) == "google-access"

    _run(scenario)


def test_another_client_cannot_exchange_a_refresh_token():
    async def scenario(flow):
        tokens = await flow.sign_in()
        loaded = await flow.load_refresh(tokens.refresh_token)
        with pytest.raises(TokenError) as refused:
            await flow.provider.exchange_refresh_token(_client("client-2"), loaded, loaded.scopes)
        assert refused.value.error == "invalid_grant"
        assert await flow.load_refresh(tokens.refresh_token), "the attempt must not use it up"
        assert await flow.provider.load_access_token(tokens.access_token)

    _run(scenario)


def test_refresh_with_fewer_scopes_narrows_only_the_access_token():
    """RFC 6749 6: the new refresh token keeps the scopes the user granted."""

    async def scenario(flow):
        granted = ["directory.read", "other"]
        code = (await flow.callback(await flow.start(scopes=granted)))["code"]
        tokens = await flow.provider.exchange_authorization_code(
            flow.client, await flow.load_code(code)
        )
        loaded = await flow.load_refresh(tokens.refresh_token)
        narrowed = await flow.provider.exchange_refresh_token(
            flow.client, loaded, ["directory.read"]
        )
        assert narrowed.scope == "directory.read"
        access = await flow.provider.load_access_token(narrowed.access_token)
        assert access.scopes == ["directory.read"]
        assert (await flow.load_refresh(narrowed.refresh_token)).scopes == granted

    _run(scenario)


@pytest.mark.parametrize("revoked", ["access", "refresh"])
def test_revoking_after_a_rotation_kills_the_new_tokens(revoked):
    async def scenario(flow):
        new = await flow.rotate(await flow.sign_in())
        access = await flow.provider.load_access_token(new.access_token)
        refresh = await flow.load_refresh(new.refresh_token)
        await flow.provider.revoke_token(access if revoked == "access" else refresh)
        assert await flow.provider.load_access_token(new.access_token) is None
        assert await flow.load_refresh(new.refresh_token) is None
        with pytest.raises(GoogleSignInError):
            await flow.provider.google_access_token(new.access_token)

    _run(scenario)


@pytest.mark.parametrize("revoked", ["access", "refresh"])
def test_revoking_either_token_kills_both(revoked):
    async def scenario(flow):
        tokens = await flow.sign_in()
        access = await flow.provider.load_access_token(tokens.access_token)
        refresh = await flow.load_refresh(tokens.refresh_token)
        token = access if revoked == "access" else refresh
        await flow.provider.revoke_token(token)
        assert await flow.provider.load_access_token(tokens.access_token) is None
        assert await flow.load_refresh(tokens.refresh_token) is None
        await flow.provider.revoke_token(token)  # already revoked: nothing to do

    _run(scenario)


def test_revoking_one_sign_in_leaves_another_alone():
    async def scenario(flow):
        first, second = await flow.sign_in(), await flow.sign_in()
        await flow.provider.revoke_token(await flow.provider.load_access_token(first.access_token))
        assert await flow.provider.load_access_token(second.access_token)

    _run(scenario)


# --- the Google token behind an access token


def test_google_access_token_refreshes_near_expiry():
    async def scenario(flow):
        flow.google.grant = replace(flow.google.grant, expires_at=NOW + 1000)
        token = (await flow.sign_in()).access_token
        flow.clock.now = NOW + 939
        assert await flow.provider.google_access_token(token) == "google-access"
        assert flow.google.refresh_calls == 0
        flow.clock.now = NOW + 940
        assert await flow.provider.google_access_token(token) == "google-access-2"
        assert await flow.provider.google_access_token(token) == "google-access-2"
        assert flow.google.refresh_calls == 1

    _run(scenario)


@pytest.mark.parametrize("failure", [GoogleSignInError("refused"), GoogleUnreachable()])
def test_google_access_token_refresh_failure_raises(failure):
    async def scenario(flow):
        flow.google.grant = replace(flow.google.grant, expires_at=NOW)
        token = (await flow.sign_in()).access_token
        flow.google.failure = failure
        with pytest.raises(type(failure)) as raised:
            await flow.provider.google_access_token(token)
        assert raised.value is failure
        flow.google.failure = None
        assert await flow.provider.google_access_token(token) == "google-access-2"

    _run(scenario)


def test_google_access_token_for_a_dead_token_raises():
    async def scenario(flow):
        revoked, expired = await flow.sign_in(), await flow.sign_in()
        await flow.provider.revoke_token(
            await flow.provider.load_access_token(revoked.access_token)
        )
        flow.clock.now = NOW + 3600
        for token in ("made-up", revoked.access_token, expired.access_token):
            with pytest.raises(GoogleSignInError) as raised:
                await flow.provider.google_access_token(token)
            assert token not in str(raised.value)
        assert flow.google.refresh_calls == 0

    _run(scenario)


def test_a_sign_in_revoked_during_a_google_refresh_stays_dead():
    async def scenario(flow):
        flow.google.grant = replace(flow.google.grant, expires_at=NOW)
        tokens = await flow.sign_in()
        access = await flow.provider.load_access_token(tokens.access_token)
        flow.google.while_refreshing = partial(flow.provider.revoke_token, access)
        with pytest.raises(GoogleSignInError):
            await flow.provider.google_access_token(tokens.access_token)
        assert await flow.provider.load_access_token(tokens.access_token) is None
        assert await flow.load_refresh(tokens.refresh_token) is None

    _run(scenario)


def test_tokens_rotated_during_a_google_refresh_get_the_refreshed_grant():
    async def scenario(flow):
        flow.google.grant = replace(flow.google.grant, expires_at=NOW)
        old = await flow.sign_in()
        rotated = []

        async def rotate():
            rotated.append(await flow.rotate(old))

        flow.google.while_refreshing = rotate
        assert await flow.provider.google_access_token(old.access_token) == "google-access-2"
        new_token = rotated[0].access_token
        assert await flow.provider.google_access_token(new_token) == "google-access-2"
        assert flow.google.refresh_calls == 1

    _run(scenario)


# --- memory and secrecy


def test_expired_entries_are_purged_as_new_ones_are_made():
    """Turning the clock back shows what is really gone, not merely expired."""

    async def scenario(flow):
        state, code, tokens = await flow.start(), await flow.code(), await flow.sign_in()
        flow.clock.now = NOW + 31 * DAY
        await flow.sign_in()
        flow.clock.now = NOW
        assert await flow.provider.complete_google_sign_in(state, "g", None) is None
        assert await flow.load_code(code) is None
        assert await flow.provider.load_access_token(tokens.access_token) is None
        assert await flow.load_refresh(tokens.refresh_token) is None

    _run(scenario)


def test_purging_keeps_what_has_not_expired():
    async def scenario(flow):
        tokens = await flow.sign_in()
        flow.clock.now = NOW + 3600  # the access token is over, its refresh token is not
        state, code = await flow.start(), await flow.code()
        await flow.sign_in()
        assert await flow.load_refresh(tokens.refresh_token)
        assert await flow.load_code(code)
        assert "code" in await flow.callback(state)

    _run(scenario)


def test_reprs_hold_no_secret():
    """Our own classes only: the SDK's models print their fields."""

    async def scenario(flow):
        await flow.provider.register_client(_client(client_secret="client-secret"))
        state, code, tokens = await flow.start(), await flow.code(), await flow.sign_in()
        parts = [flow.provider, *vars(flow.provider).values()]
        stores = [s for part in parts for s in getattr(part, "__dict__", {}).values()]
        entries = [entry for s in stores if isinstance(s, dict) for entry in s.values()]
        records = [e for e in entries if not isinstance(e, OAuthClientInformationFull)]
        assert len(records) == 4  # pending sign-in, code, and the session under both its tokens
        shown = repr(flow.provider) + repr(vars(flow.provider)["_sessions"]) + repr(records)
        issued = (state, code, tokens.access_token, tokens.refresh_token)
        for secret in (*issued, "client-state", "google-access", "google-refresh", "client-secret"):
            assert secret not in shown

    _run(scenario)


def test_identity_assertion_is_not_offered():
    async def scenario(flow):
        with pytest.raises(NotImplementedError):
            await flow.provider.exchange_identity_assertion(flow.client, None)

    _run(scenario)
