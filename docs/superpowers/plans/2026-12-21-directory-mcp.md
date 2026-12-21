# Directory MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local stdio MCP server that signs in to Google with OAuth and lets Claude list,
search and look up the `aot-technologies.com` Workspace directory users.

**Architecture:** `src/directory_mcp/` split like `jira_backlog/`: `domain/` (pure user record,
mapping, search), `google/` (OAuth credentials, People API / Admin SDK fetch with fallback),
`application/` (10-minute cached reader), `server.py` (MCP tools). `src/directory_mcp_server.py`
runs the server, or the one-time browser sign-in with `--login`.

**Tech Stack:** Python 3.14, `mcp==2.4.0` (`mcp.server.mcpserver.MCPServer`, `mcp.Client` for
in-process tests, `mcp.server.mcpserver.exceptions.ToolError`), `google-auth-oauthlib`
(`InstalledAppFlow`), `google-api-python-client`, pytest, `anyio.run` for async tests.

**Spec:** `docs/superpowers/specs/2026-12-21-directory-mcp-design.md`

## Global Constraints
- Read-only scopes, exactly: `https://www.googleapis.com/auth/directory.readonly`,
  `https://www.googleapis.com/auth/admin.directory.user.readonly`.
- Domain: `aot-technologies.com`.
- Files at the project root (`Path(__file__).resolve().parent.parent` from the script):
  `directory_mcp_credentials.json`, `directory_mcp_token.json`; both added to `.gitignore`.
- Cache TTL 600 s; search `limit` default 50.
- People API first (`listDirectoryPeople`, `readMask="names,emailAddresses,addresses,photos"`,
  `sources="DIRECTORY_SOURCE_TYPE_DOMAIN_PROFILE"`, `pageSize=1000`); Admin SDK fallback
  (`users().list(domain, maxResults=500, orderBy="email", projection="full")`). Source labels:
  `"People API"`, `"Admin SDK"`. Mapping behaviour copied from `app.py` (`person_to_user`,
  `admin_user_to_user`, `format_*_address`, `primary_photo_url`); `app.py` is not modified.
- The stdio server must never write to stdout (it is the protocol channel); `--login` may.
- Not-signed-in message names the command: `python src/directory_mcp_server.py --login`.
- Code standards from CLAUDE.md: functions <= 20 lines, CC <= 6, nesting <= 2.

## Review Focus
1. Expired or revoked refresh token -> a tool error telling the user to run `--login`, not a crash (Task 3).
2. Empty / whitespace-only search query, or `limit < 1` -> a tool error, never "return everyone" (Task 4).
3. Email lookup is case-insensitive and matches any of a user's emails (Task 1).
4. A person with no names, emails, addresses or photos maps to `"No Name"` and empty tuples (Task 1).
5. `--login` without `directory_mcp_credentials.json` -> a message saying how to create it, exit 1 (Task 5).

---

### Task 1: Domain - user record, mapping, search

**Files:**
- Create: `src/directory_mcp/__init__.py`, `src/directory_mcp/domain/__init__.py`,
  `src/directory_mcp/domain/users.py`
- Test: `tests/test_directory_mcp_users.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) DirectoryUser(name: str, emails: tuple[str, ...], addresses: tuple[str, ...], photo: str | None)` with `to_dict() -> dict` (lists, not tuples).
  - `user_from_person(person: Mapping) -> DirectoryUser` (People API shape).
  - `user_from_admin(user: Mapping) -> DirectoryUser` (Admin SDK shape).
  - `search_users(users: Sequence[DirectoryUser], query: str, limit: int) -> list[DirectoryUser]` - case-insensitive substring over name, emails, addresses; first `limit` in input order.
  - `find_by_email(users: Sequence[DirectoryUser], email: str) -> DirectoryUser | None` - case-insensitive, trimmed.

