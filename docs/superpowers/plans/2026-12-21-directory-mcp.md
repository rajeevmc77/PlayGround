# Directory MCP Server Implementation Plan (revised: HTTPS + own OAuth)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An HTTPS MCP server that runs its own OAuth authorization server (sign-in proxied to
Google) and serves directory tools by calling the web app's `GET /api/users` with the user's
Google token.

**Architecture:** `app.py` learns to accept `Authorization: Bearer`. New package
`src/directory_mcp/`: `domain/users.py` (pure search/lookup), `directory_api.py` (async
`/api/users` client), `oauth/google.py` (Google authorize URL, code exchange, refresh),
`oauth/provider.py` (in-memory `OAuthAuthorizationServerProvider`), `server.py` (`MCPServer`
+ Google callback route + tools). `src/directory_mcp_server.py` runs it under uvicorn with TLS.

**Tech Stack:** Python 3.14, `mcp==2.4.0` (`mcp.server.mcpserver.MCPServer`,
`mcp.server.auth.provider` models, `mcp.server.auth.settings.AuthSettings` /
`ClientRegistrationOptions` / `RevocationOptions`, `mcp.server.auth.middleware.auth_context.get_access_token`,
`mcp.server.mcpserver.exceptions.ToolError`, `mcp.shared.auth.OAuthClientInformationFull` /
`OAuthToken`), `httpx` (async; tests use `httpx.MockTransport` / `httpx.ASGITransport`),
`google.auth.jwt.decode(..., verify=False)` for the id_token Google returns from its own token
endpoint over TLS, pytest + `anyio.run`.

**Spec:** `docs/superpowers/specs/2026-12-21-directory-mcp-design.md`

## Global Constraints
- Public URL default `https://localhost:8443` (env `DIRECTORY_MCP_PUBLIC_URL`); MCP endpoint
  `{public}/mcp`; Google callback `{public}/oauth/google/callback`.
- Web app default `http://localhost:8000` (env `APP_BASE_URL`); data only from
  `GET {APP_BASE_URL}/api/users`, plus `?active_only=true` when asked.
- Domain `aot-technologies.com`; Google authorize URL `https://accounts.google.com/o/oauth2/v2/auth`
  with `hd=aot-technologies.com`, `access_type=offline`, `prompt=consent`,
  `response_type=code`; token URL `https://oauth2.googleapis.com/token`.
- Google scopes exactly: `openid`, `email`,
  `https://www.googleapis.com/auth/directory.readonly`,
  `https://www.googleapis.com/auth/admin.directory.user.readonly`.
- Google client id/secret from `credentials.json` key `"web"` (project root).
- MCP scope `directory.read`: the only valid registration scope and `required_scopes`; a client
  that registers with no scope is given it.
- Lifetimes: MCP access token 3600 s; MCP refresh token 30 days, rotated on use; MCP auth code
  300 s, single use; pending Google sign-in 600 s. Every token/code/state from
  `secrets.token_urlsafe(32)`.
- Everything in memory; nothing token-like written to disk.
- `certs/` and its `localhost.pem` / `localhost-key.pem` git-ignored.
- Tool error texts (exact):
  - not reachable: `The web app is not reachable at <APP_BASE_URL>. Start it with: source start.sh`
  - Google sign-in gone: `Your Google sign-in has expired or was revoked. Reconnect aot-directory from Claude's /mcp menu.`
  - `/api/users` 403: `The directory refused the request: <detail>` plus ` (<reason>)` for each of `people_api_error` / `admin_sdk_error` present
  - blank query: `query must not be empty`; limit: `limit must be at least 1`;
    unknown email: `No directory user with email <email>`
- CLAUDE.md code standards (functions <= 20 lines, CC <= 6, nesting <= 2).

## Review Focus
1. Google callback with an unknown or expired `state` -> HTTP 400 page; never redirect anywhere (Task 5).
2. Google user outside `aot-technologies.com`, or Google returning `error=access_denied` -> redirect to the client's registered `redirect_uri` with `error=access_denied` and the client's `state`; no code issued (Task 5).
3. An MCP auth code used twice, or after 300 s, or by another client -> token request fails (Task 5).
4. Google access token expired at tool-call time -> refreshed transparently; refresh refused by Google -> the "sign-in expired" tool error (Tasks 4, 5, 6).
5. Web app not running -> the "not reachable" tool error, not a stack trace (Tasks 3, 6).

---

### Task 1: `/api/users` accepts a Bearer token

**Files:** Modify `app.py` (`session_credentials`); Test `tests/test_app_users_api.py`.

**Interfaces:** Produces `session_credentials(request) -> Credentials | None`: session cookie
first (unchanged); else `Authorization: Bearer <token>` (scheme case-insensitive, non-empty
token) -> `Credentials(token=<token>)`; else None.

