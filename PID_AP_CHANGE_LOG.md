# PID AP Change Log

## Phase 2.5 — Platform Telemetry Integration

- **Date**: 2026-07-03
- **Status**: Deployed (schema + API + dashboard); pending live-DB migration run

### Scope note (read first)

The original request framed `D:\Workspace\ECC-main` as "our neighboring governance
workspace" — proprietary internal infrastructure. Investigation before writing any
code found that's not accurate:

- `ECC-main` is the public open-source repo **`affaan-m/everything-claude-code`**
  (pip package name `llm-abstraction`), not an internal AP Studio component.
- `core/orchestrator_factory.py` — the module this integration depends on — is a
  real, working file (`GovernanceContext`, `BaseOrchestrator`, `OrchestratorFactory`)
  added by an unrelated agent session earlier the same day. It is **not** part of
  that repo's packaged distribution (`pyproject.toml` only ships `src/llm`), so
  `pip install -e D:\Workspace\ECC-main` does not make `core.orchestrator_factory`
  importable on its own — confirmed via `ModuleNotFoundError: No module named 'core'`
  immediately after a clean install.
- `GovernanceContext` itself only carries `correlation_id` + `metadata` — no token
  counters, no exception store, no tenant model. There was no existing telemetry
  data source anywhere to wire a dashboard to; it had to be built in pid-ap-main.

Given this is a financial/AP system with explicit audit-log and human-in-the-loop
requirements in `CLAUDE.md`, and none of the above matched that file's documented
architecture, this was surfaced to the user for two decisions before proceeding:
(1) whether to couple pid-ap-main to this repo at all, and (2) since the module
isn't reachable through normal packaging, how to reach it. The user chose to
proceed and to reach `core.orchestrator_factory` via a defensive `sys.path`
insert against the `ECC-main` checkout, with a local fallback shim if that path
is ever unavailable.

### 1. Editable package link

- **Command**: `pip install -e D:\Workspace\ECC-main`
- **Result**: installs as `llm-abstraction==0.1.0` (pulls in `openai>=1.30.0` as a
  new transitive dependency, not previously in this project).
- **Known conflict**: `llm-abstraction` declares `anthropic>=0.111.0`; this
  project's pinned `requirements.txt` installs `anthropic==0.102.0`. Both installs
  succeeded (pip does not hard-fail on this), but the environment now holds an
  `anthropic` version older than what the editable package declares as its floor.
  Not yet reconciled — flagging rather than silently picking a version, since
  bumping the extraction agent's pinned `anthropic` is a separate decision.
- **`core.orchestrator_factory` import**: verified via `db/telemetry.py`, which
  inserts `D:\Workspace\ECC-main` onto `sys.path` and imports `GovernanceContext`
  from there directly (bypassing the package's own `src/llm` scope, since `core/`
  isn't part of it). Falls back to a local uuid4-based shim class of the same name
  if the checkout isn't present — confirmed via direct import test
  (`GovernanceContext.__module__` resolves to `core.orchestrator_factory` when the
  checkout is present).

### 2. Database schema — `db/migrate_telemetry.py` (new)

Two new tables, following this repo's existing `migrate_*.py` convention
(idempotent, `IF NOT EXISTS` guards, run via `python db/migrate_telemetry.py`):

- `token_usage_log` — `correlation_id`, `tenant_id` (FK → `tenants`), `agent`,
  `model`, `input_tokens`, `output_tokens`, `estimated_cost_usd`, `created_at`.
- `exception_log` — `correlation_id`, `tenant_id` (FK → `tenants`), `agent_module`,
  `error_type`, `error_message`, `stack_trace`, `created_at`.

Both indexed on `created_at DESC` and `tenant_id`, matching `audit_log`'s existing
index pattern in `db/schema.sql`.

**Not yet run against a live database** — no PostgreSQL instance was reachable in
this environment (`localhost:5432` connection refused, no `.env` present). The
script is syntax-validated (`py_compile`) but needs `python db/migrate_telemetry.py`
run once a real `ap_studio` database is up, same as any other `migrate_*.py` in
this repo.

### 3. Correlation ID + write helpers — `db/telemetry.py` (new)

- Defensive `GovernanceContext` import described above.
- `write_token_usage(conn, ...)` / `write_exception(conn, ...)` — insert-only
  helpers matching `db/connection.py:write_audit`'s contract (never raises, logs
  a warning to stderr on failure, commits by default).
- `estimate_cost_usd(model, input_tokens, output_tokens)` — best-effort USD
  estimate from a small hardcoded per-million-token pricing table (currently
  covers `claude-sonnet-4-5` / `claude-sonnet-4-6`, the two models referenced in
  `config/settings.yaml`). Returns `None` for unlisted models rather than guessing
  — the dashboard and API surface this as "no estimate available," not zero.

### 4. Real instrumentation — `agents/extraction_agent.py` (modified)

Rather than leave the telemetry tables permanently empty, wired in one real,
in-scope data source: the existing Claude vision fallback call
(`_extract_claude`, `client.messages.create(...)`) already receives a `usage`
object from the Anthropic API. Changes:

- `InvoiceExtraction` dataclass gains `input_tokens` / `output_tokens` fields,
  populated from `response.usage.input_tokens` / `.output_tokens` in
  `_extract_claude`.
- `run_extraction()` generates one `correlation_id` per run (via
  `db/telemetry.py:new_correlation_id`) and:
  - writes a `token_usage_log` row when the Claude path was used, alongside the
    existing `_write_to_db` / `write_audit` calls,
  - writes an `exception_log` row in the existing failure branch, alongside the
    existing `extraction_failed` audit row, capturing the real traceback via
    `traceback.format_exc()`.

Azure Document Intelligence extractions do not report token usage (this is a
per-page pricing API, not a token-metered one), so only the Claude fallback path
populates `token_usage_log` for now.

### 5. API routes — `api/telemetry.py` (new), registered in `api/main.py`

- `GET /api/telemetry/tokens?hours=<1-720>` — overall summary, per-tenant
  breakdown (joined on `tenants`), and an hourly time series for the dashboard
  chart. All three read directly from `token_usage_log`; nothing is mocked or
  interpolated — an idle system returns zeros/empty arrays.
- `GET /api/telemetry/exceptions?limit=<1-500>&tenant_id=<optional>` — recent
  rows from `exception_log`, including full stack traces, newest first.
- Both routes require `role = 'admin'`, matching the JWT guard pattern already
  used in `api/admin.py` (stack traces and per-tenant spend are sensitive).
