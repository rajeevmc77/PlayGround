import base64
import hashlib
import json
import logging
import re
import warnings
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError

from directory_mcp.directory_api import DirectoryApi
from directory_mcp.oauth.google import GoogleOAuth, GoogleSignInError, GoogleUnreachable
from directory_mcp.oauth.provider import DirectoryOAuthProvider
from directory_mcp.server import build_app, build_server

PUBLIC_URL = "https://localhost:8443"
APP_URL = "http://localhost:8000"
CLIENT_REDIRECT = "http://localhost:5555/callback"
AUTH_SERVER_METADATA = "/.well-known/oauth-authorization-server"
RESOURCE_METADATA = "/.well-known/oauth-protected-resource/mcp"
VERIFIER = "v" * 64
GOOGLE_TOKEN = "google-access-secret"
GOOGLE_SECRETS = (GOOGLE_TOKEN, "google-refresh-secret", "google-client-secret", "google-code")
EXPIRED = (
    "Your Google sign-in has expired or was revoked. "
    "Reconnect aot-directory from Claude's /mcp menu."
)
UNKNOWN_SIGN_IN = "Unknown or expired sign-in. Start again from Claude."
ASHA = {"name": "Asha Rao", "emails": ["asha@aot-technologies.com"], "addresses": ["Victoria"]}
BEN = {"name": "Ben Lee", "emails": ["ben@aot-technologies.com"], "addresses": ["Halifax"]}
ANSWER = {
    "domain": "aot-technologies.com",
    "source": "people",
    "active_only": False,
    "count": 2,
    "users": [ASHA, BEN],
}


