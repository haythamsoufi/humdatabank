# Engineering & Operations Runbooks — Backoffice

> **Who this is for:** The IFRC App team taking over maintenance and development of the Humanitarian Databank Backoffice. Whether you are triaging a live incident, releasing a feature, or training a new developer — start here.

---

## How to Navigate

| I need to… | Go to |
|---|---|
| Triage a production incident fast | [General incident triage](incidents/general-incident-triage.md) |
| Add a new user or change their role | [User & role management](operations/user-and-role-management.md) |
| Create or manage a form | [Form operations](operations/form-operations.md) |
| Investigate a refused template deploy or audit template versions | [Template version integrity](operations/template-version-integrity.md) |
| Run routine maintenance tasks | [Routine maintenance](operations/routine-maintenance.md) |
| Get a shell in the production/staging container | [Container SSH access](operations/container-ssh-access.md) |
| Deploy a code change or release | [Release process](development/release-process.md) + [Azure App Service](deployment/azure-app-service.md) |
| Understand application logs | [Logging & health](observability/logging-and-health.md) |
| Investigate a WAF 403 in production | [WAF 403 guide](incidents/waf-403-form-payload-refactor-guide.md) |
| Triage an email shown as "Failed" that may have sent | [Email API no-response timeouts](incidents/email-api-no-response.md) |
| Manage database migrations safely | [Flask-Migrate & pgvector](data/flask-migrate-and-pgvector.md), [Migration policy](data/migration-policy.md) |
| Track FDRS sync field coverage (template 21) | [FDRS sync coverage](fdrs-sync-coverage.md) |
| Turn on FDRS per-page submit (local and production) | [FDRS page-level submission](fdrs-page-submission.md) |
| Restore from backup | [Backup & restore](data/backup-and-restore.md) |
| Size the DB connection pool / workers vs PostgreSQL `max_connections` | [Connection pool sizing](data/connection-pool-sizing.md) |
| Understand the AI chat system | [AI system docs](ai/) |
| Set up a new developer locally | **[Developer handbook](../../../docs/DEVELOPER-HANDBOOK.md)** — Quickstarts · [Backoffice README](../../README.md) · [Documentation index](../../docs/README.md) |

---

## Operations (Day-to-Day)

These runbooks cover the recurring tasks the IFRC ops team performs without needing a developer.

| Runbook | When to use |
|---------|-------------|
| [User & role management](operations/user-and-role-management.md) | Creating accounts, assigning roles and countries, approving self-service access requests, deactivating leavers |
| [Form operations](operations/form-operations.md) | Building templates, assigning forms to countries, reviewing and exporting submissions |
| [Routine maintenance](operations/routine-maintenance.md) | Weekly/monthly checks: session cleanup, DB health, AI trace review, translation sync |
| [Translation catalog workflow](operations/translation-catalog-workflow.md) | Extracting/updating `.pot`/`.po`, the CI translation gate, coverage numbers, who translates what |
| [Container SSH access](operations/container-ssh-access.md) | Shell in the App Service container (`sshd` in every image, `ENABLE_SSH`, key vs platform mode) |

---

## Incidents

| Runbook | When to use |
|---------|-------------|
| [General incident triage](incidents/general-incident-triage.md) | First stop for any unexplained production failure |
| [Gateway 504 / worker saturation](incidents/gateway-504-worker-saturation.md) | Recurring 504 on presence, notifications, or light APIs; worker timeouts in logs |
| [Gateway load-test reproduction plan](incidents/gateway-loadtest-reproduction-plan.md) | Local AGW-sim + real-user traffic + staging AGW/Redis before/after |
| [WAF 403 — form payloads](incidents/waf-403-form-payload-refactor-guide.md) | Azure Application Gateway blocking large admin/form POST bodies |
| [Email API no-response timeouts](incidents/email-api-no-response.md) | Communication Center shows an email as "Failed" that may have actually sent; escalation ticket template |
| [2026-08-12 — Assignment create 504 (146 countries)](incidents/2026-08-12-prod-assignment-create-gateway-timeout.md) | Bulk assignment create timed out at gateway while sync notifications/emails ran ~6 min in-request |
| [2026-08-31 — Assignment autosave WAF 403s + escalation draft](incidents/2026-08-31-prod-assignment-waf-403-escalation.md) | `platform_403_forbidden` on `/assignment/<id>?ajax=1` autosave; app-side fixes shipped + IT/SecOps exclusion request template |
| [2026-12-11 — Entry form stream / DetachedInstanceError](incidents/2026-12-11-staging-fdrs-entry-form-stream-detached.md) | Assignment URL 200 then blank/reset after the Flask-Compress 1.26 bump made the entry form really stream; fixed by rendering it with `render_template`; do not re-run FDRS sync |
| [2026-12-18 — Global Award entry form on skeleton (local)](incidents/2026-12-18-local-global-award-entry-form-stuck-on-skeleton.md) | `/assignment/<id>` shows the loading skeleton for 6 to 14 s locally; no permanent hang reproduced; render-blocking plugin assets and an explorer-permission gate on the asset route need follow-up |

---

## Deployment & Platform

| Runbook | When to use |
|---------|-------------|
| [Azure App Service](deployment/azure-app-service.md) | Deploy order, migrations, rollback (redeploy previous image), Redis/workers |
| [Redis provisioning](deployment/redis-provisioning.md) | Azure Managed Redis Balanced B0 (West Europe, CHF) |
| [Multi-instance without Redis](deployment/multi-instance-without-redis.md) | Scaling out (≥2 instances) when `REDIS_URL` is unavailable — risks, severity, mitigations |
| [Release process](development/release-process.md) | Branch strategy, pre-release checklist, deploy-readiness rehearsal, migration safety, CSS rebuild, go/no-go |