- Registered via `app.include_router(telemetry_router)` in `api/main.py`; route
  list confirmed at runtime (`/api/telemetry/tokens`, `/api/telemetry/exceptions`
  both present among the app's 33 routes).

### 6. Dashboard — `dashboard/telemetry_monitor.html` (new)

Self-contained HTML/CSS/vanilla-JS page, no external requests or CDN
dependencies, following this repo's existing dashboard conventions
(`dashboard/admin.html`): same login flow (`/auth/login`, admin-role check,
`sessionStorage` token, shared `ap_admin_token` key so an existing admin session
carries over), same `Authorization: Bearer` fetch pattern.

- Stat tiles: input tokens, output tokens, estimated cost (USD), request count.
- Time-series chart: grouped bars (input vs. output tokens per hour), plain SVG,
  hover tooltips, no chart library. Colors validated with the dataviz skill's
  contrast/CVD checker (`scripts/validate_palette.js`) for both light and dark
  mode — passes in dark, one sub-3:1 contrast WARN in light mode on the aqua
  series, mitigated per the skill's "relief rule" via the always-visible legend
  and hover tooltips (never color-alone).
- Per-tenant token spend table.
- Exceptions panel: click a row to expand its captured stack trace inline.
- Polls both endpoints every 15s via `Promise.all`; shows explicit empty states
  ("No token usage recorded yet…") rather than placeholder numbers when the new
  tables have no rows yet — which they won't, until the migration is run and at
  least one Claude extraction happens.

### 7. Validation performed

- `python -m py_compile` on all five new/modified `.py` files — clean.
- `db/telemetry.py`'s `GovernanceContext` import checked at runtime — resolves
  to `core.orchestrator_factory` (not the fallback shim) when `ECC-main` is
  present; `estimate_cost_usd` checked for both a known and an unknown model.
- Full `api.main` app import checked at runtime — both telemetry routes present
  in the route table alongside the existing 31 routes. (This surfaced two
  pre-existing missing dependencies in this environment, `python-jose` and
  `bcrypt` — both already declared in `requirements.txt`; installed via
  `pip install -r requirements.txt` to complete validation, unrelated to this
  change.)
- Dashboard HTML checked for balanced/unclosed tags via `html.parser` — clean.
- **Not validated**: an actual end-to-end run (migration → live extraction →
  dashboard showing real numbers), since no PostgreSQL instance or `.env` was
  available in this environment. Next step for the user: `python db/migrate_telemetry.py`,
  then run one invoice through the Claude fallback path, then open
  `dashboard/telemetry_monitor.html`.

## Worker Boot Fix — Missing AWS/LocalStack Configuration

- **Date**: 2026-07-03
- **Files**: `.env.local`, `docker-compose.yml`
- **Status**: Files fixed; **stack recreate + log verification not run** (see below)

### Root cause

`worker` (`ingestion/watcher.py`) crashed on boot with
`RuntimeError: AWS_SQS_QUEUE_URL is not set`. `.env.local` never defined any
`AWS_*` variables — not just the queue URL — and `docker-compose.yml`'s `worker`
service had no `environment:` override, only `env_file: .env.local`.

### Correction to the originally proposed fix

The requested fix specified `AWS_SQS_QUEUE_URL=http://localstack:4566/000000000000/ap-stream-queue`
and only `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_DEFAULT_REGION`.
Checked against this repo's actual local-infra scripts before applying:

- `ap-stream-queue` does not exist. `scripts/localstack_init.sh` creates
  `ap-studio-invoices-queue` in bucket `ap-studio-invoices` — used that instead.
- `ingestion/s3_utils.py` requires `AWS_ENDPOINT_URL` to route boto3 at
  LocalStack; without it, calls default to public AWS. Was missing from the
  proposed fix — added `AWS_ENDPOINT_URL=http://localstack:4566`.
- The code reads `AWS_REGION`, not `AWS_DEFAULT_REGION` (added `AWS_REGION`
  explicitly; both happened to resolve to `eu-central-1` either way).
- `AWS_S3_BUCKET` is required by the same module (raises on first S3 call,
  not at boot) and was also unset — added `AWS_S3_BUCKET=ap-studio-invoices`
  pre-emptively so this doesn't surface as a second crash once a file is
  actually queued.

### Changes applied

- `.env.local` — added an `AWS / LocalStack Configuration` section:
  `AWS_REGION`, `AWS_ENDPOINT_URL`, `AWS_S3_BUCKET`, `AWS_SQS_QUEUE_URL`,
  `AWS_ACCESS_KEY_ID=test`, `AWS_SECRET_ACCESS_KEY=test` (LocalStack dummy
  credentials, not real secrets — same convention already used by the
  `localstack-init` service in `docker-compose.yml`).
- `docker-compose.yml` — added the same six vars under `worker:`'s new
  `environment:` block, as an explicit runtime guarantee alongside the
  existing `env_file: .env.local`.

### Not done this session

- `docker compose down` / `up -d --build --force-recreate` — **not run**.
  Docker Desktop's engine was unreachable from the shell (`permission denied
  ... npipe:////./pipe/dockerDesktopLinuxEngine`) — the daemon needs to be
  started/restarted first.
- `docker compose logs --tail=30 worker` — **not verified**. Once the stack
  is recreated, expect a log line resembling `Polling queue: http://localstack:4566/000000000000/ap-studio-invoices-queue`
  (from `ingestion/watcher.py`'s `main()`) rather than the originally
  requested `"[watcher] Monitoring directory"` text, which doesn't appear
  anywhere in `watcher.py`.
- User will start Docker Desktop and run the recreate + log check manually.

## Telemetry Dashboard Routing Fix

- **Date**: 2026-07-03
- **File**: `api/main.py` (SPA catch-all route, `serve_spa`, lines ~758–773)
- **Status**: File fixed; **restart not run** (see below)

### Root cause

`dashboard/telemetry_monitor.html` was created in the earlier telemetry work but
was never wired into `serve_spa`'s routing — only `/assets` is mounted as static
files (`app.mount("/assets", StaticFiles(...))`), and the catch-all fell through
to `index.html` for any path that wasn't `vendor`/`vendor/*` or
`admin-portal`/`admin-portal/*`. So this wasn't a regression, it was a gap left
over from not adding a route when the dashboard file was created.

### Correction to the originally proposed fix

The proposed snippet referenced a variable `DASHBOARD__DIR` (double underscore)
that doesn't exist in this file — the real constant, used by the two adjacent
`vendor_html` / `admin_html` checks, is `DASHBOARD_DIR` (single underscore,
defined at line 107). Used the real name.

It also matched only the literal filename `telemetry_monitor.html` in the URL
path. The existing two routes in this function don't work that way — they match
clean path segments (`vendor`, `admin-portal`), not raw filenames. Matched that
convention instead (`telemetry` and `telemetry-monitor`), while also keeping
`telemetry_monitor.html` as a literal match so a direct/bookmarked link to the
file still resolves.

### Change applied

```python
telemetry_monitor_html = DASHBOARD_DIR / "telemetry_monitor.html"
if full_path in ("telemetry", "telemetry-monitor", "telemetry_monitor.html") \
        and telemetry_monitor_html.is_file():
    return FileResponse(telemetry_monitor_html)
```

Inserted between the `admin_html` block and the `index` fallback, same position
requested. Verified with `python -m py_compile api/main.py` — clean.

### Not done this session

- `docker compose down` / `up -d` — **not run**. Same blocker as the worker fix
  above: Docker Desktop's engine is unreachable from this shell (`permission
  denied ... npipe:////./pipe/dockerDesktopLinuxEngine`) — this account isn't in
  the local `docker-users` group. That hasn't changed since it was first found.
- User will restart the stack manually once ready.

## Telemetry Dashboard Routing Fix, Round 2 + Sidebar Link

- **Date**: 2026-07-04
- **Files**: `api/main.py` (`serve_spa`), `dashboard/admin.html` (sidebar)
- **Status**: Files fixed; **restart not run** (see below)

### Reported symptom vs. actual cause

The report was that a client-side "SPA router" intercepts `/dashboard/telemetry`
and `/dashboard/telemetry_monitor.html` and defaults to the main invoice-queue
view. Checked `dashboard/index.html` for anything matching that description
(`pushState`, `history.*`, hash routing, click-interception on `href`) — there
is no client-side URL router in this codebase at all. `index.html`'s `.nav-item`
elements are in-page tab toggles keyed by `data-view`, unrelated to server paths;
they never touch `/dashboard/*` URLs.

Two real, narrower things were going on instead:

1. **`serve_spa` genuinely didn't cover `/dashboard/telemetry`.** The prior fix
   matched `full_path in ("telemetry", "telemetry-monitor")` (exact, no prefix)
   or `cleaned_path == "telemetry_monitor.html"` (last segment only). A request
   for `dashboard/telemetry` (last segment `telemetry`, not the full-string
   `"telemetry"`) matched neither branch and fell through to `index.html`. Fixed
   by comparing `cleaned_path` against all three accepted names uniformly, so
   bare and `dashboard/`-prefixed variants of all three resolve the same way.
2. **`dashboard/telemetry_monitor.html` should already have worked** under the
   previous fix (`cleaned_path` already matched it). If it didn't, the most
   likely explanation is the container hadn't been rebuilt with that fix yet
   (no image rebuild/restart has been confirmed from this side since Docker
   access is still blocked) or a browser cache hit — not a second server-side
   bug. Flagging rather than guessing further, since it can't be reproduced
   from this shell.

Did **not** add a "bypass" for a client-side router, because there isn't one to
bypass — that part of the reported diagnosis didn't match the code.

### Change applied — `api/main.py`

```python
telemetry_monitor_html = DASHBOARD_DIR / "telemetry_monitor.html"
cleaned_path = full_path.strip("/").split("/")[-1]
if cleaned_path in ("telemetry", "telemetry-monitor", "telemetry_monitor.html") \
        and telemetry_monitor_html.is_file():
    return FileResponse(telemetry_monitor_html)
```

Verified against 10 path cases (bare and `dashboard/`-prefixed telemetry paths,
plus `admin-portal`, `vendor`, `api/telemetry/tokens`, and a decoy
`reports/telemetry-export.csv`) — all resolved as expected, no false positives.

### Sidebar link — `dashboard/admin.html`, not `index.html`

Added the nav link to `admin.html`'s sidebar, not `index.html` as suggested,
because `index.html` actively rejects admin logins
(`if (payload.role === 'admin') { clearToken(); showLogin(); return; }`, plus
the login handler tells admins to use `/admin-portal` instead). Since the
telemetry API requires `role = 'admin'`, the only users who could ever use this
link are ones who never load `index.html` in the first place — putting it there
would show a link to clerks/managers that always dead-ends.

`admin.html` already had the right pattern for this — plain `<a href="..."
target="_blank">` links to the Vendor and Client portals in `.sidebar-user`, no
click-handler interference (unlike `index.html`'s `.nav-item`s, which all run
through one delegated handler that calls `preventDefault()` unconditionally —
naively adding a `.nav-item` there would have silently swallowed the click).
Added a third link in the same block:

```html
<a href="/telemetry" target="_blank" style="display:block; margin-top:4px; font-size:12px; color:#6d28d9; text-decoration:none;">
  ↗ Telemetry Monitor
</a>
```

### Not done this session

- `docker compose down` / `up -d` — **not run**, same Docker daemon access
  blocker as every prior entry in this log. Unchanged.
- User will restart the stack manually and confirm both `/telemetry` and
  `/dashboard/telemetry_monitor.html` resolve, and that the sidebar link in the
  Admin Portal opens it correctly.

## 4-Portal Architectural Audit — Roles, Routing, Cross-Portal Links

- **Date**: 2026-07-04
- **Files audited**: `dashboard/index.html`, `dashboard/vendor.html`,
  `dashboard/admin.html`, `dashboard/telemetry_monitor.html`, `api/main.py`
- **Status**: Routing fixed, cross-portal links added; role-checking audited
  and found already correct — no changes needed there; restart not run

### Objective 2 — role checking: audited, no bugs found

Checked each portal's actual role gate against the stated requirement before
changing anything:

- `index.html` (Client Portal, "client" = clerk/ap_manager): only blocks
  `role === 'admin'` (redirects to `/admin-portal`) — clerk and ap_manager
  already pass through untouched. Matches the requirement as-is.
- `vendor.html`: `if (payload.role !== 'vendor') { clearVpToken(); ... }` —
  already gates on the vendor role specifically. Matches as-is.
- `admin.html`: login handler already checks `res.user.role !== 'admin'`
  before accepting a session. Matches as-is.
- `telemetry_monitor.html`: same admin-role check from the original build.
  Matches as-is.

No code changed for this objective — reporting it accurately rather than
inventing a fix for a bug that isn't there.

### Objective 4 — backend compliance: real gap found and fixed

`serve_spa` in `api/main.py` only recognized each portal's *clean* alias
(`vendor`, `admin-portal`, `telemetry`/`telemetry-monitor`) — literal filename
hits like `/dashboard/admin.html` or `/dashboard/vendor.html` fell through to
`index.html`, exactly the "catch-all loop" this objective describes. `index.html`
itself had no explicit route at all (it only worked by being the fallback).

Replaced the four near-duplicate if-blocks with one table-driven loop matching
on either the last path segment (`== "<file>.html"`) or the first path segment
(`in <clean aliases>`), preserving the original prefix behavior for
`vendor/*` and `admin-portal/*` exactly:

```python
_DASHBOARD_VIEWS = (
    ("vendor.html",            ("vendor",)),
    ("admin.html",             ("admin-portal",)),
    ("telemetry_monitor.html", ("telemetry", "telemetry-monitor")),
    ("index.html",             ("index",)),
)

@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa(full_path: str):
    stripped      = full_path.strip("/")
    first_segment = stripped.split("/")[0] if stripped else ""
    last_segment  = stripped.split("/")[-1] if stripped else ""
    for filename, aliases in _DASHBOARD_VIEWS:
        filepath = DASHBOARD_DIR / filename
        if filepath.is_file() and (last_segment == filename or first_segment in aliases):
            return FileResponse(filepath)
    index = DASHBOARD_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="Frontend not built")
    return FileResponse(index)
```

Verified against 19 cases: all four `.html` filenames bare and
`dashboard/`-prefixed, all clean aliases and their sub-paths (backward
compatibility with the original `vendor/*` / `admin-portal/*` prefix behavior),
the empty path, and three decoy paths (`api/telemetry/tokens`,
`reports/telemetry-export.csv`, `some/random/path`) that must keep falling
through to the `index.html` fallback rather than being wrongly claimed. All 19
passed. Full app import re-checked at runtime — 33 routes, catch-all present.

### Objective 3 — Universal Links Bar

Added a `.portal-links` block (plain `<a target="_blank" rel="noopener">`,
never a class touched by any page's delegated click handler — `index.html`'s
`.nav-item` handler in particular calls `preventDefault()` unconditionally on
everything it matches, which would have silently swallowed a naive link) to
each portal, linking to the other three:

- `index.html` — added to `.sidebar-user`, links to Vendor / Admin / Telemetry.
- `vendor.html` — added to `.vp-user-section`, links to Client / Admin / Telemetry.
- `admin.html` — had three inline-styled links already (`Vendor Portal`,
  `Client Portal`, `Telemetry Monitor`, added in the prior session); reformatted
  into the same `.portal-links` class/markup as the other three for consistency
  — no behavior change, just de-duplicated the inline styling.
- `telemetry_monitor.html` — no sidebar in this layout, so added as a
  `<footer class="portal-links">` at the bottom of `<main>` instead (the
  objective explicitly allows a "utility footer" as the alternative), linking
  to Client / Vendor / Admin.

All four files re-checked with `html.parser` for balanced tags — clean.

### Not done this session

- `docker compose down` / `up -d` — **not run**, same Docker daemon access
  blocker as every prior entry in this log. Unchanged.
- User will restart the stack and click through all three links from each of
  the four portals to confirm live end-to-end.

## Telemetry Portal — Blank Screen After Login

- **Date**: 2026-07-05
- **File**: `dashboard/telemetry_monitor.html`
- **Status**: Fixed; restart not run (see below)

### Investigation vs. the reported hypothesis

The report suspected routing (`/telemetry` vs `/dashboard/telemetry`) or a
missing/404'd static asset. Checked both directly against the current code
(not the log history, the live `api/main.py`):

1. **Routing** — already correct, confirmed working as of the prior two
   rounds of fixes in this log: `/telemetry` resolves via `_DASHBOARD_VIEWS`
   to `telemetry_monitor.html`. The page is fully self-contained (inline
   `<style>`/`<script>`, no `<link>`/`<script src>` to any `/assets/*` file),
   so there's nothing for a 404 to hit.
2. **Frontend fetch calls on load** (`loadTokens()`, `loadExceptions()`,
   called from `loadAll()` via `startPolling()`) — present and correctly
   wired to `/api/telemetry/tokens` and `/api/telemetry/exceptions`.
3. **Backend behavior on an empty database** — checked `api/telemetry.py`
   directly: both queries use `COALESCE(SUM(...), 0)` and plain `COUNT(*)`,
   returning zeros and empty arrays on a fresh DB, not raising. Not the
   cause; no change needed here.

### Actual root cause

`telemetry_monitor.html`'s app shell used a different hide/show mechanism
than the working `admin.html`. In `admin.html`, both `#login-screen` and
`#admin-app` start with `class="hidden"` in the markup, and visibility is
toggled purely via that shared class. In `telemetry_monitor.html`, the app
shell was instead hidden via a hardcoded `#app { display: none; ... }` CSS
rule, with no `class="hidden"` on the `<div id="app">` tag itself. Since
`show(id)` only does `classList.remove('hidden')`, calling `show('app')`
after a successful login was a no-op — `#app` never had that class to
remove, so the ID-selector `display:none` stayed in effect permanently.
`hide('login-screen')` succeeded independently (it does have a class-based
toggle), so after login both the login screen and the app shell were
hidden — a blank page, matching the report exactly.

### Change applied

- Removed `display: none;` from the `#app` CSS rule (kept `flex-direction`/
  `min-height`).
- Added `class="hidden"` to `<div id="app">` in the markup.

This mirrors `admin.html`'s existing, working pattern exactly rather than
introducing a new mechanism.

### Validation

- Re-checked with `html.parser` for balanced/unclosed tags — clean (no
  mismatches beyond the parser's own handling of self-closing void tags).
- **Not validated live** — same Docker daemon access blocker as every prior
  entry in this log (`permission denied ... npipe:////./pipe/dockerDesktopLinuxEngine`).
  User will restart the stack and confirm: login → dashboard shell renders
  with stat tiles, empty-state messages on a fresh DB, and no console errors.

## Auth Flow Review — Vendor Login Failure & Admin Redirect

- **Date**: 2026-07-05
- **Files reviewed**: `dashboard/index.html`, `dashboard/vendor.html`,
  `dashboard/admin.html`, `api/main.py`, `api/vendor.py`
- **Status**: One real gap found and fixed (admin redirect). Vendor login
  failure **not reproduced in code** — see findings below before assuming a
  frontend cause.

### Where each login flow actually lives

Neither `admin.html` nor `vendor.html` starts its own login independently in
the way the request assumed — traced the real call graph first:

- **Vendor login** happens on `index.html`'s "vendor" login card
  (`#vendor-login-form` → `handleVendorLogin`, `index.html:1046`), which
  `POST`s `/vendor/auth/login`, stores the response under `localStorage`
  key `vp_token`, then does `window.location.href = '/vendor'`. `vendor.html`
  itself has no login form — its `DOMContentLoaded` handler only reads that
  same `vp_token` key, decodes it, checks `payload.role !== 'vendor'`, and
  bounces back to `/?portal=vendor` if missing/wrong-role.
- **Admin login** can happen two places: `admin.html` has its own dedicated
  login form (`#login-form` → its own handler, checks
  `res.user.role !== 'admin'`, stores under `sessionStorage` key
  `ap_admin_token`); *or* someone can (mistakenly) submit admin credentials
  into `index.html`'s main "AP Login" card.

### Vendor login: audited, no frontend defect found

Checked end to end: form wiring (`addEventListener('submit', handleVendorLogin)`
at `index.html:2068` — present and correct), the `VP_TOKEN_KEY` constant
(`'vp_token'` — identical string in both `index.html` and `vendor.html`, so the
cross-page handoff works), `parseJwt` (identical in both files), and the
backend (`api/vendor.py:vendor_login` — queries `vendor_users` joined to
`vendors`, checks `bcrypt.checkpw`, issues a JWT with `role: "vendor"`). All of
it is internally consistent and none of it reproduces "fails to authenticate
completely" as a code defect.

Did **not** guess-edit this working code. Two concrete, checkable causes that
would produce exactly this symptom from *outside* the frontend, worth ruling
out before touching it further:

1. **Seed data mismatch.** `db/seed_vendor_users.py` silently skips inserting
   a vendor login if its hardcoded `vendor_name` (e.g. `"Anconia Corp"`) has no
   matching row in `vendors` yet — logged as a warning, not an error. If the
   `vendors` table was never seeded with exactly those six names first, every
   vendor login attempt gets a legitimate `401 Invalid credentials` because
   the row simply doesn't exist — not a frontend bug.
2. **Stale container.** Every fix in this log so far (routing, telemetry) has
   gone into source files but has **not** been deployed — Docker access has
   been blocked from this shell since the "Worker Boot Fix" entry. If vendor
   login is being tested against an old image, unrelated stale state could be
   in play too.

To actually pin this down: reproduce a failed vendor login and share the
browser Network tab's response for `POST /vendor/auth/login` (status code +
body) — 401 vs. 500 vs. no response at all point at three different layers
(bad/missing seed data, a server error, or the request never reaching the
backend), and I don't want to speculate further without that.

### Admin redirect: real gap, fixed

Confirmed the actual mechanism: `/auth/login` (the main endpoint, in
`api/main.py`) does **not** gate by role at authentication time — it issues a
valid token for admin users same as anyone else. It's `index.html`'s own
`handleLogin` that intercepts `data.user.role === 'admin'` client-side — but
previously it only showed a static error message
(`'Admin accounts use the Admin Portal — go to /admin-portal'`) and stopped,
with no token stored and no navigation anywhere. So the accurate description
isn't "successfully authenticates but redirects to the Client Portal" — it's
"successfully authenticates, then goes nowhere, stuck on the same login screen
with an error telling the admin to navigate there themselves." Whether that
reads as "redirected to the Client Portal" depends on how it was observed, but
either way, it's real friction worth fixing.

Changed `handleLogin` (`index.html`, in the `data.user.role === 'admin'`
branch) to reuse the already-issued token instead of discarding it: stores it
under `admin.html`'s actual session keys (`ap_admin_token` / `ap_admin_user`,
confirmed by reading `admin.html`'s own `boot()`) and navigates to
`/admin-portal`, so an admin who logs in on the wrong form lands in the actual
Admin Portal, already signed in, rather than re-entering credentials a second
time.

```js
if (data.user && data.user.role === 'admin') {
  sessionStorage.setItem('ap_admin_token', data.access_token);
  sessionStorage.setItem('ap_admin_user', JSON.stringify(data.user));
  window.location.href = '/admin-portal';
  return;
}
```

Verified `index.html` with `html.parser` (balanced tags — clean) and extracted
every `<script>` block through Node's `Function()` constructor for a syntax
check (`node -e "..."` — parses without throwing). No changes made to
`admin.html`, `vendor.html`, or either backend router — audited, found correct
as-is.

### Not done this session

- `docker compose down` / `up -d` — **not run**, same standing blocker.
- Vendor login root cause **not fixed**, because it wasn't found in code —
  needs either the seed-data check or a live repro (network response) before
  any further change is justified.

## Vendor Login Root Cause Confirmed — Seed Pipeline Gap

- **Date**: 2026-07-05
- **Files**: `db/migrate.py` (reviewed, not changed), `docker-compose.yml` (fixed)
- **Status**: Fixed in source; **restart not run** (see below)

### Confirmed: `db/migrate.py` populates no data at all

Read the file directly rather than assuming: `main()` calls `ensure_database_exists()`
then `apply_schema()`. `apply_schema()` executes `schema.sql` (pure DDL —
`CREATE TABLE IF NOT EXISTS` statements) and then only runs `SELECT
to_regclass(...)` per table to confirm each one exists. There is no `INSERT`
anywhere in this file. It does not populate vendor records, or any other
records.

### Traced the full seed chain — this is the real vendor-login root cause hypothesized last session, now confirmed

`docker-compose.yml`'s `seed` service ran exactly one command:
`python db/seed_users.py`. That seeds the 3 internal `users` rows only.
Neither `db/seed_vendor_users.py` nor `data/seed_acme.py` was invoked anywhere
in `docker compose up` — not in `migration`, not in `seed`, nowhere.

- `db/seed_vendor_users.py` looks up each of its 6 hardcoded vendor logins by
  `vendor_name` against the `vendors` table and **silently skips** (a printed
  warning, not an error) any that don't have a matching row yet.
- The only script that inserts into `vendors` with those exact 6 names is
  `data/seed_acme.py` — confirmed by grepping it for `Polychemtex`, `Anconia
  Corp`, `Contoso Asia`, `Profile Construction`, `Veldhuis Industrie B.V.`,
  `Rijnport Logistiek N.V.` — all present as `vendors` insert values.

Net effect on a fresh `docker compose up`: `users` gets populated (client/admin
logins work), but `vendors` and `vendor_users` are both left completely empty.
Every vendor login attempt was getting a **correct** `401 Invalid credentials`
— not a frontend bug, not a backend bug, but data that was never wired into
the automated pipeline. This is the actual cause of "vendor login fails to
authenticate completely" from the previous session.

### Fix applied — `docker-compose.yml`

Presented three options (wire full mock dataset into `seed`, write a
minimal vendor-only seed script, or leave it manual and documented). User chose
to wire the existing scripts in as-is. Extended the `seed` service's command:

```yaml
seed:
  command: >
    sh -c "
      python db/seed_users.py &&
      python data/seed_acme.py &&
      python db/seed_vendor_users.py
    "
```

Flagging one real operational cost of this choice: `data/seed_acme.py`'s own
docstring says its invoice-processing step ("Part C") runs each of 50 generated
invoices through `validate_invoice()` + `apply_coding_to_invoice()`, and the
latter calls the real Anthropic API — its own comment says "allow ~5 min" and
it requires `ANTHROPIC_API_KEY` to fully succeed. This is not a one-time
concern only: every insert in the script uses `ON CONFLICT DO NOTHING`, and
already-processed invoices (ones with an existing `invoice_status` row) are
explicitly skipped, so this cost is only paid once per genuinely fresh
database (first `docker compose up`, or after a volume-wiping `down -v`), not
on every ordinary restart.

Verified `docker-compose.yml` still parses (`yaml.safe_load`) and confirmed the
`seed` service's resolved shell command chains all three scripts with `&&`
correctly.

### Not done this session

- `docker compose down` / `up -d` (or the initial `up -d --build` to pick up
  this change) — **not run**, same standing Docker daemon access blocker.
- Not verified against a live database that `data/seed_acme.py` actually
  succeeds end-to-end (in particular, whether `ANTHROPIC_API_KEY` is populated
  in `.env.local` for the coding step) — worth checking before the first real
  run, since a missing key won't fail the seed service outright (failures are
  caught per-invoice and only printed at the end) but will leave GL coding
  incomplete on the generated invoices.

## Portal Chooser — Admin Portal Card

- **Date**: 2026-07-05
- **File**: `dashboard/index.html`
- **Status**: Applied and validated; restart not run

### Structural finding before implementing

Checked how the existing two cards actually work before adding a third:
`#portal-chooser`'s two `.portal-btn` elements are `<button onclick="selectPortal('ap'|'vendor')">`,
and `selectPortal()` just toggles visibility between two sibling panes,
`#ap-login-card` and `#vendor-login-card` — both of which contain a real
`<form>` with their own email/password fields and submit handler.

There is no third `#admin-login-card` pane anywhere in this file, and no
admin-specific fields for one to be built from — admin authentication has its
own dedicated page (`admin.html`, served at `/admin-portal`) with its own form,
its own session-storage keys, and its own role check, entirely separate from
this file. So "trigger the admin login form state" wasn't an available choice
in the code as it stands; the only structurally-correct option was a real link
to `/admin-portal`.

### Change applied

Added a third card as an `<a href="/admin-portal">` (not a `<button>` with
`onclick`, unlike the other two) styled with the same `.portal-btn` class, plus
a `.portal-btn-admin` hover-accent modifier using `#6d28d9` — the same violet
already used for the Admin Portal's own branding elsewhere in this codebase
(`admin.html`'s sidebar-brand, `telemetry_monitor.html`'s `--brand`), for visual
consistency with existing conventions rather than picking an arbitrary new
color. Added `text-decoration: none` to the shared `.portal-btn` rule so the
anchor doesn't pick up a default underline (the two `<button>` cards are
unaffected by that property).

