# CLAUDE.md

## Project
A playground for trying out Google Workspace/Drive APIs and PDF structural parsing. Two
independent tools live here:

1. **Directory/Drive web app** (`app.py`) — FastAPI app with "Sign in with Google" (OAuth2).
   Once logged in, a user can:
   - List all names/emails in the `aot-technologies.com` Workspace directory (People API,
     falls back to Admin SDK Directory API). `GET /api/users` returns it as JSON (`domain`,
     `source`, `active_only`, `count`, `users`; 401 when signed out, 403 with each API's reason
     when refused); `?active_only=true` keeps only accounts the Admin SDK reports neither
     suspended nor archived (403 without Admin SDK access, whichever API listed the users).
     The `/users` page is a shell whose script renders that API's JSON (text via
     `textContent`) and switches between all and active-only (`tests/test_app_users_api.py`).
     With no session cookie, `/api/users` also accepts an `Authorization: Bearer <Google access
     token>` header, and it answers 401 when the Google sign-in has expired.
   - List the subfolders of a fixed Google Drive folder.
   - Cross-check directory users against Drive folder names by fuzzy name match (word-by-word
     similarity, not raw character sequence matching — see `name_similarity` in `app.py` for
     why: naive whole-string matching produced false positives on short names) — surfacing
     users with no matching folder, and folders with no matching active user.