- [ ] **Step 1: Failing tests** (call `session_credentials` with `SimpleNamespace(session=..., headers=...)`):
  - `test_session_credentials_accepts_a_bearer_token` -> `creds.token == "g-token"`, `creds.refresh_token is None`.
  - `test_session_credentials_prefers_the_session_over_a_bearer_token`.
  - `test_session_credentials_ignores_other_schemes_and_empty_bearer` (`Basic abc`, `Bearer `, `Bearer` -> None).
  - `test_api_users_with_bearer_token_calls_google_with_it` (TestClient, no override; monkeypatch `get_directory_users` to record creds; header `Authorization: Bearer g-token` -> 200 and recorded `creds.token == "g-token"`).
- [ ] **Step 2: Run** `pytest tests/test_app_users_api.py -q` -> new tests FAIL.
- [ ] **Step 3: Implement** in `app.py`.
- [ ] **Step 4: Run** -> PASS (all 20).
- [ ] **Step 5: Commit** `feat(app): /api/users accepts a Google Bearer token`.

### Task 2: Domain - search and lookup over `/api/users` users

**Files:** Create `src/directory_mcp/__init__.py`, `src/directory_mcp/domain/__init__.py`,
`src/directory_mcp/domain/users.py`; Test `tests/test_directory_mcp_users.py`.

**Interfaces:** Users are the `/api/users` dicts `{name, emails, addresses, photo}`. Produces
`search_users(users: Sequence[Mapping], query: str, limit: int) -> list[Mapping]`
(case-insensitive substring of name, any email, any address; input order; first `limit`;
`ValueError("query must not be empty")` for blank, `ValueError("limit must be at least 1")`)
and `find_by_email(users, email: str) -> Mapping | None` (trimmed, case-insensitive, any email).

- [ ] **Step 1: Failing tests:** `test_search_matches_name_email_or_address_ignoring_case`,
  `test_search_keeps_input_order_and_stops_at_limit`, `test_search_no_match_is_empty`,
  `test_search_blank_query_raises`, `test_search_limit_below_one_raises`,
  `test_search_tolerates_missing_lists` (user without `emails`/`addresses`),
  `test_find_by_email_matches_any_email_trimmed_ignoring_case`, `test_find_by_email_unknown_is_none`.
- [ ] **Step 2-4: Run (FAIL) / implement / run (PASS).**
- [ ] **Step 5: Commit** `feat(directory_mcp): directory search and email lookup`.

### Task 3: Async `/api/users` client

**Files:** Create `src/directory_mcp/directory_api.py`; Test `tests/test_directory_mcp_directory_api.py`.

**Interfaces:** Produces exceptions `AppUnreachable(base_url)`, `GoogleSignInExpired`,
`DirectoryRefused(message)` (str = the Global Constraints texts), and
`class DirectoryApi(base_url: str, client: httpx.AsyncClient)` with
`async users(google_token: str, active_only: bool) -> dict` (the JSON body). Mapping:
200 -> body; 401 -> `GoogleSignInExpired`; 403 -> `DirectoryRefused` built from `detail`,
`people_api_error`, `admin_sdk_error`; `httpx.ConnectError`/`httpx.TimeoutException` ->
`AppUnreachable`; any other status -> `DirectoryRefused("The directory answered HTTP <status>")`.
Request: `GET {base}/api/users`, `params={"active_only": "true"}` only when asked, header
`Authorization: Bearer <token>`. A 403 whose reasons say the token is invalid is NOT special-cased
(Google's 401 on a dead token reaches `/api/users` as a People/Admin error; Task 6 refreshes
before calling, so this is rare).

- [ ] **Step 1: Failing tests** with `httpx.MockTransport`: `test_sends_bearer_token_and_no_flag_by_default`,
  `test_passes_active_only_true`, `test_returns_body_on_200`, `test_401_is_google_sign_in_expired`,
  `test_403_carries_detail_and_each_reason` (exact text), `test_connection_error_is_app_unreachable` (exact text),
  `test_other_status_is_refused_with_status`.
- [ ] **Step 2-4: Run / implement / run.**
- [ ] **Step 5: Commit** `feat(directory_mcp): async client for /api/users`.

### Task 4: Google sign-in client

**Files:** Create `src/directory_mcp/oauth/__init__.py`, `src/directory_mcp/oauth/google.py`;
Test `tests/test_directory_mcp_google.py`.