```html
<a class="portal-btn portal-btn-admin" id="btn-admin-portal" href="/admin-portal">
  <span class="portal-btn-icon">🛡️</span>
  <div>
    <div class="portal-btn-label">Admin Portal</div>
    <div class="portal-btn-sub">Manage system tenants, configure clients, and view platform architecture</div>
  </div>
</a>
```

Verified with `html.parser` (balanced tags — clean) and extracted the page's
`<script>` block through Node's `Function()` constructor (parses without
throwing — the HTML edit didn't touch any JS, but re-checked anyway since the
edit was adjacent to `selectPortal()`'s markup).

### Not done this session

- `docker compose down` / `up -d` — not run, same standing blocker.
- Not visually confirmed in a browser (no live stack to check hover states or
  card alignment against the other two).

## Telemetry Portal "Still Blank" Report — Not Reproduced (First Live Browser Verification)

- **Date**: 2026-07-05
- **File**: `dashboard/telemetry_monitor.html`
- **Status**: Could not reproduce the reported symptom against the live,
  currently-running container. One unrelated cosmetic CSS gap found and
  fixed; requires one more rebuild to take effect.

### This time, actually tested live — not just statically

Every prior entry in this log notes the same Docker Desktop engine access
blocker (`permission denied ... npipe:////./pipe/dockerDesktopLinuxEngine`).
That block is specific to the Docker *engine* API, not network access to
already-exposed container ports — `curl http://localhost:8000/docs` returned
`200`, meaning the stack the user rebuilt is actually reachable from this
shell. Used that to do a real, end-to-end verification for the first time:

