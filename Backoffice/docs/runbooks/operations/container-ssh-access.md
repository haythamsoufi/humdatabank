# Container SSH access (Azure App Service)

> **Audience:** ops / on-call engineers who need a shell inside the production or staging container (for example to run `scripts/ops/*` maintenance scripts or `flask` CLI commands).

Every image includes `sshd`. It starts on port 2222 unless `ENABLE_SSH=false`. The entrypoint is root only long enough to launch `sshd`, then migrations and Gunicorn run as the unprivileged user `app` (uid 10001). There is no separate SSH image.

Port 2222 is not published. The shell is reachable only through the Azure SCM/Kudu tunnel, which requires Azure RBAC on the Web App.

## Security posture

| Property | Behaviour | Where |
|---|---|---|
| sshd starts | On by default (`ENABLE_SSH=true` in the image). `false` / `0` / `no` / `off` leaves port 2222 closed. | `docker/start-ssh.sh`, sourced by `entrypoint.sh` |
| Reachability | Port 2222 is **not** exposed publicly. It is only reachable through the Azure SCM/Kudu tunnel, which requires Azure RBAC on the Web App. | Azure platform |
| Root password | Not baked into the image. In `SSH_AUTH_MODE=platform` the fixed value Azure's Portal/`az webapp ssh` proxy authenticates with is applied at container start. In `key` mode there is no password login at all. | `docker/start-ssh.sh` |
| Host keys | Generated at container start (never shared between images/instances). | `docker/start-ssh.sh` |
| Crypto | Modern KEX/ciphers/MACs only. `SSH_LEGACY_CRYPTO=true` re-adds CBC/SHA-1 (off by default). | `sshd_config` |
| Session limits | `AllowUsers root`, `MaxAuthTries 3`, `LoginGraceTime 30`, no TCP/agent/X11 forwarding, no user environment/rc files. | `sshd_config` |
| Audit trail | `LogLevel VERBOSE`, `sshd -e`: every auth attempt and session open is written to the container log stream (Log stream / Log Analytics `AppServiceConsoleLogs`). | `sshd_config`, `docker/start-ssh.sh` |
| Daemon environment | sshd runs under `env -i`; it does not carry application secrets. | `docker/start-ssh.sh` |
| Secrets in SSH sessions | Only an allowlist is copied into SSH login shells: `FLASK_CONFIG FLASK_APP DATABASE_URL SECRET_KEY MOBILE_JWT_SECRET AI_JWT_SECRET REDIS_URL`. Email, OpenAI, storage and DB-admin credentials are **not** exported. | `docker/azure-ssh-profile.sh` |

## Settings

Set as App Service **Application settings** (per app - staging and production are separate apps, there are no slots). An application setting overrides the image default.

| Setting | Default | Meaning |
|---|---|---|
| `ENABLE_SSH` | `true` (image) | Start sshd on 2222. Set `false` to close the shell without rebuilding. |
| `SSH_AUTH_MODE` | `platform` | `platform`: Portal / `az webapp ssh` work (root password auth is re-enabled at start-up with a logged WARN, keys also accepted). `key`: password auth disabled, only `SSH_AUTHORIZED_KEYS`. **Prefer `key`**: the shipped `sshd_config` is key-only (`PasswordAuthentication no`, `PermitRootLogin prohibit-password`); only `platform` mode relaxes it, via sshd command-line overrides, because Azure's proxy authenticates with a fixed platform password. |
| `SSH_AUTHORIZED_KEYS` | unset | Public keys for `root`, separated by newlines or `;`. Plain keys only (`ssh-ed25519`, `ssh-rsa`, `ecdsa-*`, `sk-*`); entries with options are rejected. Required for `key` mode. |
| `SSH_LISTEN_ADDRESS` | `0.0.0.0` | Bind address. Leave alone on App Service. Use `127.0.0.1` only for local `docker run -p` tests. |
| `SSH_LEGACY_CRYPTO` | unset | `true` to also accept aes-cbc / hmac-sha1 / group14-sha1 (only if a client cannot negotiate the modern set). |
| `SSH_SHELL_ENV_VARS` | see above | Space-separated override of the variables copied into SSH shells. |
| `SSH_SHELL_ENV` | unset | `none` exports nothing into SSH shells. |

