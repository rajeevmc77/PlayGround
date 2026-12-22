# Directory MCP server - design

Date: 2026-12-21 (revised the same day: was a local stdio server with its own `--login`; now an
HTTPS MCP server with its own OAuth authorization server, reading `/api/users`). Size: a project.

## Intent
Let Claude answer questions about the `aot-technologies.com` Workspace directory - the people
`/users` lists (name, emails, addresses, photo URL), all of them or only active accounts -
through an MCP server Claude connects to over HTTPS and signs in to with standard MCP OAuth
(`/.well-known/` discovery). Claude never talks to Google and never holds a Google token: it
talks only to the MCP server, which signs the user in with Google behind its own OAuth server
and reads the directory through the web app's `GET /api/users`.

## Goals
- An MCP server over Streamable HTTP at `https://localhost:8443/mcp`, TLS from a local
  certificate (mkcert).
- Its own OAuth 2.1 authorization server, discovered through
  `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server`, with
  dynamic client registration, PKCE, token refresh and revocation (only loopback redirect URIs
  can be registered) - so `claude mcp add` plus a
  browser sign-in is all the client setup.
- Sign-in delegated to Google: the MCP server's `/authorize` sends the user to Google, Google
  returns to the MCP server, and the MCP server issues its own tokens tied to that Google sign-in.
- Data only through `GET /api/users` (with `?active_only=true` when asked), called with the
  signed-in user's Google access token as `Authorization: Bearer`.
- Tools: list, search and look up directory users, each able to ask for active accounts only.

## Non-goals
- claude.ai web connectors or other machines: a local certificate is trusted only on this Mac.
- Persisting MCP sessions across MCP-server restarts (see Calls).
- Gmail, Drive folders, the fuzzy-match audits; any write to Google.

## Anti-goals
- A Google token reaching Claude, or an MCP token being usable against Google.
- Anyone outside `aot-technologies.com` getting a token.
- Committing certificates, keys, client secrets or tokens.

## Approaches
- A. Resource server only, Google as the authorization server (Claude Code signs in with Google
  directly). Less code, but Claude would hold a Google token, and Google is not a standard MCP
  authorization server (no dynamic registration). Rejected by the user.
- **B. The MCP server is its own OAuth authorization server, proxying sign-in to Google -
  picked.** Standard MCP OAuth for any client; Google stays behind the server. Costs the most
  code: the `mcp` SDK serves the endpoints and metadata, and this project writes the provider.
- C. stdio server with a cached token (the first design). No `/.well-known/`, no HTTPS; superseded.

## Design

### Pieces
- **Web app `app.py`, changed:** `session_credentials` also accepts `Authorization: Bearer
  <token>` and turns it into Google `Credentials(token=...)`; the session cookie still works and
  wins when both are present. Google itself rejects a bad or expired token; `/api/users`
  answers 401 when the Google sign-in has expired. No other change.
- **MCP server, new package `src/directory_mcp/`:**
  - `domain/` - user search and lookup by email over `/api/users` users (pure).
  - `directory_api.py` - async client for `GET {APP_BASE_URL}/api/users[?active_only=true]`
    with a Bearer token, mapping 401/403/connection errors to typed errors.
  - `oauth/` - the `OAuthAuthorizationServerProvider` implementation, its in-memory store
    (clients, pending authorizations, auth codes, access/refresh tokens), and a small Google
    client (build the Google authorize URL, exchange Google's code, refresh a Google token,
    check the signed-in email's domain).
  - `server.py` - `MCPServer` wired with the provider and `AuthSettings`, the Google callback
    route, and the three tools.
- **Script `src/directory_mcp_server.py`** - runs it with uvicorn and the mkcert certificate.

### Sign-in flow
1. Claude calls `/mcp` without a token → 401 with `WWW-Authenticate` pointing at
   `/.well-known/oauth-protected-resource`, which names the server itself as authorization server.
2. Claude registers (`/register`; every redirect URI must be http(s) on localhost, 127.0.0.1
   or [::1]), then opens `/authorize` (PKCE S256) in the browser.
3. `authorize()` remembers the request under a random `state` and redirects to Google
   (`hd=aot-technologies.com`, `access_type=offline`, `prompt=consent`, scopes `openid email`,
   `directory.readonly`, `admin.directory.user.readonly`).
4. Google returns to `https://localhost:8443/oauth/google/callback`; the server exchanges the
   code, refuses an account unless Google's `hd` claim is `aot-technologies.com` and its email
   is in that domain, stores the Google tokens
   against a new authorization code, and redirects to Claude's `redirect_uri` with `code` and
   the client's `state`.
5. Claude exchanges the code at `/token` → MCP access token (1 hour) + refresh token; refresh
   rotates both. Every token is random, at least 256 bits.
6. On a tool call the server finds the Google tokens behind the MCP access token, refreshes the
   Google access token if it has expired, and calls `/api/users` with it.

### Tools
- `list_directory_users(active_only: bool = False)` → `{source, active_only, count, users}`.
- `search_directory_users(query: str, active_only: bool = False, limit: int = 50)` -
  case-insensitive match on name, emails and addresses; blank query or `limit < 1` is an error.
- `get_directory_user(email: str, active_only: bool = False)` - one user by any of their emails
  (case-insensitive), or "No directory user with email …".
- Errors as tool errors in plain words: web app not reachable at `APP_BASE_URL` ("start it with
  `source start.sh`"); web app too slow to answer ("took too long to answer. Try again."); a
  200 answer that is not a user list ("check that APP_BASE_URL points to it"); `/api/users` 403 (with its reasons, e.g. active-only needs Admin SDK
  access); Google sign-in revoked (sign in again from Claude's `/mcp`).

### Configuration and files
- Environment only (no `.env`): `DIRECTORY_MCP_PUBLIC_URL` (default `https://localhost:8443`;
  https on localhost or 127.0.0.1, port required) and `APP_BASE_URL` (default
  `http://localhost:8000`; https, or http on loopback only). Loopback requests never go
  through a proxy.
- Google OAuth client: the existing Web client in `credentials.json`, with one more authorized
  redirect URI added in Google Cloud Console: `https://localhost:8443/oauth/google/callback`.
- Certificate: `certs/localhost.pem` and `certs/localhost-key.pem` from
  `mkcert -cert-file certs/localhost.pem -key-file certs/localhost-key.pem localhost 127.0.0.1`
  (folder git-ignored), after `mkcert -install` once per machine.
- New dependency: `mcp==2.4.0`; `httpx` (already present) for the async calls.

### Client setup (Claude Code, this Mac)
- `brew install mkcert && mkcert -install` (adds a local CA to the trust store - the user runs it).
- Claude Code is a Node app and does not read the macOS keychain: start it with
  `NODE_EXTRA_CA_CERTS="$(mkcert -CAROOT)/rootCA.pem"`.
- `claude mcp add --transport http aot-directory https://localhost:8443/mcp`, then sign in from
  `/mcp`.

## Calls made by Claude (check these)
- MCP clients, codes and tokens live in memory: restarting the MCP server means signing in
  again from Claude. Persisting Google refresh tokens to disk was judged not worth the risk here.
- No directory cache in the MCP server: each tool call is one `/api/users` call.
- Search and email lookup run in the MCP server over `/api/users`'s result, so `/api/users`
  needs no new parameters.
- Session cookie wins over a Bearer header on `/api/users`.
- Port 8443 (8001 is the TOC viewer, 8000 the web app).

## Left to the builder
Module and test names inside the package; exact error wording; how the in-memory store expires
stale pending authorizations (a 10-minute limit is fine).