2. **MO Package TOC + Image viewer** (`src/mo_toc/`) — parses
   `MO Package BCBC MRK signed.pdf` into a full hierarchical index (Volume → FrontMatter /
   Division → Part → Section → Subsection → Article → Sentence → Clause → Subclause,
   with each Part's "Notes to Part" → Note nested under that Part as its last child,
   Appendix chain, BackMatter) plus a flat Table/Figure caption index
   and a full embedded-image index — every node carries a page number and a precise
   bounding box. Served as JSON/Markdown (`src/build_mo_toc.py`) and through an
   interactive web viewer (`src/serve_mo_toc.py`) with three tabs: "Table of Contents - Both"
   (the PDF tree driving the PDF page and the matching saved web page side by side, each
   highlighting the clicked location - the web box is measured live from the node's
   `xpath` in the saved page, hugging its rendered text; Figures / Tables / Equations / Text / Images filters
   show or hide those rows — headings always stay, and an image whose row is hidden moves up
   to the nearest row still shown) and "Compare" (PDF vs web images), plus "Image Comparison" (below).
   The tree's ✓/✗ comes from `src/build_comparison.py`: a leaf's text must match the web's
   exactly apart from whitespace, dot glyphs ("•" bullets, unit dots "•"/"·"/"⋅") and the
   site's typing and punctuation conventions it accepts (a typed "---"/"--" is one dash; a
   comma/period at a closing quote and a cited number's or bracketed citation's final period
   don't count - see
   `_UNCOUNTED` in `src/shared/styled_text.py`), and the only formatting checked is bold/italic (each
   node's `emphasis` ranges) - see `ai_docs/2026-09-26-compare-emphasis-design.md`.
   A Note's content is its body after the run-in title; the web's note heading
   (identifier + title) is dropped before comparing, like a sentence's own "1)" marker.
   Tables are paired PDF-to-web by title within their article/note (a table left unpaired
   there pairs across articles on a title no other leftover shares), and their rows/cells
   by content, not by their positional unified number (`src/comparison/row_alignment.py`);
   an empty PDF cell with no web cell in a paired row passes (the site lists only the cells
   a row starts, not the positions a span covers). Images pair by `unified_number` within their
   provision, except where the two sides label a provision's non-table images differently
   (Fig vs Eq) and have as many: those pair in page order (`src/comparison/image_pairing.py`) -
   never across provisions. A PDF image is an equation (`…EqN`) when the tagged PDF's structure
   tree gives it `/Alt (EQUATION)` (`PdfSource.page_image_alts`), whatever its size, caption or
   table; the shape heuristic (`is_equation_shaped`) only decides for untagged rasters, and a
   vector crop is never an equation - one that the shape rule would call a formula (a rule,
   table row or form field) is left unkeyed, neither Eq nor Fig, so it shifts no figure's key.
   `comparison.json`'s `counterparts` records
   every pairing that differs (null = no web counterpart) and the viewer's web highlight
   follows it (`webLocationFor` in `both_view.mjs`). Its `reasons` say why each failed text
   item or image differs - the differing stretches with context and their kind, or which
   words' bold/italic differ (`src/comparison/reasons.py`, `difference.py`) - shown in the
   viewer's "Why it differs" box above the web page when a ✗ item is selected
   (`reason_view.mjs`).
   See `ai_docs/2026-09-20-mo-toc-viewer-design.md` for the full design.
   A second, independent index (`src/web_toc/`, `src/build_web_toc.py`) is sourced from the
   BC Building Code website instead of the PDF, and feeds the viewer's web side.
   It is built in two steps (see `ai_docs/2026-09-25-web-toc-local-scrape-design.md`):
   `src/build_web_pages.py` is the **only** step that touches the network — it caches the
   site's navigation tree + every content JSON under `output/web_source/` (with
   `snapshot.json` recording the version/effective date), renders each of the site's own
   reading pages in headless Chromium (Playwright, many tabs concurrently) scrolled until every
   table row the JSON lists has lazy-loaded (long tables load 120 rows per scroll; the run
   exits non-zero if a table stays short), saves its `main.ui-ContentPanel` to
   `output/web_pages/<citation>.html`, mirrors every stylesheet/font/image under
   `output/web_pages/assets/` (plus `site-nav.css`), downloads figures to `output/web_images/`,
   then renders every equation from the site's own mathml (latex as a fallback) cached in the
   content JSON, through headless MathJax, to a PNG
   (`output/web_images/equations/` and `output/web_pages/assets/equations/`), rewrites each
   saved page to show those PNGs in place of MathJax, and measures the pages into
   `output/web_pages/<citation>.layout.json` (once the page's web fonts have loaded -
   measured in the fallback font, text wraps differently and every bbox below drifts;
   `--measure-only` re-runs just this step, offline, over the pages already saved). Each equation becomes an `images` entry with
   `kind: "equation"` (figures are `kind: "figure"`), keyed `…EqN`, for comparing with the
   PDF's formula images. `src/build_web_toc.py` then runs **offline**:
   structure/numbering from the cached JSON (read as of the snapshot date — revised items
   carry dated `revisions`), and each node's rendered text plus
   `location: {page_file, xpath, bbox}` from the layout files. Every `xpath` starts at the
   saved page's content panel `/html/body/main/div/main` and every `bbox` is CSS px from that
   panel's top-left corner, so the PDF page and the saved HTML can be shown side by side.
   Subsection/article views are cut from their section page the way the site
   does it, so only ~136 pages are scraped. Both indexes key every node by `unified_number`
   (built from the code's own numbering, identical in both files for the same node); heading
   nodes also carry a `heading` field with the literal heading words, e.g. `Part 1`.
   The site's navigation stops at Appendix D itself, so its sections/subsections/articles and
   numbered paragraphs (as Sentences) are built from its content JSON
   (`src/web_toc/parsing/appendix_extractor.py`), numbered like the PDF (`AppD.D-1.1.1`);
   a Sentence's lettered list items are its Clauses, which have no ids on the site, so the
   layout pass lists them under their paragraph and they are cited by position (`<para>.li2`) - a
   Clause's own nested items are its Subclauses (`<para>.li2.li1`).

A standalone CLI companion, `src/check_directory_access.py`, checks (outside the web app) 
whether a given account can list the Workspace directory via the People API vs. the Admin SDK,
and prints which path works and why.

3. **AOT Pulse JIRA backlog** (`src/jira_backlog/`, `src/create_jira_backlog.py`) — creates the
   AOT Pulse epics and their stories in JIRA project `AUBM` through the REST v3 calls in
   `JIRA.postman_collection.json` (basic auth, account email + API token). Sources live in
   `AOTPulse Specs/`: the epics document's 15 epics and their story tables, plus each
   spec-kit `spec.md` - the spec an epic formalizes goes in its description, and the 002-012
   list/detail enhancements (absent from the epics document) become stories of their module's
   epic (`domain/aot_pulse_links.py`). Settings come from `jira_config.toml` (git-ignored; see
   `jira_config.example.toml`) or `JIRA_URL`/`JIRA_USERNAME`/`JIRA_API_TOKEN`/`JIRA_PROJECT_KEY`.
   `--dry-run` writes the request bodies to `output/jira_backlog_preview.json` without calling
   JIRA; a real run records every created key in `output/jira_backlog_state.json`, so a re-run
   skips what exists (delete an entry to re-create that issue).

4. **LLM visual image comparison** (`src/llm_compare/`, `src/build_llm_comparison.py`) — a second
   opinion on the PDF/web image pairs the perceptual hash scores below 90% (`hash_match_percent`),
   read from `output/` (`bcbc_pdf.json`, `bcbc_web.json`, `comparison.json`). Each pair is
   flattened/trimmed/scaled down (`max_edge`), batched by pair count and token budget, judged by a
   multimodal Gemini model through DSPy (async, rate-limited by RPM/TPM; 429s, 5xx, timeouts and
   dropped connections - dspy 3.4's `LMRateLimitError`/`LMServerError`/`LMTimeoutError`/
   `LMTransportError`, mapped in `map_litellm_error` - back off and retry, a provider
   `retry_after` capped at `retry_max_delay`; each request is bounded by
   `request_timeout_seconds`, default 120, since dspy's own wait is 600 s) as IDENTICAL / DIFFERENT with reasons, and cached
   in `llm_compare/cache.json` so a re-run makes no calls. Output per call is capped by
   `max_output_tokens` (thinking included; must cover `output_tokens_per_pair` x
   `max_pairs_per_call` plus thinking headroom; `reasoning_effort`, default `"low"`, cuts the
   model's thinking - gemini-3.8-flash rejects `"minimal"`/`"off"`, `""` restores its default
   thinking), and the tokens of an answer that fails to parse
   are still counted. Pairs the hash settles, skipped pairs and web-only images still get a row.
   `output/llm_image_report.html` lists every image with its verdict, tokens and cost (this run's
   and the cumulative cost of every verdict, cached ones included). A run also times itself
   (injectable `JudgeDeps.clock`): scoring vs judging seconds, each completed call's model time
   (limiter waits excluded), shown as a terminal `time:` line, in the report header/JSON and per
   row (`call_seconds`); only a normal run writes the HTML report, `--calibrate` just prints its
   table (with per-variant elapsed time) and where it saved `calibration.json`. The report links
   each image to its PDF page (`--pdf`, `#page=N`) and to its element in the saved web page
   (exact id, else the nearest enclosing dotted-prefix id; `domain/anchors.py`, `output/links.py`).
   Ctrl-C cancels in place:
   finished verdicts are kept and cached, unfinished pairs become ERROR rows, exit 130.
   `--dry-run` prints the plan (with a rough, guessed time) with no API call, `--limit N` tries N pairs, `--calibrate N`
   prints the recommended `max_edge` (put it in `llm_compare_config.toml` yourself) and the
   estimated vs actual input tokens with a suggested `token_scale` when the estimate is more
   than 15% off (a setting that judged too few pairs also prints its first, key-scrubbed error);
   `--source-dir`/`--env-file` let a worktree read the main checkout's
   `output/` and `.env`. `GEMINI_API_KEY`/`GEMINI_MODEL` come from the environment or `.env`;
   other settings from `llm_compare_config.toml` (see `llm_compare_config.example.toml`); both
   files are git-ignored. Spec `docs/superpowers/specs/2026-10-12-llm-image-compare-design.md`,
   plan `docs/superpowers/plans/2026-10-12-llm-image-compare.md`.
   The viewer's third tab, "Image Comparison", shows `output/llm_image_compare.json` (read-only: the
   script still writes it; `/api/llm-comparison` re-reads the file on every request and the tab
   re-fetches each time it is opened, `/api/llm-image/<path>` serves images from under `output/`;
   a missing file shows "Run src/build_llm_comparison.py first"; helpers in `llm_compare_view.mjs`).

5. **Directory MCP server** (`src/directory_mcp/`, `src/directory_mcp_server.py`) — lets Claude
   query the company directory over MCP (`https://localhost:8443/mcp`, bound to 127.0.0.1). It is
   its own OAuth server, signing the user in through Google and calling the web app's
   `/api/users` with their Google token: Claude never talks to Google or receives a Google token,
   only this server's own. Tools: `list_directory_users`, `search_directory_users`,
   `get_directory_user` (each takes `active_only`). Setup, in order:
   `pip install -r requirements.txt` (for `mcp`); once per machine,
   `brew install mkcert` and `mkcert -install` (asks for the Mac password; without it the browser
   warns on `https://localhost:8443` during sign-in); `mkdir -p certs && mkcert -cert-file
   certs/localhost.pem -key-file certs/localhost-key.pem localhost 127.0.0.1` (plain `mkcert`
   would write `localhost+1.pem`; `certs/` is git-ignored); add the redirect URI
   `https://localhost:8443/oauth/google/callback` to the Web client of `credentials.json`; run the
   web app (`source start.sh`, which stays in the foreground) and, in a second terminal after
   `source venv/bin/activate`, `python src/directory_mcp_server.py`; `claude mcp add --transport
   http aot-directory https://localhost:8443/mcp`; start Claude with
   `NODE_EXTRA_CA_CERTS="$(mkcert -CAROOT)/rootCA.pem"` set; sign in from `/mcp`.
   `DIRECTORY_MCP_PUBLIC_URL` (https on localhost or 127.0.0.1, with a port) and `APP_BASE_URL`
   (default `http://localhost:8000`; https, or http on loopback only, since it receives the
   Google token) come from the environment. Everything is in memory, so a restart means
   signing in again. Client registration is open, so only loopback redirect URIs are accepted: do
   not loosen that without a per-client consent page or a browser-bound cookie. Replaying a used
   refresh token does not end the session - revisit before any hosting. uvicorn's access log stays
   off, since it would record Google's one-time code from the callback URL.

## Folder structure
- `app.py` — the FastAPI app; stays in the project root (its own entry point).
- `src/` — Python modules and scripts. `mo_toc/` is the main indexing library (see item 2 above).
  `check_directory_access.py` is a standalone CLI tool (see below). All scripts anchor their
  file paths (credentials, token, PDF, output) to the project root via
  `Path(__file__).resolve().parent.parent`, not the current working directory, so they run
  correctly regardless of where they're invoked from.
- `web_toc/` — the BC Building Code website indexing library (mirrors `mo_toc/`'s
  domain/parsing/output split), sourced from `https://dev.buildingcode.gov.bc.ca` rather
  than a local PDF. `build_web_pages.py` snapshots the site locally; `build_web_toc.py`
  builds the index offline from that snapshot.
- `shared/` — small pure-function helpers with no dependency on either indexing
  library, shared between `mo_toc/` and `web_toc/` (currently just the unified
  document-level numbering algorithm used by both `build_mo_toc.py` and
  `build_web_toc.py`).
- `data/` — input source files, e.g. `MO Package BCBC MRK signed.pdf`, `bcbc_2024.pdf`.
- `output/` — everything a program run produces. Regenerated by re-running the producing
  script; safe to delete and rebuild.
- `ai_docs/` — Markdown written by Claude directly as part of analysis or solution-building
  (design notes, reports) — distinct from `output/`, which is only ever machine-generated by
  running a script.
- `Archive DO NOT Refer/` — retired code and its generated output from before the
  2026-09-20 rewrite (`bcbc_mo_index.py`, `bcbc2024_index.py`, `extract_figures.py`,
  `extract_figures_2024.py`). Not imported by anything active — kept for historical
  reference only, per its name: do not import from or copy logic out of it into new work.
- Root also holds: `credentials.json` / `token.json` / `.env` / `llm_compare_config.toml` (OAuth
  secrets and the Gemini key/settings — git-ignored, never commit these), `requirements.txt`,
  `Readme.md`.

## Setup
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Run the web app (needs a Web-application-type OAuth client in Google Cloud Console with
redirect URI `http://localhost:8000/auth/callback`, downloaded as `credentials.json`):
```bash
export SESSION_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
python -m uvicorn app:app --reload
```

Run the directory-access CLI check (needs a Desktop-app-type OAuth client, separate
`credentials.json` from the web app's):
```bash
python src/check_directory_access.py
```

(Legacy PDF indexers and figure extractors are archived in `Archive DO NOT Refer/`.)

## Workflow
- TDD, strictly: failing test → minimum code to pass → refactor. Never weaken or delete an
  existing test to make a build pass.
- Always outline a step-by-step plan before making multi-file modifications.
- Fan out subagents for independent, context-heavy work (e.g. research, log searching, one
  agent per code section being changed).

## Code standards
- Clean Architecture + SOLID: keep domain/business logic (fuzzy matching, PDF structural
  classification) free of HTTP, OAuth, file I/O, and PDF-library specifics. Inject
  dependencies through small, role-specific interfaces rather than instantiating concrete
  classes inline.
- Functions ≤20 executable lines, cyclomatic complexity ≤6, nesting ≤2 levels. Guard clauses
  and early returns over nested `if/else`.
- Intent-revealing names. No speculative abstractions, unused wrappers, or phantom layers.
- Tests cover boundaries, empty/null, and expected exceptions — not just happy paths.

## Definition of done
Run these and fix everything they report before calling a task complete:

1. `ruff check --fix . && ruff format .`
2. `radon cc -s -n B .` — refactor anything graded C or worse
3. `vulture .`
4. `pytest --cov=.` — all green, new branches covered

Wired up via `pyproject.toml` (ruff config, pytest config with a `slow` marker for the
real-1685-page-PDF integration tests) and the `tests/` suite, scoped to the new work —
`src/mo_toc/`, `src/build_mo_toc.py`, `src/serve_mo_toc.py`, `src/web_toc/`,
`src/build_web_toc.py`, `src/build_web_pages.py`, `src/comparison/`, `src/build_comparison.py`,
`src/shared/`, `src/jira_backlog/`, `src/create_jira_backlog.py`, `src/llm_compare/`,
`src/build_llm_comparison.py`, `src/directory_mcp/`, `src/directory_mcp_server.py`, and `tests/`
(including
`tests/js/`, the viewer's pure JS helpers, run by `node --test` from `tests/test_viewer_js.py`)
— not the whole
repo: `app.py`, `src/check_directory_access.py`, and `Archive DO NOT Refer/` are legacy/
archived and intentionally exempt from this checklist. Apply the checklist to any of those
only if/when they're actually touched, not retroactively.

## Verification commands (quiet flags)
- Python: `pytest -q`

## New code or enhancements
- This is a git repo now. Create a new git worktree for any source code change (use skill
  `superpowers:using-git-worktrees` to manage work in the worktree), open a PR to merge back
  to main, then delete the worktree, local branch, and remote branch after merge
  (`git branch -d <branch-name>` and `git push origin --delete <branch-name>`). This is
  exactly the workflow the `mo_toc` viewer work used.

## Working notes
- A real test suite (1011 tests — 993 by default plus 18 `slow` — before the LLM image
  comparison, whose `tests/test_llm_compare_*.py` + `tests/test_build_llm_comparison.py` add 422:
  421 by default plus 1 `slow`) covers `src/mo_toc/`,
  `src/web_toc/`, `src/comparison/`, `src/shared/`, `src/llm_compare/`, the
  `build_*.py`/`serve_mo_toc.py` scripts and the viewer's JS. `pytest -q` skips the slow real-PDF tests (`addopts` deselects them);
  `pytest -m slow` runs only them, `pytest -o addopts="" -q` runs everything (~6 min). WARNING:
  `tests/test_llm_compare_live.py` is slow-marked too - with `GEMINI_API_KEY`/`GEMINI_MODEL` and a
  built `output/` present, both of those commands spend real API money. The OLD
  exploratory scripts
  (`app.py`, `src/check_directory_access.py`) predate that and were built as ad hoc work,
  verified by direct execution (`py_compile`, sample runs on page/data subsets before a full
  run) rather than automated tests; they're now archived-equivalent in spirit even though
  `app.py` and `check_directory_access.py` themselves still live at their original paths.
  The Workflow/Code standards/Definition of done above are the bar for new work going
  forward; they don't retroactively apply to what's already there unless it's being touched
  anyway.
- `src/equation_export/` - an earlier, standalone LaTeX-export experiment that fetched the site's
  `equation-map.json` directly and was never wired into `web_toc`/`comparison` - was retired once this
  work found the same latex/mathml already sitting in the content JSON `build_web_pages.py` caches, and
  ported the module's one load-bearing piece, MathJax headless rendering, into
  `src/web_toc/parsing/equation_renderer.py` (see
  `docs/superpowers/specs/2026-10-12-equation-image-extraction-design.md`). Its real-mathml slow test
  moved to `tests/test_web_toc_equation_renderer.py`; `matplotlib` left `requirements.txt` with it.
  Test count after the equation-image work (2026-10-13): 1562 collected - 1530 by default plus 32
  `slow`. The 14 real-Chromium tests in `tests/test_web_toc_equation_renderer.py` are slow (they fetch
  MathJax from cdnjs); `tests/test_web_toc_equation_renderer_wiring.py` covers the render wiring with
  Playwright faked, in the default suite.
- Equation images: on the web side each equation is rendered by headless MathJax from the content JSON's
  mathml (then latex, then plainText) of its node, once per key `<owner>.<node id>`, mapped to the unified
  `…EqN`; the PNG is of the padded target, not the inline `mjx-container`, which cut tall fractions.
  On the PDF side the `/Alt (EQUATION)` tag decides (2026-10-13, on the same web inputs): PDF Eq
  103 -> 131 (129 tagged + 2 untagged rasters), decorative 38 -> 0, keys in common with the web's
  133 equations 84 -> 129 (web-only: AppC.Eq3/4, B.4.1.8.2.Eq3/4; PDF-only: B.A-9.23.3.1.(2).Eq1/2 -
  see the discrepancies report). Equations passing 53 -> 56 of the PDF's (55 against fresh web
  renders): of the 73 failures among the 129 shared keys, 51 are the site's "[f]" MathJax errors
  (the other 2 of the 75 are the PDF-only pair). The 17 vector crops the shape rule had keyed Eq
  are left unkeyed (keying them FigN would have shifted 71 of B.9.23.13.7.'s figure keys, from one
  rule on p895, and dropped figures passing to 352): figures pass 395 / fail 90 -> 83,
  every Fig key unchanged except the 7 tagged formulas formerly keyed Fig (B.4.1.6.5.Fig2/4,
  B.4.1.6.10.Fig2-5, B.4.1.6.12.Fig1) and the 3 figures after them in those provisions.
  A stacked-vector-fragment merge (`merge_equation_fragments`) was built, measured a no-op on this
  PDF (no formula in it is vector-drawn) and, since a vector crop can never be keyed Eq, could
  only drop figures from numbering - so it was removed: no PDF's vector-drawn formula becomes Eq.
- `build_web_pages.py`'s scrape can lose equations: the live site sometimes renders a page with
  some `.equation-block`s missing (stable within a load, different between loads - Part 4.1 gave
  60 or 91 of 91), and nothing checks the count against the content JSON's `[EQ:…]` markers, so a
  run can drop equations (and shift later `…EqN` keys) silently. Check the PNG count per page
  against `output/` after a re-scrape.
- Prefer testing a small sample first for anything that processes the full 1685-page PDF or
  the full Workspace directory, before running it against the whole thing.
- `output/` is shared by every session, so measure a change in a scratch directory instead:
  symlink `bcbc_web.json`, `web_pages/`, `web_source/` and `web_images/` from `output/` into it,
  run `src/build_mo_toc.py --output-dir <dir>` then `src/build_comparison.py --output-dir <dir>`
  (a few minutes), and compare against a baseline built from `main` on the same inputs. Copy
  the result into `output/` only after the PR merges. A web-side change re-measures a copy of
  `web_pages/` offline (`src/build_web_pages.py --measure-only --output-dir <dir>`, ~20 s)
  before `src/build_web_toc.py --output-dir <dir>`.
- Compare builds per table (pass/fail counts), not per unified number: rows pair by content, so
  when a table gains or loses rows its later rows renumber and a per-key diff shows false losses.
- The PDF is the marked-up (MRK) edition: revised words are underlined with short horizontal
  rules, so inside a table only a rule that runs column edge to column edge is a row boundary
  (`_is_row_rule` in `table_extractor.py`).
- Most comparison failures left are the website's own differences (reference wording, standard
  designations, punctuation, bold/italic, the 3.9/3.10 swap, Table C-2), documented with counts
  in `ai_docs/2026-09-27-site-discrepancies-report.md` - check there before chasing a failure.
- Image comparison (`src/comparison/image_similarity.py`): a figure scores the better of the plain
  8x8 phash and a 16x16 "ink" phash (`src/image_compare/parsing/ink_hash.py` - ink vs paper, a
  surrounding frame stepped inside), which sees past the marked-up PDF's heavier lines and green MRK
  frames; a figure both hashes miss still passes when its ink correlates >= 0.83 at 24x24
  (`src/image_compare/analysis/ink_correlation.py` - 9.23.13.7.'s ~40px framed house rasters);
  an equation keeps the plain phash. An equation the site shows a MathJax error in
  ("[f]..." in its alt text) fails; one whose pixels miss still passes when Tesseract's reading of
  the PDF formula matches the site's formula text (`src/comparison/equation_text.py`,
  `formula_ocr.py`). Tesseract is optional (`brew install tesseract`); without it equations are
  compared by pixels alone. It reads single-line formulas well and stacked fractions/sums badly. To judge a change to it, score a labelled set - the
  passing pairs plus eyeballed false positives, the eyeballed real differences, and every
  same-owner pair whose web `src` differs - and accept only what passes more of the first without
  more of the others.
