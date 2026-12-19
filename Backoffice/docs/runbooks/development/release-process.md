# Release Process

End-to-end checklist for safely releasing a code change to staging and production. Follow in order for every non-trivial change.

---

## 1. Branching Convention

```
main              ← production-ready
  └── staging     ← mirrors staging environment (optional; some teams deploy main → staging directly)
       └── feature/<short-description>   ← development branches
       └── fix/<short-description>       ← bug fix branches
       └── hotfix/<short-description>    ← emergency production fixes
```

- **Never commit directly to `main`** — always branch + PR.
- Branch names use kebab-case: `feature/add-country-filter`, `fix/waf-payload-size`.
- Keep branches short-lived; merge and delete within the same sprint where possible.

---

## 2. Pre-Release Checklist (Before Merging to Main)

### Code checks

```bash
# In Backoffice/ — confirm migration heads before writing any new migration
python -m flask db heads
# Must be exactly ONE head

# If adding a migration:
python -m flask db migrate -m "descriptive message"
python -m flask db heads   # confirm still ONE head after generating

# CI script — check templates do not bypass console logging guard
python Backoffice/scripts/ci/check_no_console_saved_bypass.py
```

### CSS rebuild (always do this if templates changed)

```bash
cd Backoffice
npm run build:css
# Commit the updated app/static/css/output.css along with your template changes
```

> Missing this step is the most common cause of "classes are there but styles don't apply" bugs in production.

### Local smoke test

1. Start the app locally: `python run.py` in `Backoffice/`.
2. Login as System Manager.
3. Load at least one form and one admin page touched by your change.
4. Check browser console for CSP errors or JS exceptions.
5. If AI features changed: hit `GET /api/ai/v1/health` and send a test message.

---

## 3. Staging Deployment

1. Merge feature branch → staging (or main, depending on your workflow).
2. Run **Actions -> Deploy to Webapp -> Staging** (see `deployment/azure-app-service.md`). The workflow builds the image, deploys the immutable `:<sha>` tag, and its smoke job waits for `/health/ready` to report the new commit. It records "Backoffice CI gate" and does not block on it (pending; see `.github/workflows/SETUP.md`).
3. Migrations run automatically when the container starts (`entrypoint.sh` runs `flask db upgrade`). If you must run them by hand (break-glass; needs an SSH-enabled image):
   ```bash
   python -m flask db upgrade
   az webapp restart --name <webapp-name> --resource-group <rg-name>
   ```
4. **Staging smoke test:**
   - `GET /health/ready` → HTTP 200 (the deploy workflow already checks this and the reported `git_sha`).
   - Anonymous: `GET /` (or your configured health landing route) → HTTP 200.
   - Authenticated: login as a focal point + load a form.
   - Admin: load the assignment management page.
   - AI: `GET /api/ai/v1/health` → `status: ok`.

---

## 4. Production Deployment

### Go / no-go criteria

| Check | Expected |
|-------|---------|
| Staging tests passing | All smoke tests green |
| Single migration head | `flask db heads` → 1 head |
| Deploy rehearsal | `python scripts/ops/check_deploy_readiness.py --from-prod --candidate origin/main` prints `READY` or `READY WITH WARNINGS` |
| CSS rebuilt and committed | `output.css` matches templates |
| No open incident | No active production incident |
| Change window agreed | Team notified if downtime expected |

Run the rehearsal from `Backoffice/` before a production deploy that includes migrations or submission-path changes. It dumps production read-only, restores into local `hum_databank_deploy_check`, applies the candidate migrations, fails if `form_data` / repeat / dynamic rows change, then boots the candidate app and opens real assignments. `NOT READY` is a blocker. `--quick` only checks the candidate revision and the current local database. Reports land in `instance/deploy_readiness/<timestamp>/`.

### Deploy sequence

```
1. Take DB snapshot (mandatory before any migration)
2. Run "Deploy to Webapp" -> Production from main (same commit that passed on Staging).
   Migrations run at container start (entrypoint.sh).
3. Smoke job: /health/ready must report the new git_sha (automatic)
4. Verify: smoke tests on production
5. Monitor: az webapp log tail ... for 10+ minutes post-deploy
```

### Staging and production are separate apps

There are no deployment slots: staging (`ifrc-databank-staging-2`) and production (`ifrc-databank-app`) are separate App Services deployed by the same workflow. Check that `DATABASE_URL`, `SECRET_KEY`, `REDIS_URL`, `OPENAI_API_KEY` and other provider keys are set on **each** app and differ between them where intended (see [Azure App Service](../deployment/azure-app-service.md) §2).

---

## 5. Post-Deploy Verification

Run immediately after every production deploy:

```bash
# 1. Confirm migration applied
python -m flask db current
# Should match the latest revision in migrations/versions/

# 2. Confirm single head
python -m flask db heads

# 3. Tail logs for errors
az webapp log tail --name <webapp-name> --resource-group <rg-name>
```

Look for on startup:
- `WARNING ... unguarded admin route` → a new admin route was added without RBAC guard. Fix before next deploy.
- `ERROR ... migration` → migration failed; DB may be in a partial state — do not continue.

In browser:
- Open one admin page and one form page; confirm no JS console errors.
- Check any feature specifically changed in this release.

---

## 6. Rollback

### Safe rollback (within same migration revision)

If the new code has a bug but no schema change:
Repoint the app at the previous good `:<sha>` image with the Azure CLI in [Azure App Service](../deployment/azure-app-service.md) §7 (the Actions form does not take a rollback SHA; putting that input back is a TODO in `.github/workflows/SETUP.md`).

### Migration rollback (handle with extreme care)

> Prefer a **forward fix** over `db downgrade` in production.

If a migration must be reversed:
1. Restore from the pre-deploy DB snapshot (fastest, cleanest).
2. OR write a forward migration that reverses the change and deploy it.
3. Only use `flask db downgrade <revision>` on staging/dev; in production, always prefer snapshot restore.

---

## 7. Emergency Hotfix Process

For a critical production bug that cannot wait for a normal release:

1. Branch from `main`: `git checkout -b hotfix/<description> main`
2. Make the minimal fix required.
3. Test locally and on staging (abbreviated smoke test).
4. PR into `main` — get at least one review if possible.
5. Deploy directly to production using the standard deploy sequence above.
6. After production is stable, backport the fix to any long-running feature branches.

---

## 8. Key Files Reference

| File / Path | What it controls |
|---|---|
| `Backoffice/run.py` | App entry point (`FLASK_APP` env var points here) |
| `Backoffice/requirements.txt` | Python dependencies — update and commit when adding packages |
| `Backoffice/app/static/css/output.css` | Compiled Tailwind CSS — must be rebuilt and committed with template changes |
| `Backoffice/migrations/versions/` | Migration history — one file per schema change |
| `Backoffice/assets/tailwind.config.js` | Tailwind configuration — update content paths when adding new template directories |
| `.github/workflows/` | CI/CD workflow definitions (if present) |
