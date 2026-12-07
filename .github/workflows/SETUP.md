# GitHub Actions Setup Guide

How the CI/CD workflows in this folder are wired, which secrets and variables they need, and the
one-time repository settings that cannot be committed (branch ruleset, Azure OIDC). The previous
version of this file described a single `azure-deploy.yml` ZIP-deploy workflow that no longer exists.

---

## Workflow map

| Workflow | Trigger | Purpose |
|---|---|---|
| `backoffice-ci.yml` | every PR to `main`/`develop`, pushes to `main`/`develop`, manual | Guards, ruff, Bandit, markdown links, mapped/smoke pytest, migration checks, CSS drift, vitest. Final job **Backoffice CI gate** always reports - this is the one required check. |
| `nightly-tests.yml` | nightly 02:30 UTC, manual | Full pytest suite + coverage artifact, vitest coverage, browser e2e (`E2E_BROWSER=1`). |
| `security-scan.yml` | every PR, push to `main`, weekly (Mon 03:00 UTC), manual | Gitleaks CLI, Bandit (new HIGH fails), custom secret scan, pip-audit, npm audit. Required check: **Security Summary**; **Gitleaks Secret Scan** is also required. |
| `codeql.yml` | PRs, pushes to `main`/`develop`, weekly (Mon 04:00 UTC), manual | CodeQL (python + javascript-typescript). |
| `plugin-contract.yml` | every PR and push to main/develop (no path filter) | Plugin contract (see `Backoffice/plugins/README.md`). |
| `dependency-review-on-pr.yml` | PRs | GitHub dependency review. |
| `dependency-audit-on-demand.yml` | manual | Full pip/npm audit report (artifact). |
| `deploy-to-webapp.yml` -> `deploy-to-webapp-target.yml` | manual | verify -> build -> deploy -> smoke test (see below). |
| `restart-webapp.yml` | manual | Recycle an App Service. |
| `load-database-dump-to-stage.yml` | manual | Restore a dump into staging (also used for the quarterly restore drill). |
| `k6-load-test.yml`, `azure-load-test.yml` | manual | Load tests (`k6-load-tests/`, `Backoffice/azure/loadtest/`). |
| `deploy-mcp.yml` | manual | Build/deploy the MCP server image. |
| `android-build.yml`, `ios-build.yml`, `ios-regenerate-podfile-lock.yml`, `mobileapp-analyze.yml` | manual / PR | Mobile app builds and analysis. |

Every job has a `timeout-minutes`, and every workflow has a `concurrency` group (deploys queue per
environment; PR runs cancel superseded runs).

Third-party actions are pinned to full commit SHAs with the tag in a trailing comment, and
`.github/dependabot.yml` bumps them weekly.

---

## Deploying the Backoffice

Run **Actions -> Deploy to Webapp -> Run workflow**. Deployment is manual only (there is no `release`
trigger any more).

1. **verify** - Production must run from `main`. The commit must have a green **Backoffice CI gate**
   check run (the job waits up to ~20 min for an in-flight run). `skip_ci_check` is honoured for
   Staging only.
2. **build** - builds `Backoffice/Dockerfile`, pushes `:<sha>` (immutable) and the mutable
   `:staging` / `:production` tag. `enable_ssh_server` builds the sshd variant as `:<sha>-ssh` and does
   **not** move the mutable tag.
3. **deploy** - points the App Service at the immutable `:<sha>` image, uploads static assets to blob
   storage, restarts. The job summary records the *previous* image for rollback.
4. **smoke** - polls `<base-url>/health/ready` until it returns 200 **and** reports the deployed `git_sha`.

**Rollback:** run the same workflow with `rollback_to_sha` = the previously deployed full commit SHA.
The build is skipped and the app is repointed at the existing `:<sha>` image. See
`Backoffice/docs/runbooks/deployment/azure-app-service.md`.

### Repository secrets and variables

| Name | Kind | Used by |
|---|---|---|
| `ACR_USERNAME`, `ACR_PASSWORD` | secret | image push to `ifrcimage.azurecr.io` |
| `AZURE_CREDENTIALS` | secret (per environment) | `azure/login` service-principal JSON (default auth) |
| `AZURE_WEBAPP_PUBLISH_PROFILE` | secret (per environment) | `azure/webapps-deploy` (default auth) |
| `AZURE_STORAGE_CONNECTION_STRING` | secret (per environment) | static asset upload |
| `STAGING_BASE_URL`, `PRODUCTION_BASE_URL` | variable | smoke test base URL (no trailing slash). Unset = smoke test skipped with a warning. |
| `QUARTO_SHA256` | variable | sha256 of the Quarto `.deb` baked into the image; empty = unverified download (warning). |
| `AZURE_USE_OIDC`, `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` | variables | optional passwordless Azure login (below) |
| `ALEMBIC_UPGRADE_ENFORCE`, `ALEMBIC_DRIFT_ENFORCE`, `CSS_DRIFT_ENFORCE` | variables (`true`) | turn the migration-upgrade, model-drift and CSS-drift checks from warnings into failures |
| `MOBILE_APP_API_KEY`, `MAPBOX_ACCESS_TOKEN`, `SENTRY_DSN` | secrets | mobile builds (below) |