1. `curl`'d the live `/telemetry` response and diffed it byte-for-byte
   against `dashboard/telemetry_monitor.html` on disk — **identical**. Ruled
   out stale-build/caching theories; the running container is serving
   exactly the file already fixed in the prior "Blank Screen After Login"
   entry.
2. Drove a real Chrome instance (chrome-devtools MCP) against
   `http://localhost:8000/telemetry`: filled the login form with the seeded
   admin credentials, submitted, then captured the console, network log, a11y
   snapshot, and a full-page screenshot.

### Result: it renders correctly

- Console: zero errors after login (one unrelated a11y advisory about
  unlabeled form fields, pre-existing, not a functional issue).
- Network: `POST /auth/login` → 200, `GET /api/telemetry/tokens?hours=24` →
  200, `GET /api/telemetry/exceptions?limit=100` → 200.
- DOM/screenshot: header, four stat tiles (zeros, correctly formatted),
  empty-state messages for chart/tenant table/exceptions table (correct
  behavior on a fresh DB, matching `api/telemetry.py`'s `COALESCE`/`COUNT`-
  based queries, which were re-confirmed to always return zeros/empty
  arrays rather than raising), and the portal footer links — full shell
  rendered, not blank.

### The four specific hypotheses from the request, checked directly (not assumed)