- [ ] **Step 1: Write the failing tests**
  - `test_person_maps_name_emails_formatted_address_and_primary_photo`: person with `names[0].displayName="Asha Rao"`, two emails, address `{"formattedValue": "1 Main St"}`, photos `[{"url": "u1", "metadata": {"primary": True}}]` -> `DirectoryUser("Asha Rao", ("a@x", "b@x"), ("1 Main St",), "u1")`.
  - `test_person_address_without_formatted_value_joins_parts`: `{"streetAddress": "1 Main", "city": "Pune", "country": "IN"}` -> `"1 Main, Pune, IN"`.
  - `test_person_with_default_letter_avatar_has_no_photo`: primary photo with `"default": True` -> `photo is None`.
  - `test_empty_person_is_no_name_with_empty_fields`: `{}` -> `DirectoryUser("No Name", (), (), None)`.
  - `test_admin_user_maps_full_name_primary_email_locality_and_thumbnail`: `{"name": {"fullName": "B K"}, "primaryEmail": "b@x", "addresses": [{"locality": "Kochi", "country": "IN"}], "thumbnailPhotoUrl": "t"}` -> `("B K", ("b@x",), ("Kochi, IN",), "t")`.
  - `test_admin_user_without_primary_email_has_no_emails`: `{}` -> emails `()`, name `"No Name"`.
  - `test_search_matches_name_email_or_address_case_insensitively`: three users; `"pune"` hits address, `"ASHA"` hits name, `"b@x"` hits email.
  - `test_search_stops_at_limit`: 5 matches, `limit=2` -> first two.
  - `test_search_with_no_match_is_empty`.
  - `test_find_by_email_matches_any_email_ignoring_case_and_spaces`: `" B@X "` finds the user whose second email is `b@x`.
  - `test_find_by_email_unknown_is_none`.
  - `test_to_dict_uses_lists`.

- [ ] **Step 2: Run `pytest tests/test_directory_mcp_users.py -q`** - Expected: FAIL (module missing).
- [ ] **Step 3: Implement the five interfaces in `src/directory_mcp/domain/users.py`.**
- [ ] **Step 4: Run `pytest tests/test_directory_mcp_users.py -q`** - Expected: PASS.
- [ ] **Step 5: Commit** `feat(directory_mcp): directory user record, mapping and search`.

### Task 2: Google directory fetch with fallback

**Files:**
- Create: `src/directory_mcp/google/__init__.py`, `src/directory_mcp/google/directory_api.py`
- Test: `tests/test_directory_mcp_directory_api.py`

**Interfaces:**
- Consumes: `user_from_person`, `user_from_admin`, `DirectoryUser` (Task 1).
- Produces:
  - `@dataclass(frozen=True) DirectoryListing(users: tuple[DirectoryUser, ...], source: str)`.
  - `class DirectoryAccessDenied(Exception)` with attributes `people_reason: str`, `admin_reason: str`; `str()` = `"People API: <people_reason>; Admin SDK: <admin_reason>"`.
  - `class GoogleDirectory(credentials_provider: Callable[[], Credentials], build_service: Callable[..., Any] = googleapiclient.discovery.build, domain: str = "aot-technologies.com")` with `list_users() -> DirectoryListing`. Calls `build_service("people", "v1", credentials=...)` and, on `HttpError`, `build_service("admin", "directory_v1", credentials=...)`. Both `HttpError` -> `DirectoryAccessDenied` with each error's reason (`error.reason` if set, else `str(error)`). Exceptions from `credentials_provider` propagate unchanged.

- [ ] **Step 1: Write the failing tests** with fake service objects mimicking the discovery chain (`service.people().listDirectoryPeople(**kw).execute()` and `service.users().list(**kw).execute()`), recording the kwargs.
  - `test_people_api_pages_are_followed_until_no_next_token`: two pages (`nextPageToken: "p2"` then none) -> 3 users, source `"People API"`, second call got `pageToken="p2"`, first call got the exact `readMask`/`sources`/`pageSize` from Global Constraints.
  - `test_admin_sdk_used_when_people_api_raises_http_error`: people fake raises `HttpError(resp=Mock(status=403, reason="Forbidden"), content=b"")` -> source `"Admin SDK"`; admin call got `domain="aot-technologies.com"`, `maxResults=500`, `orderBy="email"`, `projection="full"`; pagination followed.
  - `test_both_apis_denied_raises_with_both_reasons`: both raise -> `DirectoryAccessDenied`, `people_reason` and `admin_reason` non-empty, both in `str(error)`.
  - `test_credentials_provider_errors_propagate`: provider raises `RuntimeError("x")` -> same `RuntimeError`.
  - `test_empty_directory_is_an_empty_listing`: people page `{}` -> `users == ()`, source `"People API"`.

- [ ] **Step 2: Run `pytest tests/test_directory_mcp_directory_api.py -q`** - Expected: FAIL.
- [ ] **Step 3: Implement in `src/directory_mcp/google/directory_api.py`** - one small paginating helper shared by both fetchers (callable that takes `pageToken` and returns a page, plus the item key).
- [ ] **Step 4: Run** - Expected: PASS.
- [ ] **Step 5: Commit** `feat(directory_mcp): People API / Admin SDK fetch with fallback`.

### Task 3: OAuth credentials - load/refresh and login

**Files:**
- Create: `src/directory_mcp/google/credentials.py`
- Test: `tests/test_directory_mcp_credentials.py`

