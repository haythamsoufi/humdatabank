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

Third-party actions are pinned to full commit SHAs with the tag in a trailing comment.
`.github/dependabot.yml` does not open version-update pull requests; bump those SHAs by hand.

---

## Deploying the Backoffice

Run **Actions -> Deploy to Webapp -> Run workflow**. Deployment is manual only (there is no `release`
trigger any more).

The Run workflow form asks for the target environment, a release label, and whether to restart
after deploy. Nothing else.

1. **verify** - Production must run from `main`. The **Backoffice CI gate** for this commit is
   recorded in the log and does **not** block the deploy (pending; see below).
2. **build** - builds `Backoffice/Dockerfile`, pushes `:<sha>` (immutable) and the mutable
   `:staging` / `:production` tag.
3. **deploy** - sets `UPLOAD_FOLDER=/data/uploads` and `OPENAI_APPS_CHALLENGE` on the App Service, points it at the immutable
   `:<sha>` image, uploads static assets to blob storage, restarts. The job summary records the
   *previous* image and the previous `UPLOAD_FOLDER` for rollback.
4. **smoke** - polls `<base-url>/health/ready` until it returns 200 **and** reports the deployed `git_sha`. Production also checks that `/.well-known/openai-apps-challenge` returns the ChatGPT plugin domain-verification token.

**Rollback:** repoint the App Service at the previous `:<sha>` image with `az webapp config container set`
(then restart). Steps are in `Backoffice/docs/runbooks/deployment/azure-app-service.md` §7. From a
workstation, `azure-webapp/azure_webapp_deploy.ps1 -SkipBuild` does the same thing for the commit you
have checked out, as long as that image is already in ACR.

### Hidden deploy inputs (TODO)

`deploy-to-webapp-target.yml` still accepts three break-glass inputs. `deploy-to-webapp.yml` does not
put them on the Run workflow form, so a normal deploy cannot set them. Put them back on
`workflow_dispatch` and pass them through `with:` when they should show up again.

| Input | What it does | Use it again for |
|---|---|---|
| `rollback_to_sha` | Skip the build and redeploy an existing immutable `:<sha>` image (full 40-character commit SHA). | Rolling back from the Actions page instead of the Azure CLI. |
| `enable_ssh_server` | Ignored. `sshd` is in every image and starts unless `ENABLE_SSH=false`. The input remains so older callers do not fail. | Nothing. See `Backoffice/docs/runbooks/operations/container-ssh-access.md`. |
| `skip_ci_check` | Skip the green **Backoffice CI gate** check. Honoured for Staging only; Production always verifies. | A Staging-only escape hatch once the hard gate is back on. The workstation script still enforces the gate unless you pass `-SkipCiCheck`. |

While they stay hidden, every Actions deploy builds this commit and ships the image without sshd.

### CI gate on deploy — pending

**Deploy to Webapp** looks up **Backoffice CI gate** for the commit and continues whether that check is green, red, still running, or missing. Production still only deploys from `main`.

Turn the hard gate back on in `deploy-to-webapp-target.yml` (step `Record "Backoffice CI gate" status`): wait for an in-flight run and fail the deploy unless the check is `completed success`. Staging may keep `skip_ci_check` as the only bypass; Production should always verify.

The workstation script `azure-webapp/azure_webapp_deploy.ps1` still refuses a deploy when that check is not green (`-SkipCiCheck` is Staging only; `-BreakGlass` overrides it).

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
