# Azure App Service Deployment (Backoffice)

Practical guide for deploying and operating the Flask Backoffice on Azure App Service. See [Release process](../development/release-process.md) for the full pre/post-deploy checklist.

---

## 1. Prerequisites

| Requirement | Detail |
|-------------|--------|
| Python runtime | Must match the version in App Service configuration (check `python --version` locally vs. Azure runtime) |
| `DATABASE_URL` | **PostgreSQL is required for all environments** — development, staging, production, and testing. The application uses `JSONB`, `pgvector`, and FTS GIN indexes that are incompatible with SQLite. pgvector is also required for AI RAG — see [AI configuration](../../setup/ai-configuration.md). |
| `FLASK_APP` | Set to `run.py` (repo convention) |
| `SECRET_KEY` | Must be a long random string; stable across restarts and redeploys. Set it per app (never share staging's key with production) or via a Key Vault reference |
| `REDIS_URL` | Optional but recommended for multi-worker deployments (rate limiting, session sharing) |
| AI keys | `OPENAI_API_KEY`, optionally `GEMINI_API_KEY` or Azure OpenAI credentials — see [AI configuration](../../setup/ai-configuration.md) |

---

## 2. Key Application Settings (Azure App Service)

Configure these in Azure Portal → App Service → Configuration → Application settings.

### Staging and production are separate apps (not slots)

The GitHub workflows deploy two **separate App Services** - `ifrc-databank-staging-2` (staging) and
`ifrc-databank-app` (production) - each with its own app settings, database, Redis and storage. **Deployment
slots are not used**, so there is no slot swap and no sticky/non-sticky classification: every setting lives on
exactly one app and must be set on each environment explicitly.

Per-environment values that must differ between the two apps (and must never be copied from one to the other):

- `DATABASE_URL` - each environment points at its own PostgreSQL database
- `SECRET_KEY` - different per environment
- `REDIS_URL` - separate Redis instances
- Provider API keys (`OPENAI_API_KEY`, etc.) - staging usually uses a different key/quota
- `STATIC_CDN_URL` - staging uses the `static-staging` blob container, production uses `static`

Code-coupled settings (`FLASK_APP`, `AI_AGENT_ENABLED`, `AI_EMBEDDING_PROVIDER`, feature flags) should be kept
identical so staging is a faithful rehearsal for production - compare them with `az webapp config appsettings list`
before a release. Prefer [Key Vault references](https://learn.microsoft.com/azure/app-service/app-service-key-vault-references)
(`@Microsoft.KeyVault(SecretUri=...)`) for secrets instead of plain values.

> If deployment slots are introduced later, re-add a sticky-settings section; until then do not follow any slot-swap instructions found in older docs.

### Upload temp directory (`UPLOAD_FOLDER`)

`UPLOAD_FOLDER` is the local scratch directory. With `UPLOAD_STORAGE_PROVIDER=azure_blob` (set automatically when `AZURE_STORAGE_CONNECTION_STRING` is present), uploaded files go to `AZURE_STORAGE_CONTAINER` on that storage account. Changing `UPLOAD_FOLDER` does not change the account or the container. On blob storage the process only creates `UPLOAD_FOLDER/temp`.

Since commit `c8ad926a` (7 December 2026, review item OPS-8) the default image runs as the unprivileged user `app` (uid 10001), not root. `init_upload_storage` creates that directory during `create_app`, and `flask db upgrade` imports the app before migrations run. A path uid 10001 cannot create makes the container exit 1. Azure still reports the site as Running, and `/health` stays on the platform 503 page. The Dockerfile creates `/data/uploads` and `/app/instance` and gives them to uid 10001. `/home/site/wwwroot/uploads` is not writable: `WEBSITES_ENABLE_APP_SERVICE_STORAGE=false`, and uid 10001 cannot create `/home/site`.

Set `UPLOAD_FOLDER=/data/uploads` on every app that runs this image, before the new container starts. The one-time bootstrap `Backoffice/azure/azure-deploy.ps1` used to write `/home/site/wwwroot/uploads`; that is the value staging and production still had. On 8 December 2026 the non-root image (`31d3a717`) crash-looped on staging until the setting was changed, after which the log read `Azure Blob storage active — local temp dir: /data/uploads/temp` and migrations ran. Production (`ifrc-databank-app`) still has `/home/site/wwwroot/uploads` and is still on `databank_backend:production` from 7 November 2026, which runs as root, so the live site is fine. Apply `/data/uploads` before the first container built from `c8ad926a` or later is started. Applying it earlier is safe on that November image (root can create `/data/uploads`; the blob account stays the same) and recycles the app. Starting the new image while the old path is still set crash-loops production the same way.

---

## 3. Startup Command

Azure App Service needs to know how to start the Flask app. Ensure the startup command (or `web.config` / Procfile) is configured to run:

```bash
gunicorn --config=config/gunicorn.conf.py run:app
```

The Docker image's `entrypoint.sh` already starts Gunicorn with this command and the image defaults to `FLASK_CONFIG=production`; local development must opt in with `FLASK_CONFIG=development`. The repository `Procfile` / `.deployment` / `startup.sh` belong to the legacy code-based (Oryx/ZIP) deployment and are not used by the container - they are marked LEGACY.

Or inline (override specific settings via env vars listed in §3a):
```bash
gunicorn --bind=0.0.0.0:8000 --workers=4 --worker-class=gthread --threads=4 --timeout=120 run:app
```

> WebSocket (`/api/ai/v1/ws`) requires a worker class that supports long-lived connections (`gthread` supports this). If an Application Gateway is in front, set its backend timeout ≥ 300s to accommodate AI SSE streams.

### 3a. Recommended Application Settings (avoid 502/504)

Set these in Azure Portal → App Service → Configuration → Application settings:

| Setting | Recommended value | Why |
|---------|------------------|-----|
| `GUNICORN_TIMEOUT` | `60` (config default) | Under the `gthread` worker class this is a **dead-worker detector, not a request timeout** — the main loop heartbeats while requests run on pool threads, so a stuck request never trips it (App Gateway 504s the client at ~30s regardless). It must comfortably exceed worst-case recycle teardown: `GUNICORN_GRACEFUL_TIMEOUT` (15s) + scheduler shutdown wait (10s). The former 25s default made recycles a coin-flip and caused the 2026-07-16 `WORKER TIMEOUT` bursts; values like 120 just delay dead-worker replacement |
| `GUNICORN_WORKERS` | `3` or `4` (explicit) | Prevents auto-detection from over-provisioning workers that exhaust RAM; scale App Service plan instead |
| `GUNICORN_THREADS` | `8` (config default) | Concurrent request slots per worker (I/O-bound app). Also drives the per-worker WebSocket budget (`threads − WS_RESERVED_HTTP_THREADS`); the gunicorn config writes the effective value back into the env so `ws_manager` sees it |
| `GUNICORN_KEEPALIVE` | `75` (config default) | Backend keepalive should outlive App Gateway's connection reuse so gunicorn never closes an idle connection the gateway is about to reuse (sporadic 502s). Idle sockets sit in the poller, not on threads |
| `GUNICORN_MAX_REQUESTS` | `500` | Workers recycle more often but with smaller per-worker memory footprint; jitter spreads restarts |
| `GUNICORN_MAX_REQUESTS_JITTER` | `100` | Prevents all workers from recycling simultaneously |
| `SCHEDULER_LOCK_FAIL_OPEN` | unset | Scheduler-lock filesystem errors **fail closed** (worker skips starting the scheduler) because duplicate schedulers have sent duplicate digest emails before. Set `true` only as a temporary escape hatch if lock-file I/O is broken and the scheduler must run |
| `DB_STATEMENT_TIMEOUT_MS` | `120000` | Kills runaway DB queries (2 min) so pool connections aren't held indefinitely |
| `DB_CONNECT_TIMEOUT` | `10` | Aborts stalled PostgreSQL TCP handshakes (e.g. private-endpoint cold start) |
| `SQLALCHEMY_POOL_TIMEOUT` | `15` (config default) | Max wait for a free pool connection. Must stay **well below the App Gateway's ~30s**; a longer value (the old template said `60`) keeps the thread blocked after the client already received 502/504, so light polls such as `/notifications/api/count` queue behind it. Pool wait + query time must fit in ~30s |
| `DB_TCP_USER_TIMEOUT_MS` | `20000` (config default; `0` disables) | Drops a black-holed DB socket in seconds (with TCP keepalives, also set by default). Without it `pool_pre_ping`'s `SELECT 1` on a dead connection can block a request thread for minutes |
| `WEBSITES_CONTAINER_START_TIME_LIMIT` | `230` | Azure waits up to this many seconds for the container to pass the startup/warmup probe. Entrypoint (translations + migrations + tour JSON + Gunicorn) needs **~45s** before `/health/live` returns 200; without this setting prod saw `ContainerStartupFailure` ~7s after a health-check config change (2026-07-30). Use `230` (platform default ceiling) or higher if startup still races |
| `WEBSITE_HEALTHCHECK_PATH` | `/health/live` | App Service health probe path (Monitoring → Health check). Use the **liveness** route: it does no I/O, so a database or Redis outage does not make Azure recycle every instance. `/health/ready` (DB + Redis, returns **503** when a dependency is down) is for the deploy smoke test and external monitors, not for the instance probe. `/health` remains for backward compatibility (no DB check by default; `HEALTH_CHECK_DB`, and `HEALTH_FAIL_ON_DB_ERROR=true` makes it return 503). Do **not** enable until `WEBSITES_CONTAINER_START_TIME_LIMIT` comfortably exceeds cold-start duration |
| `WEBSITE_HEALTHCHECK_MAXPINGFAILURES` | `10` | Consecutive probe failures before Azure replaces the instance |
| `ENABLE_SSH` | unset | Starts the container's OpenSSH daemon (port 2222, reachable only through the Kudu/SCM tunnel). **Only works on an image built with `ENABLE_SSH_SERVER=true`** - the default image has no sshd and runs as a non-root user. Off by default; set temporarily for break-glass access. See [Container SSH access](../operations/container-ssh-access.md) |
| `REDIS_URL` | `rediss://<host>:6380/0` | Cross-worker coordination (not sessions). **SKU:** [Azure Managed Redis Balanced B0 — West Europe](redis-provisioning.md). |

> **Redis SKU:** [Redis provisioning](redis-provisioning.md) — **Azure Managed Redis Balanced B0** (~CHF 11/mo staging single-node, ~CHF 22/mo prod two-node HA in West Europe).
| `SCHEDULER_DISABLE_ALL_WORKERS` | `true` (if using Azure Function/Container Jobs for background tasks) | Prevents N schedulers running the same DB jobs N times in parallel |

> **Without `REDIS_URL`**: enable **ARR Affinity** (Azure Portal → App Service → Configuration → General settings → ARR Affinity = **On**) so Flask sessions are reliably routed to the same worker.

> **With `REDIS_URL`**: ARR Affinity can be **Off**, which improves load distribution.

> **Scaling to ≥2 instances without Redis:** see [Multi-instance without Redis](multi-instance-without-redis.md) for the risk register (duplicate schedulers, rate limits, presence) and mitigations.

### 3b. Azure Application Gateway / Front Door timeout

If traffic passes through Application Gateway or Front Door before reaching App Service, set the **backend HTTP settings request timeout** ≥ 300s for AI chat/agent endpoints. The App Service front-end timeout (≈230s) still applies for requests that bypass the gateway.

### 3c. P&B Progress report generation

The P&B Progress tab generates multilingual HTML, PDF, Word, and figure packages via a background build (Quarto + WeasyPrint/CairoSVG). **No extra App Service settings are required** — defaults are baked into [`entrypoint.sh`](../../../entrypoint.sh) and [`plugins/ifrc/pb_progress/service.py`](../../../plugins/ifrc/pb_progress/service.py):

- Quarto (pinned `QUARTO_VERSION`, sha256-verified through the `QUARTO_SHA256` build arg / repository variable) is **baked into the image** at `/opt/quarto`; nothing is downloaded at container start any more (`entrypoint.sh` only checks the binary exists). Report rendering uses WeasyPrint and cairosvg (Cairo/Pango libraries are in the Docker image). The container runs as the non-root user `app` (uid 10001): `UPLOAD_FOLDER` must be `/data/uploads` (see [Upload temp directory](#upload-temp-directory-upload_folder)), and `/app/instance` must be writable by that uid.
- On Azure (`azure_blob` storage), the build uses `PB_BUILD_WORKERS=2` (section-level parallelism in pre_render, parallel Word/PDF when appropriate) to balance App Service memory limits. Local dev defaults to `min(4, cpu_count)` with the same parallel Word/PDF behaviour. Set Flask config `PB_BUILD_WORKERS=1` to force fully sequential builds for debugging.
- Build subprocess uses report year `2026` and blob-persisted outputs under `pb_progress/`.

Report generation is CPU- and memory-intensive; expect **5–15 minutes** per full build on P1v3. The `/generate` endpoint returns immediately after starting a background thread. Build status and outputs persist to blob storage (`pb_progress/status.json`, `pb_progress/output/*`) and survive container restarts.

---

## 3d. Container image tags and continuous deployment

Production and staging must **not** share the same mutable ACR tag (for example both pointing at `v1.7`). The GitHub workflow **Deploy to Webapp** and the break-glass script `azure-webapp/azure_webapp_deploy.ps1` (see [`azure-webapp/README.md`](../../../../azure-webapp/README.md)) push environment-scoped tags:

| Environment | ACR tag | App Service |
|-------------|---------|-------------|
| Staging | `ifrcimage.azurecr.io/databank_backend:staging` | `ifrc-databank-staging-2` |
| Production | `ifrcimage.azurecr.io/databank_backend:production` | `ifrc-databank-app` |

Each build also pushes an immutable tag `ifrcimage.azurecr.io/databank_backend:<git-sha>`, and **the deploy step points the App Service at that immutable tag** (not at the mutable `staging` / `production` tag), so the running image is always traceable and a rollback is just "deploy the previous `<git-sha>`". An image built with `ENABLE_SSH_SERVER=true` (workstation script `-EnableSshServer`) is tagged `<git-sha>-ssh` and never moves the mutable tag.

**`DOCKER_ENABLE_CI` on production must be `false`.** When it is `true`, Azure registers an ACR webhook and auto-pulls whenever the configured tag is pushed. If staging and production both used the same tag, a staging deploy would update production without an explicit production workflow run.

Recommended settings:

| App | `DOCKER_ENABLE_CI` | Container image |
|-----|-------------------|-----------------|
| `ifrc-databank-app` (prod) | **`false`** | `…/databank_backend:production` |
| `ifrc-databank-staging-2` | `false` (workflow deploys explicitly) or `true` with webhook scoped to **`staging`** only | `…/databank_backend:staging` |

After merging the workflow change, run **Deploy to Webapp → Production** once so production pulls the `production` tag (prod may still be on legacy `v1.7` until then; disabling `DOCKER_ENABLE_CI` prevents further accidental cross-environment pulls).

---

## 4. Deploy Sequence

Deploys are driven by **Actions -> Deploy to Webapp** ([`deploy-to-webapp.yml`](../../../../.github/workflows/deploy-to-webapp.yml) /
[`deploy-to-webapp-target.yml`](../../../../.github/workflows/deploy-to-webapp-target.yml)). Staging and production are separate apps;
the safe order is **staging first, verify, then production**.

```
1. Merge to main. Production only deploys from main. The deploy workflow records
   "Backoffice CI gate" and continues even when it is not green (enforcement is pending;
   see `.github/workflows/SETUP.md`). Confirm a single migration head locally if migrations changed:
   python -m flask db heads        → must be ONE head   (CI also checks this)

2. Run "Deploy to Webapp" -> environment = Staging.
   - verify -> build image (:<sha>) -> deploy -> upload static assets -> restart
   - the smoke job polls <STAGING_BASE_URL>/health/ready until it reports the new git_sha
   - migrations run automatically at container start (entrypoint.sh: flask db upgrade)

3. Run the manual smoke checklist on staging (see §6).

4. Run "Deploy to Webapp" -> environment = Production (same commit).

5. Verify production (§6) and monitor logs for 10+ minutes:
   az webapp log tail --name ifrc-databank-app --resource-group ifrcpunifiedplanning-rg001
```

The deploy job summary records the **previous image** and the new immutable tag - keep that for rollback (§7).

**If the deployment includes only code changes (no migrations):** the flow is identical; migrations are a no-op.

---

## 5. Streaming Logs

Requires Azure CLI authentication (`az login`) and appropriate subscription permissions.

```bash
# Stream live stdout/stderr
az webapp log tail --name <webapp-name> --resource-group <resource-group-name>

# Filter to application logs only (exclude IIS/platform)
az webapp log tail --name <webapp-name> --resource-group <rg-name> --provider application

# Download log archive for a time window
az webapp log download --name <webapp-name> --resource-group <rg-name> --log-file incident-logs.zip

# Inspect a security-event row on the live DB (read-only)
azure_webapp_tools.bat prod security-event 894
azure_webapp_tools.bat prod security-event --list --unresolved --severity high
```

---

## 6. Smoke Test Checklist

Run after every deployment to staging and production:

```
[ ] Readiness: GET /health/ready → 200 with {"status": "ready", "git_sha": "<deployed sha>"} (the deploy workflow checks this automatically)
[ ] Anonymous: root URL / health landing → HTTP 200
[ ] Authenticated: login as System Manager → admin dashboard loads
[ ] Form: load an entry form for a known assignment → no JS errors
[ ] Admin: load Assignment Management page → list loads
[ ] AI health: GET /api/ai/v1/health → { "status": "ok" }
[ ] Migration: python -m flask db current → matches expected revision
[ ] Logs: no ERROR or CRITICAL in first 2 minutes of startup
```

---

## 7. Environments and Rollback

### Environment strategy

| Environment | App Service | ACR mutable tag | Purpose |
|-------------|-------------|-----------------|---------|
| Staging | `ifrc-databank-staging-2` | `:staging` | Pre-production validation |
| Production | `ifrc-databank-app` | `:production` | Live environment - users access this |

**Always deploy to Staging first, verify, then deploy Production.** Never deploy directly to production unless it is an emergency hotfix with confirmed minimal risk. (Deployment slots are not used - older versions of this document described slot swaps; that never matched the workflows.)

### Rollback = redeploy the previous immutable image

Every deploy points the app at `ifrcimage.azurecr.io/databank_backend:<git-sha>`, and every `<git-sha>` image stays in ACR. To roll back:

1. Find the previous good commit SHA: the **Record the currently deployed image** step in the previous deploy's job summary shows it (`DOCKER|ifrcimage.azurecr.io/databank_backend:<sha>`), or `git log` / the Actions run history.
2. Repoint the container at that image (the Actions form does not offer this; restoring a `rollback_to_sha` input is a TODO in `.github/workflows/SETUP.md`):

```bash
az webapp config container set \
  --name <webapp-name> --resource-group <rg-name> \
  --container-image-name ifrcimage.azurecr.io/databank_backend:<previous-sha>
az webapp restart --name <webapp-name> --resource-group <rg-name>
```

3. Run the smoke checklist (§6). `/health/ready` should report the SHA you restored.

From a workstation, `azure-webapp/azure_webapp_deploy.ps1 -SkipBuild` redeploys the image for the commit you have checked out, when that tag is already in ACR.

**Schema caveat:** a rollback does not revert the database. If migrations ran against the production DB, the previous image must be forward-compatible with the applied migrations, or you restore from a DB snapshot (see [Backup & restore](../data/backup-and-restore.md)). The `az` commands above change only the running image. Blob static files stay as last uploaded; if the restored commit's JS/CSS differ, upload them from that commit (`azure_webapp_deploy.ps1 -SkipBuild -ForceStaticUpload` with that commit checked out).

---

## 8. Multi-Worker Considerations

| Feature | Without Redis | With Redis |
|---------|--------------|-----------|
| Session sharing | Requires ARR Affinity (sticky sessions) | Shared across workers — no affinity needed |
| Rate limiting (authenticated APIs / AI) | Per-process (inconsistent) | Cross-worker (consistent) |
| AI WebSocket (`/api/ai/v1/ws`) | Requires affinity or single worker | Requires affinity or single worker |
| Presence heartbeats | In-memory (per-worker, clears on restart) | Redis-backed (shared, survives restart) |

**Recommendation:** Configure `REDIS_URL` for any deployment with 2+ workers. Provision **[Azure Managed Redis Balanced B0 — West Europe](redis-provisioning.md)** (Private Link; ~CHF 22/mo two-node HA).

**ARR Affinity:** Enable in Azure Portal → App Service → Configuration → General settings → ARR Affinity = On. Required when Redis is not configured.

---

## 9. PostgreSQL restore (Flexible Server and private endpoints)

If production uses **Azure Database for PostgreSQL Flexible Server** with **private networking only** (no public access):

- Restoring from backup typically provisions a **new** Flexible Server — hostname and connection targets change.
- **Private endpoints are not carried over** to the new server; the **infrastructure team must recreate them** (and Private DNS / VNet linkage as per your standard) before App Service can connect again.
- After infra validates connectivity, update **`DATABASE_URL`** (and any Key Vault references) to point at the restored instance, then run post-restore checks.

Full sequence, RTO guidance, and verification checklist: **[Backup & restore](../data/backup-and-restore.md)** (§2 — Azure Flexible Server restore and private networking; §6 — post-restore verification).

---

## 10. Rollback Playbook

| Scenario | Action |
|----------|--------|
| Bad code, no migration | Redeploy the previous `<git-sha>` (§7) |
| Bad code, migration already applied | Restore DB from snapshot, then redeploy the previous `<git-sha>` |
| Bad config change | Revert the changed setting in App Service configuration |
| Bad migration only (code OK) | Restore DB from snapshot; re-deploy old migration set |
| New build never becomes ready (smoke job red) | Roll back as above; inspect `az webapp log tail` and `/health/ready` for which dependency failed |

> **Never run `flask db downgrade` in production** without a written recovery plan and a confirmed DB snapshot. Prefer forward-fix migrations or snapshot restore.

---

## 11. Related Runbooks

- [Release process](../development/release-process.md) — branch, pre-release, post-deploy checklist
- [Flask-Migrate & pgvector](../data/flask-migrate-and-pgvector.md) — migration safety
- [Logging & health](../observability/logging-and-health.md) — reading logs, health endpoints
- [Security setup](../../setup/security.md) — secrets, CORS, rate limiting
- [AI configuration](../../setup/ai-configuration.md) — provider keys, model settings
