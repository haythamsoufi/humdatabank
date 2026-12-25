# AGENTS.md

Instructions for coding agents working in this repository. Human onboarding lives in [`README.md`](README.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), and the [Developer handbook](docs/DEVELOPER-HANDBOOK.md). This file is the agent-facing subset: commands, gates, and conventions that keep a change mergeable.

The closest `AGENTS.md` to the file you are editing wins when instructions conflict. Nested files specialize this one; repo-wide rules still apply unless the nested file overrides them. Plugin work under `Backoffice/plugins/` follows [`Backoffice/plugins/AGENTS.md`](Backoffice/plugins/AGENTS.md).

## Project overview

Humanitarian Databank is a monorepo for humanitarian form, indicator, and country data:

| App | Path | Stack |
|---|---|---|
| Backoffice | `Backoffice/` | Flask, SQLAlchemy, Flask-Migrate, PostgreSQL |
| Website | `Website/` | Next.js, React, TailwindCSS |
| Mobile | `MobileApp/` | Flutter |

PostgreSQL is required in every environment. There is no SQLite fallback.

Canonical engineering reference: [`docs/DEVELOPER-HANDBOOK.md`](docs/DEVELOPER-HANDBOOK.md). Prefer editing that handbook over growing a second copy of architecture notes here.

## Nested instruction files

- [`Backoffice/plugins/AGENTS.md`](Backoffice/plugins/AGENTS.md) — creating or changing a Backoffice plugin
- Cursor-only attachments (same rules, glob-scoped): `.cursor/rules/*.mdc`

When you touch plugin code, the plugin loader (`Backoffice/app/plugins/`), the starter (`Backoffice/app/sample_plugin_package/`), or `Backoffice/scripts/ci/check_plugin_contract.py`, read the plugin file before changing anything.

## Setup commands

### Backoffice

```powershell
cd Backoffice
# Copy env.quickstart.example -> .env  (or env.example for the full set)
pip install -r requirements.txt
python -m flask db upgrade
python -m flask rbac seed
python -m flask seed-test-data
python run.py
```

Dev server: `http://127.0.0.1:5000`. Run **one** Flask process on that port.

If `flask` cannot find the app:

```powershell
$env:FLASK_APP = "run.py"
```

CSS (Tailwind compiles to `Backoffice/app/static/css/output.css`):

```powershell
cd Backoffice
npm install
npm run watch:css
```

### Website

```powershell
cd Website
npm install
npm run dev
```

`BACKOFFICE_API_KEY` is a **server-only** variable in `Website/.env.local`. Never expose it as `NEXT_PUBLIC_*`.

### Mobile

See [`MobileApp/README.md`](MobileApp/README.md). iOS `Podfile.lock` cannot be regenerated on Windows/Linux; use the **Regenerate iOS Podfile.lock** GitHub Action.

## Dev environment tips

- Verify UI in Cursor's in-app browser (`cursor-ide-browser`). Do not use Playwright MCP as the default verification browser. See `.cursor/rules/cursor-browser-verification.mdc`. If Playwright MCP is required, omit screenshot `filename` or save under `.playwright-mcp/screenshots/`; a bare basename lands in the repository root.
- Local Backoffice login in `DEBUG` on loopback: open `/login` and use the yellow **Act as (dev only)** presets (`sys_manager`, `admin`, `focal`). Do not ask for credentials when those presets are available. Switch roles via `/logout` first.
- After JS/CSS/template changes, a normal reload can still serve stale assets. Clear the service worker and Cache API, then reload.
- Chatbot prompts go through `flask ai-chat` from `Backoffice/`, not `POST /api/ai/v1/chat`:

```powershell
cd Backoffice
$env:FLASK_APP = "run.py"
python -m flask ai-chat ask "what emergency documents you have on syria" --quiet-steps
```

- Production deploy go/no-go is `python scripts/ops/check_deploy_readiness.py --from-prod --candidate origin/main` from `Backoffice/`. Do not restore prod by hand or migrate the developer's `hum_databank` as a substitute. Exit 1 (`NOT READY`) is a blocker. The check never writes to production.
- Remote PROD/STAGING commands go through `azure-webapp/` (see `Backoffice/docs/runbooks/operations/routine-maintenance.md`). Never write to production without a dry run and an explicit go-ahead for that scope.
- On Windows agent shells, prefer writing a temp `.py` over fragile `python -c` quoting. Set `$env:PYTHONIOENCODING="utf-8"`. Files in this repo are often CRLF; edit them with a proper patch, not a PowerShell `-replace` round-trip.

## Testing instructions

Run tests from the app you changed. Add or update tests for the code you touch.

### Backoffice

```powershell
cd Backoffice
python -m pytest tests/unit/path/to/test_file.py --no-cov
```

CI runs a **subset** of pytest (changed files, or a smoke suite for risky/unmapped changes). The full suite runs nightly. Focused tests are the right default; run a wider set when the change is cross-cutting (auth, migrations, plugins, form data).

Useful gates:

```powershell
cd Backoffice
python scripts/ci/check_alembic_single_head.py
python scripts/ci/check_dead_code.py
python scripts/ci/check_duplicate_code.py
python scripts/ci/check_translations_current.py
python scripts/ci/check_plugin_contract.py
```

Markdown links (from the repo root):

```powershell
python Backoffice/scripts/ci/check_markdown_links.py --files AGENTS.md Backoffice/plugins/AGENTS.md
```