class App:
    """The web app's GET /api/users: records what it was asked and gives `answer`."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(200, json=ANSWER)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)


def _google_token_endpoint(request: httpx.Request) -> httpx.Response:
    claims = {
        "aud": "google-client",
        "email": ASHA["emails"][0],
        "email_verified": True,
        "hd": "aot-technologies.com",
    }
    parts = (json.dumps({"alg": "RS256"}), json.dumps(claims), "signature")
    id_token = ".".join(base64.urlsafe_b64encode(part.encode()).decode() for part in parts)
    answer = {
        "access_token": GOOGLE_TOKEN,
        "refresh_token": "google-refresh-secret",
        "expires_in": 3600,
        "id_token": id_token,
    }
    return httpx.Response(200, json=answer)


def _server(app: App, provider_type=DirectoryOAuthProvider):
    google = GoogleOAuth(
        "google-client",
        "google-client-secret",
        f"{PUBLIC_URL}/oauth/google/callback",
        httpx.AsyncClient(transport=httpx.MockTransport(_google_token_endpoint)),
    )
    directory = DirectoryApi(APP_URL, httpx.AsyncClient(transport=httpx.MockTransport(app)))
    return build_server(provider_type(google), directory, PUBLIC_URL)


class Claude:
    """An MCP client talking to the server over HTTP; keeps every response it receives."""

    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.responses: list[httpx.Response] = []
        self.session: dict[str, str] = {}
        self.client_id = ""

    async def send(self, method: str, url: str, **options) -> httpx.Response:
        response = await self.http.request(method, url, **options)
        self.responses.append(response)
        return response

    async def register(self, redirect_uri: str = CLIENT_REDIRECT) -> httpx.Response:
        metadata = {"redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none"}
        response = await self.send("POST", "/register", json=metadata)
        self.client_id = response.json().get("client_id", "")
        return response

    async def authorize(self) -> httpx.Response:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": CLIENT_REDIRECT,
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": "claude-state",
            "resource": f"{PUBLIC_URL}/mcp",
        }
        return await self.send("GET", "/authorize", params=query)

    async def google_callback(self, google_state: str) -> httpx.Response:
        query = {"state": google_state, "code": "google-code"}
        return await self.send("GET", "/oauth/google/callback", params=query)

    async def exchange(self, **form: str) -> httpx.Response:
        return await self.send("POST", "/token", data={"client_id": self.client_id, **form})

    async def exchange_code(self, code: str) -> httpx.Response:
        return await self.exchange(
            grant_type="authorization_code",
            code=code,
            redirect_uri=CLIENT_REDIRECT,
            code_verifier=VERIFIER,
        )

    async def sign_in_code(self) -> str:
        await self.register()
        google_url = (await self.authorize()).headers["location"]
        back = await self.google_callback(_query(google_url)["state"])
        return _query(back.headers["location"])["code"]

    async def rpc(self, token: str, method: str, params: dict, **headers: str) -> httpx.Response:
        return await self.send(
            "POST",
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                **self.session,
                **headers,
            },
        )

    async def initialize(self, token: str) -> dict:
        params = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "claude", "version": "1"},
        }
        response = await self.rpc(token, "initialize", params)
        self.session = {"mcp-session-id": response.headers["mcp-session-id"]}
        await self.send(
            "POST",
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
                **self.session,
            },
        )
        return _rpc_result(response)

    async def call_tool(self, token: str, name: str, **arguments) -> dict:
        params = {"name": name, "arguments": arguments}
        return _rpc_result(await self.rpc(token, "tools/call", params))


def _query(url: str) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}


def _rpc_result(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    data = [line[5:] for line in response.text.splitlines() if line.startswith("data:")]
    return json.loads(next(line for line in data if line.strip()))["result"]


@asynccontextmanager
async def _connected(app: App):
    asgi_app = build_app(_server(app), PUBLIC_URL)
    transport = httpx.ASGITransport(asgi_app)
    async with asgi_app.router.lifespan_context(asgi_app):
        async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
            yield Claude(http)


def _run(scenario, app: App | None = None):
    async def connected():
        async with _connected(app or App()) as claude:
            return await scenario(claude)

    return anyio.run(connected)


def _get(path: str, **options) -> httpx.Response:
    return _run(lambda claude: claude.send("GET", path, **options))


# --- discovery


def test_protected_resource_metadata_names_this_server():
    response = _get(RESOURCE_METADATA)

    assert response.status_code == 200
    metadata = response.json()
    assert metadata["resource"] == f"{PUBLIC_URL}/mcp"
    assert metadata["authorization_servers"] == [PUBLIC_URL]
    assert metadata["scopes_supported"] == ["directory.read"]


def test_authorization_server_metadata_offers_registration_pkce_and_revocation():
    response = _get(AUTH_SERVER_METADATA)

    assert response.status_code == 200
    metadata = response.json()
    assert metadata["issuer"] == PUBLIC_URL
    assert metadata["authorization_endpoint"] == f"{PUBLIC_URL}/authorize"
    assert metadata["token_endpoint"] == f"{PUBLIC_URL}/token"
    assert metadata["registration_endpoint"] == f"{PUBLIC_URL}/register"
    assert metadata["revocation_endpoint"] == f"{PUBLIC_URL}/revoke"
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["scopes_supported"] == ["directory.read"]


def test_mcp_without_token_is_401_pointing_at_metadata():
    response = _run(lambda claude: claude.send("POST", "/mcp", json={}))

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert f'resource_metadata="{PUBLIC_URL}{RESOURCE_METADATA}"' in challenge


def test_building_the_server_warns_about_nothing():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        server = _server(App())
        build_app(server, PUBLIC_URL)

    assert server.name == "aot-directory"


# --- sign-in


def test_full_sign_in_then_tool_call(caplog):
    caplog.set_level(logging.INFO)
    app = App()

    async def scenario(claude):
        registered = await claude.register()
        assert registered.status_code == 201

        to_google = await claude.authorize()
        assert to_google.status_code == 302
        google_url = to_google.headers["location"]
        assert google_url.startswith("https://accounts.google.com/")
        assert _query(google_url)["redirect_uri"] == f"{PUBLIC_URL}/oauth/google/callback"

        back = await claude.google_callback(_query(google_url)["state"])
        assert back.status_code == 302
        assert back.headers["cache-control"] == "no-store"
        assert back.headers["location"].startswith(f"{CLIENT_REDIRECT}?")
        answer = _query(back.headers["location"])
        assert answer["state"] == "claude-state"

        tokens = (await claude.exchange_code(answer["code"])).json()
        token = tokens["access_token"]
        assert (await claude.initialize(token))["serverInfo"]["name"] == "aot-directory"
        result = await claude.call_tool(token, "list_directory_users", active_only=True)
        assert result["structuredContent"]["users"] == [ASHA, BEN]
        assert not result.get("isError")

        reused = await claude.exchange_code(answer["code"])
        assert (reused.status_code, reused.json()["error"]) == (400, "invalid_grant")

        await claude.send("POST", "/revoke", data={"client_id": claude.client_id, "token": token})
        assert (await claude.rpc(token, "tools/list", {})).status_code == 401
        return claude.responses, tokens

    responses, tokens = _run(scenario, app)

    assert [request.headers["authorization"] for request in app.requests] == [
        f"Bearer {GOOGLE_TOKEN}"
    ]
    assert app.requests[0].url.params["active_only"] == "true"
    received = "".join(f"{response.headers} {response.text}" for response in responses)
    assert not [secret for secret in GOOGLE_SECRETS if secret in received]
    own_secrets = (tokens["access_token"], tokens["refresh_token"])
    # httpx logs the URLs this test itself requests as the browser, Google's code among them.
    logged = "".join(r.getMessage() for r in caplog.records if r.name != "httpx")
    assert not [secret for secret in (*GOOGLE_SECRETS, *own_secrets) if secret in logged]


def test_a_refreshed_token_keeps_working_in_the_same_mcp_session():
    async def scenario(claude):
        tokens = (await claude.exchange_code(await claude.sign_in_code())).json()
        await claude.initialize(tokens["access_token"])
        renewed = await claude.exchange(
            grant_type="refresh_token", refresh_token=tokens["refresh_token"]
        )
        return await claude.call_tool(renewed.json()["access_token"], "list_directory_users")

    result = _run(scenario)

    assert not result.get("isError")
    assert result["structuredContent"]["count"] == 2


@pytest.mark.parametrize("query", [{}, {"state": "forged-state", "code": "forged-code"}])
def test_callback_unknown_state_is_400(query):
    response = _get("/oauth/google/callback", params=query)

    assert response.status_code == 400
    assert response.text == UNKNOWN_SIGN_IN
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "no-store"


def test_callback_passes_a_refusal_by_google_back_to_claude():
    async def scenario(claude):
        await claude.register()
        google_url = (await claude.authorize()).headers["location"]
        query = {"state": _query(google_url)["state"], "error": "access_denied"}
        return await claude.send("GET", "/oauth/google/callback", params=query)

    response = _run(scenario)

    assert response.status_code == 302
    assert _query(response.headers["location"]) == {
        "error": "access_denied",
        "state": "claude-state",
    }


def test_registering_a_foreign_redirect_uri_is_refused():
    response = _run(lambda claude: claude.register("https://evil.example/callback"))

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


# --- host and origin checks


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Host": "localhost:8443"}, 200),
        ({"Origin": PUBLIC_URL}, 200),
        ({"Host": "evil.example:8443"}, 421),
        ({"Host": "localhost:9999"}, 421),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "http://localhost:8443"}, 403),
    ],
)
def test_only_the_public_host_and_origin_reach_the_mcp_endpoint(headers, status):
    async def scenario(claude):
        tokens = (await claude.exchange_code(await claude.sign_in_code())).json()
        await claude.initialize(tokens["access_token"])
        return await claude.rpc(tokens["access_token"], "tools/list", {}, **headers)

    assert _run(scenario).status_code == status


# --- tools


def _provider_answering(outcome: str | Exception) -> type[DirectoryOAuthProvider]:
    class Provider(DirectoryOAuthProvider):
        async def google_access_token(self, mcp_access_token: str) -> str:
            assert mcp_access_token == "mcp-token"
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    return Provider


def _call(name: str, app: App | None = None, google=GOOGLE_TOKEN, signed_in=True, **arguments):
    """The tool's structured result, called as a signed-in user would."""
    server = _server(app or App(), _provider_answering(google))
    token = AccessToken(token="mcp-token", client_id="client", scopes=["directory.read"])

    async def call():
        auth_context_var.set(AuthenticatedUser(token) if signed_in else None)
        return (await server.call_tool(name, arguments)).structured_content

    return anyio.run(call)