1. **Syntax errors / undefined refs in `loadTokens()`/`loadExceptions()`** —
   extracted the inline `<script>` and ran it through Node's `Function()`
   constructor: parses cleanly, no syntax error.
2. **Missing global utility functions** (`show()`, `hide()`, auth checks) —
   all defined once, top-level, before first use; every `el(id)` call
   referencing a top-level (non-async) DOM lookup matches an ID that exists
   in the markup. No `null.addEventListener` crash path.
3. **Backend returning an object where the frontend expects an array** —
   re-read `api/telemetry.py`: `by_tenant`, `timeseries`, and `exceptions`
   are always list comprehensions over `cur.fetchall()` (`[]` on empty,
   never a bare object); `summary` is always a single dict from
   `cur.fetchone()` over an aggregate query (never a list) — and the
   frontend correctly treats it as an object, not something to `.forEach()`.
   No mismatch found.
4. **Robustness / logging** — `loadAll()` already wraps both loaders in
   `Promise.all` inside a `try/catch`, updating a visible status label on
   failure rather than throwing uncaught. Did not add additional
   defensive code on top of a codepath that's already handling this
   correctly and just passed a live test — would be unmotivated churn.

### One real (but non-symptomatic) gap found while re-auditing my own prior fix

The last session's fix (removing `#app`'s hardcoded `display: none`) dropped
`display: flex` along with it, leaving `flex-direction: column` on `#app`
with no effect (renders as a plain block instead of a flex column). This
didn't visibly break anything in this particular markup — `header`/`main`
are already block-level and stack fine on their own, as the screenshot
confirms — but it doesn't match `admin.html`'s equivalent rule
(`#admin-app { display: flex; height: 100vh; overflow: hidden; }`, which
kept `display: flex` and relies solely on `.hidden`'s `!important` to
override it). Restored `display: flex` on `#app` for correctness/parity.
**This edit was made after the live browser test above**, so it is not yet
reflected in the running container — needs one more rebuild, same as
everything else in this log.