**Interfaces:**
- Produces:
  - `SCOPES: tuple[str, ...]` = the two scopes from Global Constraints.
  - `class NotSignedIn(Exception)` - message always contains `python src/directory_mcp_server.py --login`.
  - `class MissingClientSecrets(Exception)` - message names the file path and says to create a Desktop-app OAuth client in Google Cloud Console and save it there.
  - `load_credentials(token_path: Path, refresh_request: Callable[[], Request] = google.auth.transport.requests.Request) -> Credentials` - missing file -> `NotSignedIn`; valid -> returned; expired with refresh token -> `creds.refresh(refresh_request())`, rewrite `token_path` with `creds.to_json()`, return; `google.auth.exceptions.RefreshError` or no refresh token -> `NotSignedIn`; unparsable file (`ValueError`) -> `NotSignedIn`.
  - `login(client_secrets_path: Path, token_path: Path, flow_factory: Callable = InstalledAppFlow.from_client_secrets_file) -> None` - missing secrets -> `MissingClientSecrets`; else `flow_factory(str(client_secrets_path), scopes=list(SCOPES)).run_local_server(port=0)` and write `creds.to_json()` to `token_path`.

- [ ] **Step 1: Write the failing tests** (use `tmp_path`; build real `Credentials` via `Credentials.from_authorized_user_info` for the token files, and patch `Credentials.refresh` / pass fakes where a network call would happen).
  - `test_missing_token_file_is_not_signed_in_with_login_hint`.
  - `test_valid_token_is_returned_without_refresh` (expiry in the future; refresh fake must not be called).
  - `test_expired_token_is_refreshed_and_saved` (expiry in the past, refresh fake sets a new token; file on disk now has the new token).
  - `test_revoked_refresh_token_is_not_signed_in` (refresh raises `RefreshError`).
  - `test_expired_token_without_refresh_token_is_not_signed_in`.
  - `test_corrupt_token_file_is_not_signed_in` (file contains `"not json"`).
  - `test_login_runs_browser_flow_with_read_only_scopes_and_saves_token` (fake flow factory records scopes == `list(SCOPES)`, `run_local_server` returns creds; token file written).
  - `test_login_without_client_secrets_raises_missing_client_secrets` (message contains the path and "Desktop").

- [ ] **Step 2: Run `pytest tests/test_directory_mcp_credentials.py -q`** - Expected: FAIL.
- [ ] **Step 3: Implement in `src/directory_mcp/google/credentials.py`.**
- [ ] **Step 4: Run** - Expected: PASS.
- [ ] **Step 5: Commit** `feat(directory_mcp): Google OAuth token load, refresh and login`.

### Task 4: Cached reader and MCP tools

**Files:**
- Create: `src/directory_mcp/application/__init__.py`, `src/directory_mcp/application/cached_directory.py`, `src/directory_mcp/server.py`
- Test: `tests/test_directory_mcp_cached_directory.py`, `tests/test_directory_mcp_server.py`

**Interfaces:**
- Consumes: `DirectoryListing`, `DirectoryAccessDenied` (Task 2), `NotSignedIn` (Task 3), `search_users`, `find_by_email`, `DirectoryUser.to_dict` (Task 1).
- Produces:
  - `class DirectorySource(Protocol): def list_users(self) -> DirectoryListing`.
  - `class CachedDirectory(source: DirectorySource, clock: Callable[[], float] = time.monotonic, ttl_seconds: float = 600)` with `listing(refresh: bool = False) -> DirectoryListing`. A failed fetch is not cached.
  - `build_server(directory: CachedDirectory) -> MCPServer` (name `"aot-directory"`) with tools:
    - `list_directory_users(refresh: bool = False) -> dict` -> `{"source": str, "count": int, "users": [user dicts]}`.
    - `search_directory_users(query: str, limit: int = 50, refresh: bool = False) -> dict` -> `{"source", "count", "users"}` (count = returned matches).
    - `get_directory_user(email: str, refresh: bool = False) -> dict` -> the user dict; unknown -> `ToolError("No directory user with email <email>")`.
    - `NotSignedIn` -> `ToolError(str(error))`; `DirectoryAccessDenied` -> `ToolError("Could not list the directory. " + str(error))`; blank query -> `ToolError("query must not be empty")`; `limit < 1` -> `ToolError("limit must be at least 1")`.
  - Each tool has a one-line docstring saying what it returns (the model reads it).

- [ ] **Step 1: Write the failing cached-directory tests** with a counting fake source and a settable fake clock:
  - `test_second_call_within_ttl_uses_cache` (one fetch).
  - `test_call_after_ttl_refetches` (clock + 601 -> two fetches).
  - `test_refresh_true_bypasses_cache`.
  - `test_failed_fetch_is_not_cached` (first raises, second succeeds -> two fetches, second returns listing).