---

## Observability

| Runbook | When to use |
|---------|-------------|
| [Logging & health](observability/logging-and-health.md) | Streaming logs, health endpoints, startup diagnostics, reading errors |

---

## Data & Storage

| Runbook | When to use |
|---------|-------------|
| [Flask-Migrate & pgvector](data/flask-migrate-and-pgvector.md) | Schema changes, migration single-head policy, pgvector / AI embedding caveats |
| [Migration policy](data/migration-policy.md) | `CONCURRENTLY` + `autocommit_block`, batched backfills, FK `NOT VALID`, lock/statement timeouts, downgrades, boot-time upgrade risk, verification SQL |
| [Connection pool sizing](data/connection-pool-sizing.md) | `workers x (pool_size + max_overflow)` vs `max_connections`, headroom, pre-change checklist |
| [Backup & restore](data/backup-and-restore.md) | PostgreSQL dumps, file storage backups, DR checklist (includes **Azure Flexible Server restore → infra must recreate private endpoints**) |
| [FDRS page-level submission](fdrs-page-submission.md) | Enable per-page save and submit on every FDRS assignment, then import section workflow KPIs as page status |

---

## Security

| Runbook | When to use |
|---------|-------------|
| [RBAC audit exemptions](security/rbac-admin-route-audit-exemptions.md) | When adding or reviewing admin routes exempt from the startup RBAC guard |
| [Security setup](../setup/security.md) | Secrets, CORS, rate limiting, CSRF baseline, CSP/headers, log redaction, seeding guard |
| [Committed artifacts: history purge & rotation](security/committed-artifacts-history-purge.md) | Prod logs / data samples / instance files that were committed: purge history, rotate credentials |

---

## Sessions

| Runbook | When to use |
|---------|-------------|
| [Session management & presence](sessions/session-management.md) | CLI cleanup, cookie security, multi-worker affinity, presence heartbeats |

---

## Forms & Submissions

| Runbook | When to use |
|---------|-------------|
| [Focal point browser smoke test](forms-data/focal-point-browser-smoke-test.md) | Repeatable E2E check: matrix edit, save, submit, delegation review, console/network monitoring |
| [Submissions & Excel](forms-data/submissions-and-excel-notes.md) | AES naming reference, VERBOSE_FORM_DEBUG, Excel import/export triage |

---

## Development Toolchain

| Runbook | When to use |
|---------|-------------|
| [Release process](development/release-process.md) | Pre-release checklist, branch/migration safety, CSS rebuild, rollback |
| [Tailwind & template safety](development/tailwind-and-template-safety.md) | CSS rebuild, CSP, sanitization, CI console guards |
| [Slow local navigation (Windows)](development/local-windows-slow-navigation.md) | Pages fast on Azure, multi-second or stuck locally; endpoint protection, not the database |
| [`scripts/` catalogue](development/repo-maintenance-scripts.md) | DB migration checker, AI trace exporters, console guard tooling |
| [Repository hygiene](development/repo-hygiene.md) | Tracked files to untrack (`git rm --cached` commands), `data.json` plan |

---

## Integrations

| Runbook | When to use |
|---------|-------------|
| [Overview](integrations/overview.md) | LibreTranslate, Azure Files, AI providers — failure modes and links |

---

## AI System

| Runbook | When to use |
|---------|-------------|
| [Upgrade plan status](ai/ai-upgrade-plan-status.md) | Historical Phase 5 completion anchors |
| [Chat cost drivers](ai/ai-chat-cost-drivers.md) | Why token spend spikes; env knobs to tune |
| [RAG quality & embeddings](ai/rag-quality-and-embeddings.md) | Retrieval tuning, rerank/diversity flags |
| [Agent development map](ai/ai-agent-development-map.md) | Where new agent behaviour belongs in code |
| [Indicator resolution](ai/indicator-resolution.md) | Vector + optional LLM disambiguation vs keyword fallback |
| [AI detailed config](../setup/ai-configuration.md) | All AI env vars, provider keys, model selection |

---

## UI Design System

Button styles use semantic CSS variables in `app/static/css/theme.css`, `.btn` rules in `components.css`, and header actions in `executive-header.css`; Tailwind colour remap lives in `assets/tailwind.config.js`. After template/class changes run `npm run build:css` in `Backoffice/`. Full semantics table and markup patterns: [Tailwind & template safety — §5 Button design system](development/tailwind-and-template-safety.md#5-button-design-system-backoffice).

---

## Quick Reference — Most Common Tasks

### Create a new user
See [User & role management](operations/user-and-role-management.md) → Creating a user.

### Assign a user to a country
See [User & role management](operations/user-and-role-management.md) → Country assignments.

### Approve a pending access request
See [User & role management](operations/user-and-role-management.md) → Self-service access requests.

### Run the session cleanup
```bash
cd Backoffice
python -m flask cleanup-sessions
```

### Check migration heads before any schema change
```bash
cd Backoffice
python -m flask db heads
# Must return exactly ONE head. If not, resolve before proceeding.
```

### Stream production logs
```bash
az webapp log tail --name <webapp-name> --resource-group <rg-name>
```

### Check AI system health
```
GET /api/ai/v1/health
```

### Rebuild CSS after template changes
```bash
cd Backoffice
npm run build:css
```