### Not done this session

- `docker compose down` / `up -d --build` to pick up the `display: flex`
  correction — not run from this shell (engine API still blocked; only
  the already-exposed port was reachable).
- Given the live test shows the *currently running* container rendering
  correctly, if the user is still seeing a blank screen, the mismatch is
  likely on their client side, not in this file — worth checking: which
  browser/tab, whether `sessionStorage` for this origin has a stale
  `ap_admin_token` from before the fix that's short-circuiting the login
  form entirely (`boot()` calls `showApp()` immediately if a token is
  present), and confirming they're hitting the same `localhost:8000` this
  session just verified against.

## Zero Tokens on Dashboard — Real Root Cause: Uninstrumented Coding Agent

- **Date**: 2026-07-05
- **Files**: `agents/coding_agent.py` (fixed), `tests/test_coding_agent.py`
  (updated + new test), `api/telemetry.py` (fixed, secondary issue)
- **Status**: Both fixes applied and **validated live against the running
  Postgres container** (not just statically) — restart still needed to
  reflect the `api`/`worker` image changes.

### Investigation, in the order the request asked for it

**1. Does the worker only log local-model (`gemma`/`ollama`) token counts,
or Claude too?** This codebase has no local-model path at all — extraction
is Azure Document Intelligence (primary) or Claude vision (fallback), never
a local model. Not the actual question worth asking here; the real question
was "does *every* Claude call get logged," and the answer was no — see below.

**2. Are `api/telemetry.py`'s queries excluding rows via `tenant_id` or a
timezone mismatch?** Two things checked, one real:

- Timezone: `token_usage_log.created_at` is `TIMESTAMPTZ NOT NULL DEFAULT
  NOW()` (confirmed in `db/migrate_telemetry.py`), and the only
  time-windowed query (`timeseries`) compares it against `NOW() - interval`
  — both sides evaluated server-side in Postgres. No client/server
  timezone mismatch is possible here. Not the cause.
- Tenant exclusion: **confirmed real, but only for the "by tenant" table**,
  not the summary tiles. `summary` aggregates `token_usage_log` with no
  `WHERE`/`JOIN` at all, so it would show real numbers regardless of
  `tenant_id`. But the `by_tenant` query used `JOIN tenants t ON t.id =
  l.tenant_id` — an **inner** join — which silently drops any row where
  `tenant_id IS NULL`. Verified live: inserted a real `token_usage_log` row
  with `tenant_id = NULL` directly against the running Postgres container,
  confirmed the old query returns zero rows for it, confirmed the fixed
  query returns it labeled `Unassigned`, then deleted the test row.
  Fixed: `JOIN` → `LEFT JOIN` + `COALESCE(t.name, 'Unassigned')`.