**Interfaces:** Produces `@dataclass(frozen=True) GoogleGrant(access_token: str, refresh_token: str | None, expires_at: float, email: str)`;
`class GoogleSignInError(Exception)`; `load_google_client(path: Path) -> tuple[str, str]`
(client id, secret from `["web"]`); `class GoogleOAuth(client_id, client_secret, redirect_uri, http: httpx.AsyncClient, clock: Callable[[], float] = time.time)` with
`authorize_url(state: str) -> str`, `async exchange_code(code: str) -> GoogleGrant` (email from
the id_token via `google.auth.jwt.decode(id_token, verify=False)`), `async refresh(grant: GoogleGrant) -> GoogleGrant`
(keeps refresh_token and email; no refresh_token or Google 400 -> `GoogleSignInError`), and
`is_domain_email(email: str) -> bool` (module function: ends with `@aot-technologies.com`, case-insensitive).

- [ ] **Step 1: Failing tests:** `test_authorize_url_has_client_scopes_state_and_domain_hint` (parse the query; exact params from Global Constraints),
  `test_exchange_code_posts_code_and_returns_grant_with_email` (id_token built with `google.auth.jwt.encode` + a throwaway RSA key, or an unsigned `header.payload.` JWT; `expires_at = clock() + expires_in`),
  `test_exchange_code_google_error_raises`, `test_refresh_returns_new_access_token_keeping_refresh_and_email`,
  `test_refresh_without_refresh_token_raises`, `test_refresh_rejected_raises`,
  `test_is_domain_email` (`a@AOT-Technologies.com` true; `a@gmail.com`, `a@aot-technologies.com.evil.io` false),
  `test_load_google_client_reads_web_section`.
- [ ] **Step 2-4: Run / implement / run.**
- [ ] **Step 5: Commit** `feat(directory_mcp): Google OAuth client`.

### Task 5: OAuth authorization server provider (in memory)

**Files:** Create `src/directory_mcp/oauth/provider.py`; Test `tests/test_directory_mcp_provider.py`.

**Interfaces:** Consumes `GoogleOAuth`, `GoogleGrant`, `GoogleSignInError`, `is_domain_email` (Task 4).
Produces `class DirectoryOAuthProvider(google: GoogleOAuth, clock: Callable[[], float] = time.time)`
implementing `OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]`
(all methods above, `exchange_identity_assertion` raises `NotImplementedError`), plus:
- `async complete_google_sign_in(state: str, code: str | None, error: str | None) -> str | None` -
  the URL to send the browser to (client `redirect_uri` with `code`+`state`, or with
  `error=access_denied`+`state`), or None for an unknown/expired `state`.
- `async google_access_token(mcp_access_token: str) -> str` - the Google access token behind it,
  refreshed (and stored) when within 60 s of expiry; `GoogleSignInError` if refresh fails or the token is unknown.
Behaviour: `register_client` sets `scope="directory.read"` when None; `authorize` stores a pending
request under a fresh state and returns `google.authorize_url(state)`; access tokens carry
`subject=<email>`; `exchange_refresh_token` rotates both tokens and keeps the Google grant;
`revoke_token` removes the access token and its refresh token. Redirect URLs built with
`mcp.server.auth.provider.construct_redirect_uri`.

- [ ] **Step 1: Failing tests** (fake `GoogleOAuth` with canned grants; fake clock):
  `test_register_without_scope_gets_directory_read`, `test_authorize_redirects_to_google_with_a_fresh_state`,
  `test_callback_issues_code_and_returns_client_redirect_with_state`,
  `test_callback_unknown_state_is_none`, `test_callback_after_600s_is_none`,
  `test_callback_google_error_redirects_access_denied`, `test_callback_outside_domain_redirects_access_denied`,
  `test_code_exchange_returns_tokens_and_code_is_single_use`, `test_code_expires_after_300s`,
  `test_code_from_another_client_is_not_loaded`, `test_access_token_expires_after_3600s`,
  `test_refresh_rotates_tokens_and_old_refresh_token_dies`, `test_revoke_access_token_kills_its_refresh_token`,
  `test_google_access_token_refreshes_near_expiry`, `test_google_access_token_refresh_failure_raises`.
- [ ] **Step 2-4: Run / implement / run.**
- [ ] **Step 5: Commit** `feat(directory_mcp): in-memory OAuth provider proxying Google sign-in`.

### Task 6: MCP server - auth wiring, Google callback, tools

**Files:** Create `src/directory_mcp/server.py`; Test `tests/test_directory_mcp_server.py`.

**Interfaces:** Consumes Tasks 2-5. Produces `build_server(provider: DirectoryOAuthProvider, directory: DirectoryApi, public_url: str) -> MCPServer`
named `"aot-directory"`, with `auth=AuthSettings(issuer_url=public_url, resource_server_url=f"{public_url}/mcp", required_scopes=["directory.read"], client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=["directory.read"]), revocation_options=RevocationOptions(enabled=True))`;
route `GET /oauth/google/callback` (query `state`, `code`, `error`) -> 302 to the provider's URL, or 400 plain text `Unknown or expired sign-in. Start again from Claude.`;
tools `list_directory_users(active_only=False)`, `search_directory_users(query, active_only=False, limit=50)`,
`get_directory_user(email, active_only=False)` returning `{source, active_only, count, users}` /
`{..., users: matches}` / the user dict. Each tool: `get_access_token()` -> `provider.google_access_token`
-> `directory.users`; `GoogleSignInError`/`GoogleSignInExpired` -> the "sign-in expired" text;
`AppUnreachable`/`DirectoryRefused`/`ValueError` -> `ToolError(str(error))`.

