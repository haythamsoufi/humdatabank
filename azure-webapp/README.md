# azure-webapp - local Azure App Service tooling

PowerShell helpers that operate on the IFRC Databank App Services from a developer machine: open an SSH
tunnel, run a remote command or maintenance script, download files, and deploy a container build. They are
convenience tooling for operators with Azure access - **the supported, audited deploy path is the GitHub
workflow** ([`deploy-to-webapp.yml`](../.github/workflows/deploy-to-webapp.yml)); see
[`Backoffice/docs/runbooks/deployment/azure-app-service.md`](../Backoffice/docs/runbooks/deployment/azure-app-service.md).

> **Agents and CI must never run these scripts.** They talk to live staging/production resources. See
> `.cursor/rules/azure-webapp-remote-ops.mdc` for the conditions under which an assistant may use them at all
> (explicit user request, PowerShell pitfalls, and the SSH tunnel prerequisites).

## Files

| File | Purpose |
|---|---|
| `azure_webapp_config.ps1` | Single source of truth for environment names, web app names, resource groups, subscriptions and local tunnel ports (`PROD` 50222, `STAGING` 50223). Edit here when a resource is renamed. |
| `azure_webapp_ssh_lib.ps1` | Shared helpers: `az webapp create-remote-connection` tunnel lifecycle (`Use-AzureWebAppTunnel`) and the SSH client invocation. |
| `azure_webapp_ssh.ps1` | Open an interactive SSH session through the tunnel. |
| `azure_webapp_run.ps1` | Run one remote command through the tunnel. |
| `azure_webapp_run_script.ps1` | Copy and run a script from `Backoffice/scripts/` (or an inline spec) inside the container. |
| `azure_webapp_run_upr_cleanup.ps1` | Wrapper for the UPR cleanup maintenance script. |
| `azure_webapp_download.ps1` | Download files from the container through the tunnel. |
| `azure_webapp_deploy.ps1` | Build and push the image to ACR, update the Web App and upload static assets from a workstation. |

## Prerequisites

- Azure CLI signed in (`az login`) with RBAC on the target Web App (and, for deploys, ACR push).
- PowerShell 7 and an OpenSSH client.
- For SSH-based scripts: the **SSH image variant** must be running (`ENABLE_SSH_SERVER=true` build **and** the
  `ENABLE_SSH` app setting). The default image has no sshd and runs as a non-root user - see
  [Container SSH access](../Backoffice/docs/runbooks/operations/container-ssh-access.md).
- Optional `azure_webapp.local.env` (gitignored) with `AZURE_STORAGE_CONNECTION_STRING` for static asset upload.

## Known limitations (read before use)

- **SSH auth mode.** `azure_webapp_ssh_lib.ps1` authenticates with the fixed Azure platform password and forces
  `-o MACs=hmac-sha1,hmac-sha1-96`. It therefore needs `SSH_AUTH_MODE=platform` (the default when `ENABLE_SSH=true`)
  and `SSH_LEGACY_CRYPTO=true` on the app. The shipped `sshd_config` is key-only; platform mode re-enables password
  login only inside containers that opted in, and logs a warning. Moving the helpers to key-based auth would let
  `SSH_AUTH_MODE=key` be used instead.
- **`azure_webapp_deploy.ps1` bypasses the workflow's safety gates.** It does not check that CI is green for the
  commit, does not restrict Production to `main`, pushes the mutable `:staging` / `:production` tag, and does not
  pass the `QUARTO_SHA256` / `ENABLE_SSH_SERVER` build arguments the workflow uses. Prefer **Deploy to Webapp**;
  use the script only for break-glass situations and record why.
- Secrets are never stored in this folder. Keep any local env file out of git.

## Health probes

The App Service health check path is **`/health/live`** (no I/O). `/health/ready` checks the database (and Redis
when configured) and returns 503 when a dependency is down; the deploy workflow's smoke job uses it. These
scripts do not call either route.