> `GITLEAKS_LICENSE` is **no longer needed**: the workflow runs the MIT-licensed gitleaks CLI
> (pinned version + sha256) instead of `gitleaks/gitleaks-action`, which requires a paid licence on
> organisation-owned repositories (this repo is also pushed to the `IFRC-C2` org).

### Optional: passwordless Azure login (OIDC)

The deploy workflow can log in without a stored secret. This is **opt-in** and needs a one-time
setup in Entra ID by someone with rights on each subscription:

1. Create (or reuse) an app registration / service principal per environment.
2. Add a **federated credential** (Entra -> App registrations -> Certificates & secrets -> Federated credentials):
   - Issuer `https://token.actions.githubusercontent.com`
   - Subject `repo:<owner>/<repo>:environment:production` (and a second one for `environment:staging`)
   - Audience `api://AzureADTokenExchange`
3. Grant the principal `Contributor` on the App Service (or its resource group) and `AcrPull`/`AcrPush` as needed.
4. Set repository variables `AZURE_USE_OIDC=true`, `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`
   (`subscription-id` is taken from the workflow's per-environment config).
5. Run a Staging deploy. When it works, delete `AZURE_CREDENTIALS` and `AZURE_WEBAPP_PUBLISH_PROFILE`.

---

## Branch protection (ruleset) - one-time, repo admin

`.github/ruleset-protect-main.json` is the source of truth but GitHub does not apply it
automatically. It requires: PR with **1 approval**, resolved review threads, and the status checks
**Backoffice CI gate**, **Gitleaks Secret Scan**, **Analyze (CodeQL)** and **Plugin contract**; no
force-push, no deletion.

1. GitHub -> repository **Settings -> Rules -> Rulesets -> New ruleset -> Import a ruleset**.
2. Upload `.github/ruleset-protect-main.json` (or edit the existing "Protect main" ruleset to match).
3. Confirm enforcement is **Active** and the four checks above are listed under *Require status checks*
   (they only become selectable after each has run once on the repository).
4. Do this on every remote that should enforce it (`origin`, and the `IFRC-C2` organisation repository).

Because `backoffice-ci.yml` has no `paths:` filter, the gate always reports - documentation-only or
Website-only PRs are not blocked waiting for a check that never runs.

---
## 📱 Mobile App Build Secrets

The iOS and Android build workflows require API keys to be configured as GitHub Secrets.

### Required Secrets for Mobile App Builds

| Secret Name | Description | Required For |
|-------------|-------------|--------------|
| `MOBILE_APP_API_KEY` | DB-managed API key: Bearer `/api/v1` and `X-Mobile-Auth` on notification routes | All builds |
| `MAPBOX_ACCESS_TOKEN` | Public Mapbox token for home FDRS map tiles (optional; Carto fallback if unset) | Map styling in CI builds |
| `SENTRY_DSN` | Sentry error tracking DSN (optional) | Error tracking |

### Setting Up Mobile App Secrets

1. **Go to GitHub repository settings:**
   - Navigate to: https://github.com/haythamsoufi/humdatabank/settings/secrets/actions
   - Or: Repository → Settings → Secrets and variables → Actions

2. **Add each secret:**
   - Click **"New repository secret"**
   - Add each secret with the exact name listed above
   - **Value:** Your actual API key value
   - Click **"Add secret"**

3. **Verify secrets are set:**
   - You should see the required secrets listed with green checkmarks

### How API Keys Are Used

The mobile app workflows pass these secrets via `--dart-define` flags during the build process:

```bash
flutter build ios --release \
  --dart-define=MOBILE_APP_API_KEY="${{ secrets.MOBILE_APP_API_KEY }}" \
  --dart-define=MAPBOX_ACCESS_TOKEN="${{ secrets.MAPBOX_ACCESS_TOKEN }}" \
  --dart-define=SENTRY_DSN="${{ secrets.SENTRY_DSN }}"
```

The app code reads these values using `String.fromEnvironment()` with fallback to `.env` file (for local development).

### Local Development

For local development, you can create a `.env` file in the `MobileApp` directory:

```
MOBILE_APP_API_KEY=your_api_key_here
MAPBOX_ACCESS_TOKEN=pk.your_public_mapbox_token
SENTRY_DSN=your_sentry_dsn_here
```

**Note:** The `.env` file is gitignored and not included in Flutter assets to avoid build errors in CI.

### Troubleshooting Mobile App Builds

**❌ Build fails: "MOBILE_APP_API_KEY not found"**

- Verify the secret exists in GitHub: https://github.com/haythamsoufi/humdatabank/settings/secrets/actions
- Check that the secret name is exactly `MOBILE_APP_API_KEY` (case-sensitive)
- Ensure the workflow is using `${{ secrets.MOBILE_APP_API_KEY }}` syntax

**❌ Build succeeds but app can't authenticate**

- Verify the API keys are correct
- Check that the keys match what the backend expects
- For local development, ensure `.env` file exists and is properly formatted

---
