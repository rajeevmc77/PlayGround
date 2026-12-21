# Directory MCP server - design

Date: 2026-12-21. Size: a small project (one new package, one script, tests).

## Intent
Let Claude answer questions about the `aot-technologies.com` Workspace directory - the same
people the web app's `/users` page lists (name, emails, addresses, photo URL) - without opening
the web app. Claude reaches it through an MCP server that signs in to Google with OAuth.

## Goals
- A local MCP server Claude Code / Claude Desktop starts over stdio.
- Google OAuth sign-in done once (`--login`), token cached and refreshed automatically.
- Same data and same source order as `/users`: People API first, Admin SDK as fallback.
- Tools to list, search and look up directory users.

## Non-goals
- Gmail messages, Drive folders or the fuzzy-match audits (directory users only).
- Hosting it remotely, or MCP's own OAuth flow (option B, rejected below).
- Any write to Google: read-only scopes only.

## Anti-goals
- Hanging a tool call on a browser sign-in nobody sees: an unsigned server answers
  "run --login first" instead.
- Committing credentials or tokens.

## Approaches
- **A. Local stdio server with its own Google sign-in - picked.** Simplest, works on this Mac
  in Claude Code/Desktop; needs a Desktop-app OAuth client.
- B. Remote HTTP server acting as an OAuth proxy to Google - ~3x the code plus HTTPS hosting;
  only worth it for claude.ai or teammates. Rejected.
- C. MCP server calling the running web app - the web app only works with a browser session
  cookie. Rejected.

## Design
- Package `src/directory_mcp/` (Clean Architecture split):
  - `domain/` - the `DirectoryUser` record (name, emails, addresses, photo), the mapping from
    People API persons and Admin SDK users, address formatting, and search. Pure functions.
  - `google/` - fetchers for People API and Admin SDK (paginated) behind a small interface,
    the fallback order, and the OAuth credential store (load/refresh/save token, login flow).
  - `server.py` - the FastMCP server: tools wired to an injected directory reader.
- Script `src/directory_mcp_server.py`: no args = run the stdio server; `--login` = open the
  browser sign-in and save the token.
- Tools:
  - `list_directory_users()` - every user, plus which API served them.
  - `search_directory_users(query, limit=50)` - case-insensitive substring match on name,
    emails and addresses.
  - `get_directory_user(email)` - one user by any of their emails, or a clear "not found".
- Fetched users are cached in memory for 10 minutes (one directory pull serves a burst of
  questions); each tool takes `refresh=True` to bypass the cache.
- Files (project root, git-ignored): `directory_mcp_credentials.json` (Desktop-app OAuth client
  the user creates in Google Cloud Console), `directory_mcp_token.json` (cached token).
- Scopes: `directory.readonly`, `admin.directory.user.readonly`.
- Errors as tool errors with plain messages: not signed in, token revoked, both APIs denied
  (with each API's reason).
- Registered with `claude mcp add` pointing at the main checkout's venv python and script.

## Calls made by Claude (check these)
- `app.py` is left untouched: it is legacy and exempt from the checklist, so the directory
  mapping is re-implemented (tested) in the new package rather than moved out of `app.py`.
  The two copies may drift; `app.py` can be pointed at the new module later.
- 10-minute in-memory cache; search limit 50.
- `mcp` (already installed, 2.4.0) is added to `requirements.txt`.

## Left to the builder
Module and test file names inside the package; exact error wording.