- [ ] **Step 2: Write the failing server tests**, each driving `build_server(...)` through `async with Client(server) as client: await client.call_tool(...)` inside `anyio.run`, asserting `result.is_error` and `result.structured_content` / `result.content[0].text`:
  - `test_lists_tools_by_name` (`list_tools` returns the three names).
  - `test_list_returns_source_count_and_users`.
  - `test_search_returns_matches_and_respects_limit`.
  - `test_search_blank_query_is_tool_error` (`"   "`).
  - `test_search_limit_below_one_is_tool_error`.
  - `test_get_user_by_email` and `test_get_unknown_email_is_tool_error`.
  - `test_not_signed_in_becomes_tool_error_with_login_hint` (source raises `NotSignedIn`).
  - `test_access_denied_becomes_tool_error_with_both_reasons`.
- [ ] **Step 3: Run both test files** - Expected: FAIL.
- [ ] **Step 4: Implement `cached_directory.py` and `server.py`.**
- [ ] **Step 5: Run both test files** - Expected: PASS.
- [ ] **Step 6: Commit** `feat(directory_mcp): cached directory and MCP tools`.

### Task 5: Entry script, dependency, ignore rules, docs

**Files:**
- Create: `src/directory_mcp_server.py`
- Modify: `requirements.txt` (add `mcp==2.4.0  # MCPServer API; 1.x used FastMCP`), `.gitignore` (add `directory_mcp_credentials.json`, `directory_mcp_token.json`), `CLAUDE.md` (new item 5 describing the server, its files, `--login`, the `claude mcp add` line, and add `src/directory_mcp/`, `src/directory_mcp_server.py` to the Definition-of-done scope list)
- Test: `tests/test_directory_mcp_server_script.py`

**Interfaces:**
- Consumes: `login`, `load_credentials`, `MissingClientSecrets` (Task 3); `GoogleDirectory` (Task 2); `CachedDirectory`, `build_server` (Task 4).
- Produces: `main(argv: list[str] | None = None, *, run_login: Callable[[], None] | None = None, run_server: Callable[[], None] | None = None) -> int` and module constants `PROJECT_ROOT`, `CLIENT_SECRETS_PATH`, `TOKEN_PATH`. Defaults: `run_login` = `login(CLIENT_SECRETS_PATH, TOKEN_PATH)`; `run_server` = `build_server(CachedDirectory(GoogleDirectory(lambda: load_credentials(TOKEN_PATH)))).run()` (stdio). `if __name__ == "__main__": sys.exit(main())`.

- [ ] **Step 1: Write the failing tests**
  - `test_no_args_runs_server_not_login`.
  - `test_login_flag_runs_login_prints_where_token_saved_and_returns_0` (capsys stdout contains `directory_mcp_token.json`).
  - `test_login_without_client_secrets_prints_how_to_create_them_and_returns_1` (fake `run_login` raises `MissingClientSecrets`; stderr has its message).
  - `test_paths_are_anchored_to_project_root` (`CLIENT_SECRETS_PATH.parent == PROJECT_ROOT`, names as in Global Constraints).
- [ ] **Step 2: Run** - Expected: FAIL.
- [ ] **Step 3: Implement `src/directory_mcp_server.py`; update `requirements.txt`, `.gitignore`, `CLAUDE.md`.**
- [ ] **Step 4: Run `pytest tests/test_directory_mcp_server_script.py -q`** - Expected: PASS.
- [ ] **Step 5: Smoke test stdio** - `python src/directory_mcp_server.py` started via `mcp.Client(StdioServerParameters(...))` from a scratch script: `list_tools` returns three tools; `list_directory_users` without a token returns `is_error` with the `--login` hint.
- [ ] **Step 6: Commit** `feat(directory_mcp): server script, --login, docs`.

### Task 6: Definition of done
- [ ] `ruff check --fix . && ruff format .` - clean.
- [ ] `radon cc -s -n B src/directory_mcp src/directory_mcp_server.py` - nothing listed.
- [ ] `vulture src/directory_mcp src/directory_mcp_server.py tests/test_directory_mcp_*.py` - nothing (add to `ignore_names` only for names the MCP SDK reads by decorator, with a comment).
- [ ] `pytest --cov=src/directory_mcp --cov=src/directory_mcp_server -q tests/test_directory_mcp_*.py` - all green, every new branch covered; then full `pytest -q` - no new failures (the Playwright-Chromium errors in `tests/test_web_toc_page_source.py` are pre-existing).
- [ ] Commit any fixes.