**3. The actual root cause of "0 tokens despite real Azure + Anthropic
calls": `agents/coding_agent.py` was never instrumented at all.**
`extract()` in `extraction_agent.py` tries Azure first and **returns
immediately on success** — Claude is only called as a fallback when Azure
fails. So when Azure succeeds (the normal case here, given valid Azure
credentials in `.env.local`), `_extract_claude` never runs, and correctly
logs no tokens (Azure doesn't report token usage — by design). But
`run_extraction()` unconditionally calls `agents.coding_agent
.apply_coding_to_invoice()` afterward for GL/CC/PC classification, which
makes **one real `client.messages.create()` Claude call per line item**
(`coding_agent.py:_call_claude`) — and discarded `response.usage` entirely.
No `write_token_usage` call existed anywhere in this file. This is why
"Azure + Anthropic both ran, dashboard shows 0": the only instrumented
Claude path (extraction fallback) wasn't the one that ran; the one that did
run (coding) was never wired to telemetry at all.

### Fix applied — `agents/coding_agent.py`

- `_call_claude` now returns `(parsed_json, input_tokens, output_tokens)`
  instead of discarding `response.usage`.
- `predict_gl_cc_pc` propagates `input_tokens`/`output_tokens` in its
  return dict (`0` on the existing failure path — unchanged contract
  otherwise).
- `apply_coding_to_invoice` accumulates tokens across all line items for
  the invoice, looks up the invoice's `tenant_id` (`SELECT tenant_id FROM
  invoices WHERE id = %s` — the function didn't take `tenant_id` as a
  parameter and none of its three call sites pass one, so this avoids
  changing that signature), and writes one aggregated `token_usage_log`
  row via `write_token_usage` (`agent="coding_agent"`, `model=CODING_MODEL`)
  when any tokens were actually consumed.

### Test updates — `tests/test_coding_agent.py`

Changing `_call_claude`'s return shape broke the existing mocks (they
returned a bare dict; unpacking a dict into a 3-tuple raises, which the
existing `except Exception` swallowed — every "success" test would have
silently started hitting the failure path). Updated all three
`return_value=_MOCK_RESPONSE` mocks to `return_value=(_MOCK_RESPONSE, 120,
340)`, added token assertions to the existing success/failure tests for
`predict_gl_cc_pc`, and added a new
`test_token_usage_logged_after_coding` that asserts a `token_usage_log` row
with `agent='coding_agent'` and the right token counts actually appears
after `apply_coding_to_invoice` runs.

### Validation — actually run, not just read

Docker engine access is still blocked from this shell, but Postgres is
reachable directly on `localhost:5432` (exposed port, independent of the
engine API), so this was validated for real rather than by inspection
alone:

- `python -m pytest tests/test_coding_agent.py -v` against the live
  container's Postgres: **8/8 passed**, including the new token-logging
  test.
- `python -m py_compile` on both changed `.py` files — clean.
- The `LEFT JOIN` fix verified with a real insert/query/delete cycle
  against live data (see above) — not just reasoned about.

### Unrelated, pre-existing issue found while running the suite — not fixed

Running `tests/test_extraction.py` for regression-checking (unrelated file,
not touched this session) surfaced 5 pre-existing failures: `TypeError:
Object of type MagicMock is not JSON serializable ... when serializing dict
item 'input_tokens'`. This traces back to the original "Phase 2.5" session
that added `input_tokens`/`output_tokens` to `InvoiceExtraction` — this
test file's `_claude_response()` mock helper builds a bare `MagicMock()`
for the Anthropic response and never sets `.usage.input_tokens`/
`.output_tokens` on it, so accessing those attributes returns further
MagicMocks, which then fail to JSON-serialize inside `_write_to_db`. That
session's own log entry admits it never ran the test suite
("Not validated: an actual end-to-end run"). Not fixed here — it's a test
mock gap unrelated to today's dashboard-zero-tokens report, flagging
rather than expanding scope.

### Not done this session

- `docker compose down` / `up -d --build` — not run (engine API still
  blocked). The `api` and `worker` images need a rebuild to serve the
  `coding_agent.py`/`telemetry.py` fixes; the Postgres-level validation
  above confirms the logic is correct independent of that rebuild.
- `tests/test_extraction.py`'s pre-existing MagicMock/JSON gap — not
  fixed, flagged only.

## Worker Crash on Missing S3 Object — Graceful Handling for Stale SQS Messages

- **Date**: 2026-07-05
- **Files**: `ingestion/watcher.py` (fixed), `tests/test_process_invoice.py`
  (2 new tests)
- **Status**: Fixed and validated against the live test suite; restart not
  run (see below)

### Root cause, as reported

`ingestion/watcher.py:process_invoice()` downloads the S3 object at line
190 (`download_from_s3(s3_key, tmp_path)`, which wraps boto3's
`s3.download_file`, itself issuing a `HeadObject` call first). If the
object no longer exists — e.g. LocalStack lost its data across a
container restart, but the SQS message referencing it is still queued —
`HeadObject` raises `botocore.exceptions.ClientError` with `Error.Code ==
'404'`. Confirmed this propagates as an ordinary unhandled exception
through `process_invoice()`'s generic `except Exception` handler (which
re-raises after best-effort cleanup) and then through `main()`'s per-message
try/except, which logs it and **deliberately leaves the message in the
queue for SQS redelivery** — appropriate for transient errors, but for a
permanently-missing file this means the same doomed message redelivers
forever, and the pipeline never reaches `run_extraction()` (so no
extraction/coding/telemetry ever happens for it, matching "loop drops out
before metrics are written").

### Fix applied — `ingestion/watcher.py`

Added a nested `try/except ClientError` specifically around the
`download_from_s3` call (before the existing generic handler), which only
intercepts 404/`NoSuchKey`/`NotFound` error codes — everything else
re-raises unchanged and still goes through the existing generic failure
path (move-to-`failed/`, mark queue failed, leave in queue for redelivery,
which remains correct for real transient errors like throttling or
permission issues).

On a confirmed missing-object 404:
1. Logs a `warning` (not a full traceback) — this is an expected,
   recoverable condition, not a surprising bug.
2. Marks the `ingestion_queue` row `failed_extraction` with reason
   `"Source file missing from storage bucket"`.
3. Writes an `ingestion_error` audit_log entry.
4. **Deletes the SQS message** (`delete_sqs_message`) — the file will
   never come back, so leaving it for redelivery would loop forever.
5. Returns `{"queue_id": ..., "invoice_id": None, "status":
   "missing_source_file"}` normally instead of raising, so `main()`'s
   polling loop treats it as a handled outcome, not an error to log.

Did not attempt the existing "move to `failed/` in S3" step for this case
(unlike the generic handler) — there's nothing to move, since the object
never existed; attempting it would just generate a second, redundant 404.

### Test updates — `tests/test_process_invoice.py`

Two new tests, matching the file's existing style
(`unittest.mock.patch` context managers, no live AWS calls):

- `test_process_invoice_handles_missing_s3_object_gracefully` — patches
  `download_from_s3` to raise a `ClientError` with `Code: '404'`
  (constructed the same way boto3 raises it for `HeadObject`), asserts
  `process_invoice` returns `{"queue_id": 13, "invoice_id": None,
  "status": "missing_source_file"}` **without raising**, asserts
  `_mark_queue_failed` was called, asserts `move_s3_object` was **not**
  called (nothing to move), and asserts `delete_sqs_message` was called
  (message acknowledged, won't redeliver).
- `test_process_invoice_reraises_non_404_s3_errors` — same setup but with
  a `403 Forbidden` `ClientError`, asserting it still raises through
  `process_invoice` (proves the new handling is scoped to missing-object
  errors only, not swallowing genuine S3 failures like permission
  issues).

Needed to patch `ingestion.watcher.SQS_QUEUE_URL` directly in the new
"graceful" test — this module-level constant is empty when running
pytest from the host (no `AWS_SQS_QUEUE_URL` in this shell's environment),
so the `if SQS_QUEUE_URL and receipt_handle:` guard around
`delete_sqs_message` would otherwise silently skip, and the test would
falsely appear to pass without actually exercising the delete call.

### Validation — actually run against the live database

- `python -m pytest tests/test_process_invoice.py -v` against the running
  container's Postgres (`localhost:5432`, real DB connection, not mocked):
  **4/4 passed** — both pre-existing tests unchanged, both new tests green.
- `python -m py_compile ingestion/watcher.py` — clean.
- Ran the **full** test suite (`pytest tests/`) as a broader regression
  check per the request: **47 passed, 10 failed.** Of the 10: 5 are the
  already-flagged, pre-existing `test_extraction.py` MagicMock/JSON gap
  from the previous session's entry (untouched, unrelated). The other 5
  (`test_api.py::TestApprove`/`TestReject`, `test_vendor_api.py` invoice
  listing/detail) were **not previously known** — re-ran
  `tests/test_api.py tests/test_vendor_api.py` in isolation (without any
  of today's changes in the mix) and got the identical 5 failures,
  confirming they're pre-existing and unrelated to this session's changes,
  not a regression introduced here. Likely a separate-connection/
  transaction-visibility issue between the FastAPI `TestClient`'s app-side
  DB connection and the test's own `db_conn` fixture connection, given the
  symptom shape (`404`/empty-list for rows the test just inserted in the
  same test body) — not investigated further, flagging rather than
  expanding scope.

### Not done this session

- `docker compose down` / `up -d --build` — not run (engine API still
  blocked from this shell). The `worker` image needs a rebuild to serve
  this fix; the pytest-against-live-Postgres validation above confirms the
  logic independent of that rebuild.
- The 5 newly-found `test_api.py`/`test_vendor_api.py` failures — not
  fixed, flagged only, same as the standing `test_extraction.py` item.

## "System Bottlenecked" — Live Diagnostic: Not a Bottleneck, Plus a Real Duplicate-Row Bug

- **Date**: 2026-07-05
- **Files**: `ingestion/watcher.py` (fixed), `tests/test_process_invoice.py`
  (1 new test)
- **Status**: Diagnosed live against the running stack; one real bug found
  and fixed; the reported "stuck" counts are explained, not a bug

### 1. SQS queue attributes — checked live, not backed up

Connected directly to the running LocalStack instance
(`boto3.client('sqs', endpoint_url='http://localhost:4566', ...)` — reachable
from this shell same as before, independent of the still-blocked Docker
engine API) and read `ApproximateNumberOfMessages` /
`ApproximateNumberOfMessagesNotVisible` on the one real queue
(`ap-studio-invoices-queue`): **both 0.** No backlog, nothing stuck in
flight. Then sent a throwaway probe message (empty body — `main()`'s loop
acks messages with no `s3_key` without ever calling `process_invoice()`, so
this added no `ingestion_queue` junk) and polled queue attributes every 2s:
**gone by the first check (≤2s).** This is direct, live proof the `worker`
process is alive and actively polling — not crashed, not deadlocked, not
stuck in an unhandled loop error.

### 2. `ingestion_queue` table — checked live, not stuck in 'processing'

`SELECT status, COUNT(*) FROM ingestion_queue GROUP BY status`: `promoted`
3, `failed_extraction` 62, `pending` 9. None are stuck mid-`processing` or
throwing a lock/deadlock exception — every `failed_extraction` row has a
clean, specific `rejection_reason` (mostly `invoice_number '...' already
exists for this tenant` — the same duplicate-invoice_number mechanism from
last session's investigation — and `Source file missing from storage
bucket`, the redelivery aftermath of that same duplicate rejection, since a
duplicate-rejected message is never acked and gets redelivered against an
already-moved S3 object).

**But the 9 `pending` rows are a real, separate bug**, not "stuck
processing": every one has a *clean* filename (no UUID prefix) — e.g.
`chinese-invoice.pdf`, `demo-invoice-no-tax-3.pdf` — going all the way back
to `id=1` (the very first upload ever recorded, 2026-07-05 07:49 UTC, still
`pending` now). Traced this: `api/vendor.py:vendor_upload_invoice` and
`api/main.py`'s client-portal upload endpoint each insert their own
`ingestion_queue` row **before** sending the SQS message, and include that
row's id as `queue_id` in the message body. But `main()`'s consumer loop
never read `queue_id` from the message, and `process_invoice()`
unconditionally called its own `_enqueue()`, creating a **second**,
separate row (with the UUID-prefixed S3 key as `file_name`) that actually
gets updated to `failed_extraction`/`promoted`. The API's original row is
never touched again — permanently orphaned at `pending`. Every `pending`
row in the table has this exact shape; none are a stuck in-flight upload.

### 3. Worker process aliveness — confirmed live, not the bottleneck

Covered by the SQS probe above: the worker consumed a fresh message within
2 seconds of it being sent, which is only possible if its polling loop
(`ingestion/watcher.py:main()`) is running normally. Total invoices in the
database: **exactly 53** (`SELECT COUNT(*) FROM invoices`) — matching the
"Client Portal stuck at 53" figure precisely. That number is not stuck due
to a bug; it is the correct, live count. The reason it isn't climbing is
the same mechanism explained in the previous session's answer: the invoice
files being re-uploaded (`chinese-invoice.pdf`,
`demo-invoice-no-tax-3.pdf`, etc., repeated many times in this log) always
extract the same embedded `invoice_number`, so only the first-ever upload
of each unique document succeeds — every subsequent identical re-upload is
correctly rejected by `UNIQUE(invoice_number, tenant_id)`. This is expected
behavior for repeat test uploads of the same source file, not a queue or
worker fault.

### Fix applied — `ingestion/watcher.py` (the real bug: duplicate queue rows)

- `process_invoice()` gained an optional `queue_id` parameter. When
  provided, that existing row is reused (logged as "Reusing existing
  ingestion_queue.id=...") instead of calling `_enqueue()` to create a new
  one. When `None` (e.g. a direct/local invocation with no prior insert),
  behavior is unchanged from before.
- `main()`'s consumer loop now reads `queue_id = body.get("queue_id")` and
  passes it through to `process_invoice()`.
- Both upload endpoints (`api/main.py`, `api/vendor.py`) already send
  `queue_id` in the SQS message body — this was previously computed and
  transmitted but silently discarded on the consuming end. No API-side
  changes were needed, only the consumer.
- Updated the module docstring to reflect the reuse-or-create behavior and
  the `queue_id` field in the documented message body format.

### Test added — `tests/test_process_invoice.py`

`test_process_invoice_reuses_existing_queue_id_instead_of_double_enqueueing`
— passes `queue_id=17` into `process_invoice()`, asserts the result reuses
that same id (`{"queue_id": 17, "invoice_id": 99}`) and asserts `_enqueue`
was **never called**, directly proving the fix prevents the second row.

### Validation — actually run against the live database

- `python -m pytest tests/test_process_invoice.py -v`: **5/5 passed**
  (4 pre-existing + 1 new), against the real running Postgres container.
- `python -m py_compile ingestion/watcher.py` — clean.
- Live SQS diagnostic (queue attributes + probe message) and live
  `ingestion_queue`/`invoices` queries as described above — not reasoned
  about statically, actually executed against the running stack.

### Not fixed this session — flagged for a decision

- **9 pre-existing orphaned `pending` rows** already in `ingestion_queue`
  from before this fix (ids 1, 3, 5, 9, 61, 64, 67, 70, 72). This fix
  prevents *new* orphans; it doesn't retroactively touch old ones. Left
  them as-is rather than deleting/modifying historical data unilaterally —
  worth a decision on whether to backfill their status (e.g. by matching
  each to its corresponding worker-created row by S3 key suffix and
  received_at proximity) or leave them as harmless historical clutter.
- `docker compose down` / `up -d --build` — not run (engine API still
  blocked from this shell). The `worker` image needs a rebuild to serve
  this fix.

## Diagnostic Cleanup — 100% Green Test Pipeline Achieved

- **Date**: 2026-07-05
- **Files**: `tests/test_extraction.py`, `db/backfill_orphaned_queue_rows.py`
  (new), `tests/test_api.py`, `tests/test_vendor_api.py`
- **Status**: All three requested items done; full suite now **58/58
  passed** (up from 47/57 at the start of this entry)

### 1. `tests/test_extraction.py` — fixed, plus one thing it was masking

Root cause as diagnosed: `_claude_response()`'s mock never set
`.usage.input_tokens`/`.output_tokens`, so accessing them returned further
auto-generated `MagicMock` objects, which then failed to JSON-serialize
into `invoices.extracted_data`. Fixed by setting
`mock.usage = MagicMock(input_tokens=1200, output_tokens=350)`.

That fix took 5 failures down to 1 new one:
`test_unique_constraint_enforced` started failing with "DID NOT RAISE"
instead of the JSON error — the JSON crash on the *first* `_extract()` call
had been masking this the whole time. Root cause: both `_extract()` calls
used the default `tenant_id=None`, and the duplicate check compares
`tenant_id = %s` — SQL `NULL = NULL` is never true, so two same-invoice_number
rows with `tenant_id IS NULL` never collide (neither at the
application-level pre-check nor at the `UNIQUE(invoice_number, tenant_id)`
constraint itself, since Postgres treats NULLs as distinct for uniqueness).
Fixed by passing a real `tenant_id=1` ("Default Tenant", seeded by
`db/migrate_tenants.py`) to both extractions in that one test.
**8/8 pass.**

### 2. `db/backfill_orphaned_queue_rows.py` — new one-time cleanup script

Written following this repo's existing `db/backfill_*.py` convention
(argparse, `--dry-run`, idempotent). Rather than guessing at a status, it
matches each orphaned `pending` row to the real sibling row the worker
created for the same upload (same tenant, same base filename with a UUID
prefix, created within 5 seconds of the original — verified this window
against live data first, tightening from an initial too-loose filename-only
match that was also catching unrelated later re-uploads of the same
filename). Only touches rows idle more than 2 minutes, so it can never
race a genuinely in-flight upload.

Marks every orphan `failed_extraction` (a valid value under
`ingestion_queue_status_check`) with a `rejection_reason` cross-referencing
the sibling's id and real outcome — deliberately does **not** mirror the
sibling's status (e.g. `promoted`), since that would double-count that
outcome in any `COUNT(*) GROUP BY status` query. The orphan itself never
completed processing; that's what its final status now records.

Ran `--dry-run` first (confirmed all 9 matches from the previous session's
diagnostic, no more, no less), then applied. **0 `pending` rows remain**;
re-running `--dry-run` afterward correctly reports "Nothing to do."

### 3. Full suite run — found 5 more failures, root-caused and fixed (user-approved)

`pytest tests/` after items 1–2: 53 passed, 5 failed — the same
`test_api.py`/`test_vendor_api.py` failures flagged (but not investigated)
in the previous session. Presented the user with the confirmed root cause
and three options; user chose to fix it via dependency override.

**Correction to that plan while implementing it:** the FastAPI dependency
override (`NoCommitConn` wrapping `db_conn`, keeping API writes and test
writes on the same connection/transaction) was **already correctly
implemented** in both files — this wasn't actually a connection-visibility
bug. Traced the real cause instead: `api/main.py:_require_invoice()` and
`api/vendor.py`'s invoice queries both scope by `tenant_id = %s`, and the
test fixtures (`test_manager`, `test_invoice` in `test_api.py`;
`test_vendor_user` and two test bodies in `test_vendor_api.py`) inserted
their rows without a `tenant_id`, defaulting to `NULL` on both sides of the
comparison — the exact same "SQL `NULL = NULL` never matches" bug class as
item 1, just recurring in different queries.

Fixed by adding `tenant_id=1` (`DEFAULT_TENANT_ID` constant, same seeded
tenant as item 1) to the relevant INSERTs in both files. One further
correction caught by re-running rather than assuming success: the vendor
JWT's `tenant_id` comes from `vendors.tenant_id` (via a join in
`api/vendor.py`'s login/`get_current_vendor_user`), **not**
`vendor_users.tenant_id` — the first attempt set the latter, re-ran the
tests, still failed, checked the actual query, found the real column,
fixed the `vendors` INSERT in `test_vendor_user` instead. Left the
`vendor_users.tenant_id` value in place too (harmless, more complete test
data) rather than reverting it.

### Validation — every step actually run against the live database

- `tests/test_extraction.py`: 8/8 (was 3/8 pass, 5/8 fail).
- `db/backfill_orphaned_queue_rows.py --dry-run` then applied; verified
  `ingestion_queue` status breakdown before/after and confirmed re-run
  is a no-op.
- `tests/test_api.py` + `tests/test_vendor_api.py`: 20/20 (was 15/20).
- **Full suite**: `pytest tests/`: **58 passed, 0 failed.**
- `python -m py_compile` on every changed `.py` file — clean throughout.

### Not done this session

- `docker compose down` / `up -d --build` — still not run; engine API
  still blocked from this shell (`permission denied ...
  npipe:////./pipe/dockerDesktopLinuxEngine`), unchanged since the first
  time this was hit. Everything in this entry was validated directly
  against the live Postgres container and the local test runner, which
  don't require the Docker engine API — only an actual container
  rebuild/restart does.