A misconfiguration never stops the app: `start-ssh.sh` logs a `WARN: SSH: ...` line and the container continues without sshd.

## Procedure A: key mode

Use when you have the Azure CLI and an OpenSSH client and you do not want the platform password.

1. Generate a key: `ssh-keygen -t ed25519 -f ~/.ssh/bo_breakglass -C "<you>-<date>"`.
2. Set `SSH_AUTH_MODE=key` and `SSH_AUTHORIZED_KEYS="$(cat ~/.ssh/bo_breakglass.pub)"` on the Web App and restart. Leave `ENABLE_SSH` unset or `true`.
3. Confirm in the log stream: `SSH: starting OpenSSH on 0.0.0.0:2222 (mode=key ...)`.
4. Open a tunnel: `az webapp create-remote-connection --name <app> --resource-group <rg> --port 2222` (prints a local port).
5. `ssh -i ~/.ssh/bo_breakglass -p <local-port> root@127.0.0.1`. The profile script `cd`s to `/app` and exports the allowlisted env.

## Procedure B: platform mode (Portal / `az webapp ssh`)

This is what the `azure-webapp/` helpers use. No extra setting is required on an image that includes `sshd`.

1. Use Portal -> App Service -> **Development Tools -> SSH**, or `az webapp ssh --name <app> --resource-group <rg>`, or `azure-webapp/azure_webapp_run.ps1`.
2. Confirm in the log stream: `SSH: starting OpenSSH on 0.0.0.0:2222`.

The credential the Azure proxy uses is a documented, fixed platform value, so this mode is only as strong as the Azure RBAC that guards the SCM endpoint.

## Reviewing access

- Log stream / `AppServiceConsoleLogs`: search for `sshd`, `Accepted`, `Failed password`, `Invalid user`.
- Azure Activity Log: who set `ENABLE_SSH=false` or changed `SSH_AUTH_MODE`.

## Unverified assumptions (check on first use in staging)

- The Kudu/SCM tunnel client negotiates the modern-only crypto set. If Portal SSH or `az webapp ssh` fails with a key-exchange / cipher error, set `SSH_LEGACY_CRYPTO=true` temporarily and report the client version.
- The SCM container connects to the container's network address rather than loopback, hence the `0.0.0.0` default.
- `azure-webapp/azure_webapp_ssh_lib.ps1` offers `hmac-sha2-256` and `hmac-sha2-512` first, then `hmac-sha1`, so it connects to this image without `SSH_LEGACY_CRYPTO`.

## Local testing

```bash
docker build -t bo-ssh-test Backoffice
docker run --rm -e SSH_AUTH_MODE=key -e SSH_LISTEN_ADDRESS=0.0.0.0 \
  -e SSH_AUTHORIZED_KEYS="$(cat ~/.ssh/id_ed25519.pub)" -p 127.0.0.1:2222:2222 bo-ssh-test
ssh -p 2222 root@127.0.0.1
```

Unit checks: `pytest tests/unit/test_app/test_container_hardening.py` (static assertions on the Dockerfile, `sshd_config`, entrypoint and profile script, plus `sshd -t` when an sshd binary is available).

## Upgrade notes

- Images built after the December 2026 review (`ENABLE_SSH_SERVER`, tag `:<sha>-ssh`) had no `sshd` in the normal image. That split is gone: `sshd` is in every image again, and `ENABLE_SSH` defaults to `true`. `ENABLE_SSH=false` still closes the port. A deploy of this image is required before an environment that is still on the split image will accept a tunnel.

Older images baked `root:Docker!` and shared host keys into the layers. Retire those tags from the registry so those layers are no longer pullable.