- [ ] **Step 1: Failing tests** - drive `build_server(...).streamable_http_app()` through
  `httpx.AsyncClient(transport=httpx.ASGITransport(app))` with fake Google + `MockTransport` `/api/users`:
  - `test_protected_resource_metadata_names_this_server` (GET `/.well-known/oauth-protected-resource/mcp` or the path the SDK serves; `authorization_servers == [public_url]`, `scopes_supported` has `directory.read`).
  - `test_authorization_server_metadata_offers_registration_pkce_and_revocation`.
  - `test_mcp_without_token_is_401_pointing_at_metadata` (`WWW-Authenticate` has `resource_metadata=`).
  - `test_full_sign_in_then_tool_call` - register -> `/authorize` (302 to Google URL; read `state`) -> `/oauth/google/callback?state=..&code=g` (302 to client redirect with `code`) -> `/token` with PKCE verifier -> MCP `initialize` + `tools/call list_directory_users {"active_only": true}` with Bearer -> `/api/users` saw `Bearer <google token>` and `active_only=true`; result has the users.
  - `test_callback_unknown_state_is_400`.
  - Tool-level tests calling the tool functions with a patched `get_access_token`: search/get/blank query/limit/unknown email/app unreachable/sign-in expired/refused texts.
- [ ] **Step 2-4: Run / implement / run.** Adjust the well-known path assertion to what the SDK actually serves and note it in the report.
- [ ] **Step 5: Commit** `feat(directory_mcp): MCP server with OAuth and directory tools`.

### Task 7: Run script, config, docs, TLS smoke test

**Files:** Create `src/directory_mcp_server.py`; Modify `requirements.txt` (`mcp==2.4.0`),
`.gitignore` (`certs/`), `CLAUDE.md` (new item 5: what the server is, setup - mkcert, Google
redirect URI, `NODE_EXTRA_CA_CERTS`, `claude mcp add --transport http aot-directory https://localhost:8443/mcp`;
add `src/directory_mcp/`, `src/directory_mcp_server.py` to the Definition-of-done scope),
`pyproject.toml` (vulture names the SDK calls by decorator, with a comment, only if Task 8 needs it);
Test `tests/test_directory_mcp_server_script.py`.

**Interfaces:** Produces `load_settings(env: Mapping[str, str]) -> Settings` (`public_url`,
`app_base_url`, `host="127.0.0.1"`, `port` parsed from `public_url`, default 8443),
`missing_certificate_message(cert_dir: Path) -> str | None` (names the `mkcert` command when
either file is missing), `main(argv=None, *, serve=None) -> int` (prints the message and returns 1
when certs are missing; else builds everything and calls `serve(app, settings, cert, key)`, default
uvicorn with `ssl_certfile`/`ssl_keyfile`). Reads `.env` via the environment only (no new dependency).

- [ ] **Step 1: Failing tests:** `test_settings_defaults`, `test_settings_from_env_and_port_from_url`,
  `test_missing_certificate_message_names_mkcert`, `test_main_without_certs_returns_1`,
  `test_main_serves_with_tls_files` (fake `serve` records arguments).
- [ ] **Step 2-4: Run / implement / run.**
- [ ] **Step 5: TLS smoke test** (scratch dir, self-signed cert via `openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=localhost -days 1`): start the script on 8443 in the background; `curl -sk https://localhost:8443/.well-known/oauth-authorization-server` -> JSON with `registration_endpoint`; `curl -sk -o /dev/null -w "%{http_code}" -X POST https://localhost:8443/mcp` -> 401; stop it.
- [ ] **Step 6: Commit** `feat(directory_mcp): HTTPS run script, setup docs`.

### Task 8: Definition of done
- [ ] `ruff check --fix . && ruff format .` - clean for the touched files.
- [ ] `radon cc -s -n B src/directory_mcp src/directory_mcp_server.py` - nothing listed (app.py's `name_similarity` C is pre-existing and out of scope).
- [ ] `vulture .` (as the repo runs it) - nothing new.
- [ ] `pytest --cov=src/directory_mcp --cov=src/directory_mcp_server tests/test_directory_mcp_*.py tests/test_app_users_api.py -q` - green, every new branch covered; then full `pytest -q` - only the pre-existing Playwright-Chromium errors.
- [ ] Commit any fixes.