Entry-form browser tests are opt-in (`E2E_BROWSER=1`). See the handbook **Testing and Quality** section.

### Website

```powershell
cd Website
npm run lint
```

### Before you call UI work done

Exercise the changed flow in Cursor's in-app browser: click, type, submit, navigate. Check related routes that share the same state. Hunt for regressions on neighbouring screens. A single screenshot is not verification. Do not substitute Playwright MCP while Cursor browser tools are available.

## Code style and conventions

- Keep diffs scoped. Match the surrounding module; do not drive-by refactor unrelated files.
- New Backoffice domain logic belongs in `app/services/`. Import the module (`from app.utils.forms.form_authorization import ...`); package `__init__` files do not re-export names, except `extensions` and `i18n`.
- Three JSON envelopes stay separate: `/api/v1` (`api_helpers`), admin AJAX (`api_responses`), `/api/mobile/v1` (`mobile_responses`).
- Client IP comes from `app.utils.security.client_ip.get_client_ip()`. Do not read `X-Forwarded-For` in routes.
- Form answers: read with `total_value`; write with `set_simple_value` / `set_disaggregated_data`. Do not mutate `disagg_data` in place.
- Public submissions may have `country_id = NULL`. Code that reads a public submission's country must tolerate `None`.

### Backoffice UI

- After adding or changing Tailwind utilities in templates or JS, run `npm run build:css` from `Backoffice/`. Do not paper over a missing class with page-local CSS. Do not edit `output.css` by hand.
- New markup: `primary-*` and `success-*`. Legacy `blue-*` / `teal-*` are aliases of `primary-*`; rename them when you touch a template.
- Prefer logical utilities (`ms-*`, `me-*`, `ps-*`, `pe-*`, `start-*`, `end-*`, `text-start`, `text-end`) in new or touched templates.
- Every `<style>` in a template needs `nonce="{{ csp_nonce() }}"`. Large page CSS belongs in `static/css/`.
- No inline `<script>` / `onclick`. Dynamic HTML goes through `SafeDom.sanitizeHtml` or escaped DOM APIs. Never put translated or server-provided strings into `innerHTML` unescaped.
- Flask-Babel `{{ _(...) }}` is HTML-safe. Do not embed translations in quoted JS literals; use `|tojson` or `|js`. Attributes use `|forceescape`.
- JS strings shown via `window.t` / `window.tf` must be listed in `app/templates/core/_js_i18n_strings.html`.
- Buttons follow the three-layer system in `theme.css`, `components.css` (`.btn`), and `executive-header.css` (`.professional-action-btn`).

### Migrations

- Single-head policy: run `python -m flask db heads` before `flask db migrate` / `upgrade` or before editing a migration. If there is more than one head, stop and resolve the branch first.
- New revisions set `down_revision` to the current single head. After adding a migration, confirm exactly one head remains.
- Follow [`Backoffice/docs/runbooks/data/migration-policy.md`](Backoffice/docs/runbooks/data/migration-policy.md): concurrent indexes on existing tables, batched backfills, idempotent DDL, real downgrades when reversible. Do not rewrite a released migration; add a new revision.
- Plugin models under `Backoffice/plugins/` still need an Alembic revision in `Backoffice/migrations/`.

### AI routing

Agent orchestration decisions go through `AgentRoutingPolicy` in `app/services/ai/policies/agent_routing.py`. Do not add query-keyword or regex lists that force tools, fast-path, or `finish`.

### Mobile

- Prefer `sl<ApiService>()` from `MobileApp/lib/di/service_locator.dart`.
- New HTTP endpoints prefer `DioClient`.
- Parse mobile JSON with `MobileApp/lib/utils/mobile_api_json.dart`.
- Reuse `AppLoadingIndicator`, `AppErrorState`, `AsyncBody`. Tab roots supply their own `AppBar`; do not wrap them in a second outer `Scaffold`.
- Navigator 1.0 is live. Do not register the same path in both `AppRoutes` and `go_router`.

## Security considerations

- Do not commit secrets, `.env` files, database dumps, or service-account JSON.
- Do not log or return API keys. Plugin secrets use `secret_paths` / `redact_secrets`.
- Report vulnerabilities via [`SECURITY.md`](SECURITY.md).
- Plugins run in-process with full application privileges. Follow [`Backoffice/plugins/AGENTS.md`](Backoffice/plugins/AGENTS.md).

## Pull request instructions

- Branch from `main`. Keep the PR to one concern.
- Title and description: what changed, why it matters for users or operators, and how you verified it.
- Required checks on `main` include **Backoffice CI gate**, **Gitleaks Secret Scan**, **Analyze (CodeQL)**, and **Plugin contract**.
- Fill [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md). Tick the plugin checklist when the change touches plugins.
- Do not weaken, skip, or delete a CI guard to make a check pass. Allowlists and budgets (`dead_code_allowlist.txt`, `duplicate_code_budget.txt`, plugin `EXEMPT`) may only shrink.

## Where to change things

- Admin UI routes: `Backoffice/app/routes/admin/`
- Form builder JS: `Backoffice/app/static/js/form_builder/`
- Entry form: `Backoffice/app/templates/forms/entry_form/` and `Backoffice/app/static/js/forms/`
- AI chat: `Backoffice/app/routes/ai.py`, `Backoffice/app/services/ai/chat/`
- Plugins: `Backoffice/plugins/<plugin_id>/` — not `Backoffice/app/plugins/` (that package is the loader)
- Full index: handbook **Where to Change Things**