def _error(name: str, *args, **options) -> str:
    with pytest.raises(ToolError) as caught:
        _call(name, *args, **options)
    cause = caught.value.__cause__
    assert type(cause) is ToolError and cause.__cause__ is None
    assert cause.__context__ is None or cause.__suppress_context__
    return str(cause)


def test_list_returns_the_directory_and_asks_for_everyone_by_default():
    app = App()

    result = _call("list_directory_users", app)

    assert result == {"source": "people", "active_only": False, "count": 2, "users": [ASHA, BEN]}
    assert "active_only" not in app.requests[0].url.params


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("list_directory_users", {}),
        ("search_directory_users", {"query": "asha"}),
        ("get_directory_user", {"email": ASHA["emails"][0]}),
    ],
)
def test_every_tool_can_ask_for_active_accounts_only(name, arguments):
    app = App()

    _call(name, app, active_only=True, **arguments)

    assert app.requests[0].url.params["active_only"] == "true"


def test_search_returns_the_matches_and_counts_them():
    result = _call("search_directory_users", query="halifax")

    assert result == {"source": "people", "active_only": False, "count": 1, "users": [BEN]}


def test_search_returns_at_most_limit_users():
    result = _call("search_directory_users", query="aot-technologies", limit=1)

    assert (result["count"], result["users"]) == (1, [ASHA])


