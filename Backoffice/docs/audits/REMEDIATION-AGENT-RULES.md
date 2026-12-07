# Remediation agent rules (apply to every workstream)

Companion to `2026-12-full-review-remediation.md` (the tracker/spec).

## Where you work

- **Only** inside the git worktree `C:\Humanitarian Databank\.worktrees\review-remediation` (branch `fix/full-review-remediation`).
- **Never** edit, or run commands that write, in the main checkout `C:\Humanitarian Databank` — it contains the owner's uncommitted work. Tracker paths are relative to the worktree root.

## Scope and conflicts

1. Your findings are the tracker rows whose WS column names your workstream (or whose ID your prompt lists). Cover **100%** of them: implement the fix **and** a regression test where feasible; or close as `VERIFIED-NOT-AN-ISSUE` with code evidence; or `NEEDS-USER` / `DEFERRED-P3` with a concrete reason. "Skipped" is not an outcome.
2. Other agents are editing other files at the same time. Edit only files in your scope. For files listed as **shared**, re-read the file right before each edit, make small targeted `StrReplace` edits in your own functions only, and never rewrite, reformat, or revert a file.
3. Do **not** run git commit/stash/checkout/reset/clean/push. The coordinator commits per workstream from your file list.
4. Do **not** create Alembic migrations (Phase 2 / WS5 does). If you need a schema change, edit the model and list it under SCHEMA REQUESTS.
5. Do **not** run `npm install` / `npm run build:css` (coordinator does once). Still use valid Tailwind classes.
6. Do not edit `docs/audits/*.md` tracker files.

## Safe testing (important)

Tests in this repo can `DROP SCHEMA` on whatever database they connect to. Never point them at a real database and never copy a `.env`.
Use this in PowerShell before pytest (the DB is unreachable on purpose, so only DB-free tests run):

```powershell
$env:SECRET_KEY="test-secret-key-not-for-prod"; $env:FLASK_CONFIG="testing"; $env:DATABASE_URL="postgresql://nobody:nobody@127.0.0.1:1/unreachable_test"
cd "C:\Humanitarian Databank\.worktrees\review-remediation\Backoffice"
python -m pytest <focused test files> --noconftest -q --no-cov -p no:cacheprovider
```

- Write regression tests that do not need a DB (mock the session/services, use pure functions, Flask test-request-context with stubs). If a fix can only be tested with the full app/DB fixtures, still write the test, mark it clearly, and say in your report that it was not executed.
- Run `python -m py_compile` on every Python file you change. Never run the whole suite.
- No servers, no external service calls, nothing against remote/prod/staging.

## Style

- Reuse existing helpers (`json_error`, `get_json_safe`, `log_admin_action`, `SafeDom`, `validate_outbound_url`, `app/utils/http/pagination_params.py` for any unvalidated int, etc.). Do not invent parallel mechanisms.
- Minimal diffs, existing code style, comments only where non-obvious.
- Windows/PowerShell: use `rg` (not grep). Do not use sleep in the shell.
- Plugin work must satisfy the contract in `Backoffice/plugins/README.md` (run `python scripts/ci/check_plugin_contract.py` from `Backoffice/` if you touch plugins).

## Final report format (≤ 1200 words, no preamble)

```
STATUS TABLE
ID | DONE/PARTIAL/NEEDS-USER/VERIFIED-NOT-AN-ISSUE/DEFERRED-P3 | one line: what changed (or evidence / reason)
FILES CHANGED
<paths, one per line>
TESTS
<tests added (paths); which were run and results; which could not run and why>
SCHEMA REQUESTS
<model changes needing a migration, or "none">
CROSS-WS REQUESTS
<things you needed in files outside your scope, or "none">
HAND-OFF (human actions)
<credentials, GitHub/Azure settings, policy decisions, live verification, or "none">
```
