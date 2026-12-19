# Maintenance & CI scripts (`Backoffice/scripts/`)

Loose coupling: run from repo **`Backoffice/`** directory with `.env`/venv activated unless the script documents otherwise.

See **[`scripts/README.md`](../../../scripts/README.md)** for the full folder index.

| Script / topic | Typical use |
|----------------|--------------|
| `ci/check_db_migration.py` | Sanity-check migration heads before upgrades. *(if present)* |
| `ci/check_script_references.py` | Fail when app/tests still reference flat `scripts/*.py` paths after reorganization. |
| `ci/check_script_bootstrap.py` | Fail when scripts in subfolders resolve `Backoffice/` one level short (`scripts/` instead). |
| `ci/check_no_console_saved_bypass.py` | Ensures templates do not bypass client console guards. |
| `ci/gate_template_console_calls.py` | Bulk template console-call fixes (see `tailwind-and-template-safety.md`). |
| `ci/check_translations_current.py` | Optional manual check: translations catalog vs source and `.po` compile. Run after `i18n/extract_update_translations.py` when regenerating strings. |
| `ci/scan_secrets.py` | Repo secret scanning (also in security workflow). |
| `ai/trigger_automated_trace_review.py` | Export pending AI trace-review packets for terminal tooling. |
| `ai/seed_low_quality_review.py` | Deterministic AI review-queue seed for QA. |
| `plugins/fdrs/scripts/import_fdrs_form_data.py` | FDRS → form_data sync (CLI and admin data-sync UI). |
| `plugins/fdrs/scripts/verify_fdrs_sync.py` | Compare FDRS API KPI values to synced `form_data` (Excel: matched / skipped / missing / mismatch). |
| `plugins/upr/scripts/import_upr_excel_data.py` | UPR Master Excel import (CLI and admin wizard). |
| `ops/prune_stale_matrix_cell_keys.py` | One-off cleanup for matrix `disagg_data` cell keys left over from a form-builder column rename (e.g. item 1403's `NS 2025 Total Funding` → `ns_fun`). `--dry-run` first; see [Routine maintenance](../operations/routine-maintenance.md) "After Renaming a Matrix Column" for the full procedure, including production. |
| `ops/check_deploy_readiness.py` | Rehearse a candidate revision against a scratch copy of production (or a dump / the local DB). Fails if migrations break, submission rows change, or assignment pages do not open. Never writes to production. See [Release process](release-process.md) go/no-go. |
| `ops/summarize_agw_waf_blocks.py` | Read-only, stdlib-only summary of an Application Gateway firewall-log CSV export: which WAF rules blocked requests, for which URIs and clients, per 10 minutes. Use it to get the rule ID behind a WAF 403 (see [WAF 403 guide](../incidents/waf-403-form-payload-refactor-guide.md)). |
| `codemods/` | Template/JS bulk refactors. See `scripts/codemods/README.md`. |
| `archive/` | Completed one-offs and incident probes — reference only. |

For AI env and health behaviour, combine with [`../observability/logging-and-health.md`](../observability/logging-and-health.md) and [`../../setup/ai-configuration.md`](../../setup/ai-configuration.md).