def test_search_stops_at_fifty_users_by_default():
    app = App()
    app.answer = lambda request: httpx.Response(200, json={**ANSWER, "users": [ASHA] * 60})

    assert _call("search_directory_users", app, query="asha")["count"] == 50


@pytest.mark.parametrize(
    ("arguments", "text"),
    [
        ({"query": "  "}, "query must not be empty"),
        ({"query": "asha", "limit": 0}, "limit must be at least 1"),
    ],
)
def test_search_refuses_bad_arguments_before_asking_the_app(arguments, text):
    app = App()

    assert _error("search_directory_users", app, **arguments) == text
    assert app.requests == []


def test_get_returns_the_user_holding_the_email():
    assert _call("get_directory_user", email=" ASHA@aot-technologies.com ") == ASHA


def test_get_unknown_email():
    text = _error("get_directory_user", email="nobody@aot-technologies.com")

    assert text == "No directory user with email nobody@aot-technologies.com"


def _refusing_connections(request):
    raise httpx.ConnectError("boom", request=request)


def _timing_out(request):
    raise httpx.ReadTimeout("boom", request=request)


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (
            _refusing_connections,
            f"The web app is not reachable at {APP_URL}. Start it with: source start.sh",
        ),
        (_timing_out, f"The web app at {APP_URL} took too long to answer. Try again."),
        (
            lambda request: httpx.Response(200, json={}),
            "The web app's answer was not a user list. Check that APP_BASE_URL points to it.",
        ),
        (lambda request: httpx.Response(401), EXPIRED),
        (
            lambda request: httpx.Response(403, json={"detail": "No Admin SDK access"}),
            "The directory refused the request: No Admin SDK access",
        ),
    ],
)
def test_tool_errors_from_the_app(answer, text):
    app = App()
    app.answer = answer

    assert _error("list_directory_users", app) == text


@pytest.mark.parametrize(
    ("google", "text"),
    [
        (GoogleSignInError("Google refused the sign-in. Sign in again."), EXPIRED),
        (GoogleUnreachable(), "Could not reach Google. Try again in a moment."),
    ],
)
def test_tool_errors_from_google(google, text):
    app = App()

    assert _error("list_directory_users", app, google=google) == text
    assert app.requests == []


def test_a_call_without_an_access_token_counts_as_signed_out():
    app = App()

    assert _error("list_directory_users", app, signed_in=False) == EXPIRED
    assert app.requests == []


def test_descriptions_tell_claude_what_each_tool_returns_and_what_active_only_does():
    tools = {tool.name: tool for tool in anyio.run(_server(App()).list_tools)}

    assert set(tools) == {
        "list_directory_users",
        "search_directory_users",
        "get_directory_user",
    }
    for tool in tools.values():
        description = re.sub(r"\s+", " ", tool.description)
        assert "Returns" in description
        assert "active_only=True keeps only accounts that are neither suspended nor" in description
