# Session Management and Presence

Operational notes for Flask-Login sessions, cleanup commands, cookie security, multi-worker affinity, and real-time presence (forms).

---

## 1. Session CLI Helpers

From `Backoffice/` with the virtual environment activated and `.env` loaded:

```bash
# Remove expired/orphaned sessions
python -m flask cleanup-sessions

# List all active sessions (inspect user, IP, last activity)
python -m flask show-all-sessions
```

**When to run `cleanup-sessions`:**
- Scheduled weekly maintenance (add to cron or Azure scheduled task).
- After a large batch of users have been deactivated.
- When the session table has grown unusually large (symptoms: slow login pages, high DB query times).

**Expected output:** A count of sessions removed. If 0 are removed repeatedly during normal operation, sessions may already be expiring naturally — that is fine.

**Session timeout:** Inactive sessions are automatically invalidated after 2 hours (configurable in `config.py`). Cleanup removes the DB rows for already-expired sessions.

### How session length is measured (`UserSessionLog`)

- **Source of truth:** `session_start`, `session_end` and `last_activity` (UTC). The UI and analytics compute length in **seconds** from these; `duration_minutes` is only the stored whole-minute floor kept for legacy rows and SQL filters.
- **Wall length** = login to close. **Active time** = login to `last_activity` (excludes idle tail).
- **Idle endings** (`ended_by` = `timeout`, `inactivity_timeout`, `timeout_and_max_duration`): the session ends at `last_activity`, not when the cleanup job noticed (`max_duration_exceeded` ends at cleanup time). Rows written before this change are corrected on read.
- **Sessions under one minute** are shown as `< 1 min` (web grid, user detail, mobile *Session logs* screen) instead of `0 min`. The session-logs API returns `duration_seconds` / `active_duration_seconds` next to the minute fields; timestamps are ISO-8601 with an explicit `+00:00` offset.
- **Cleanup job:** runs every `SESSION_CLEANUP_INTERVAL_MINUTES` (default 15) and also from *Admin → Utilities → Sessions → cleanup*; both use `cleanup_inactive_sessions`.
- **Keepalive / touches:** the form keepalive, mobile device heartbeat and per-request JWT touches refresh `last_activity` (at most every 10 s per session) without inflating `actions_performed`.
- **Paths:** `page_view_path_counts` keeps up to 50 resolved paths, then folds record IDs into `:id` templates (25 extra keys) before using `_other`.

---

## 2. Session Security

### SECRET_KEY rotation impact

`SECRET_KEY` is used to sign session cookies and Backoffice-issued Bearer JWTs. **Rotating it immediately invalidates all active sessions site-wide** — every logged-in browser session will be signed out, and existing JWTs signed with the old key cease to work.

Before rotating in production:
- Coordinate with the team — schedule during low-usage hours.
- Notify active focal points who may have unsaved form data.
- Notify operators if any API clients use JWT authentication — they must obtain fresh tokens after rotation.
- After rotation: confirm login works immediately by testing as a non-admin user.

### CSRF tokens

CSRF tokens are tied to the session. They expire when the session expires. If a user keeps a form tab open for more than 2 hours without activity:
- The session expires.
- The next form submit will fail with a CSRF error.
- User must refresh the page, log back in, and re-submit.

This is expected behaviour, not a bug. If CSRF errors happen immediately after login (within seconds), investigate whether `SECRET_KEY` is inconsistent across instances or workers.

### HTTP-only cookies

Session cookies are HTTP-only and Secure (HTTPS only). Do not modify these settings without a security review.

---

## 3. Multi-Worker and Sticky Sessions

### Azure App Service ARR Affinity

If the Backoffice runs with more than one worker instance (scale-out) and uses **server-side session storage**, users must be routed to the same worker on each request. Azure App Service uses the `ARR Affinity` cookie to achieve this.

**Check ARR Affinity is enabled** in Azure Portal → App Service → Configuration → General settings.

**Symptoms of broken affinity:**
- Users experience intermittent logouts or CSRF failures despite a short session.
- Different requests within the same user session land on different workers, each with their own session store.

### Flask session cookies (not Redis)

Backoffice login sessions are **signed cookies**, not Redis. `REDIS_URL` shares rate limits, presence, and similar coordination — it does **not** move the Flask session out of the cookie. Keep the cookie small (do not store ID tokens or other JWTs in `session`). Browsers silently drop a cookie over ~4KB; the next click then looks like a fresh unauthenticated request.

### Redis-backed coordination (preferred for multi-worker)

When `REDIS_URL` is configured:
- Cross-worker rate limiting for authenticated JSON APIs and AI routes becomes consistent.
- Presence and related in-memory stores become shared.
- **Preferred for production deployments with 2+ workers.**

Without `REDIS_URL`:
- Each worker has its own in-memory rate limiter and presence store.
- ARR Affinity must be enabled for those in-memory features.
- AI WebSocket connections (`/api/ai/v1/ws`) require ARR affinity or single-worker deployment.

### Azure B2C logout

`/logout` logs activity, blacklists the local session, signs out Flask-Login, clears
the session, and removes the mobile embed cookie before attempting B2C sign-out.
When B2C is configured and discovery supplies `end_session_endpoint`, the browser
is redirected there with the existing `AZURE_B2C_POST_LOGOUT_REDIRECT_URI` (or the
external login URL). A stored ID token is sent as `id_token_hint` when available;
its absence no longer skips B2C sign-out (the app then sends `client_id` instead, as Microsoft requires for application-isolated SSO). Localhost/127.0.0.1 redirect URIs still
use local-only logout. Missing configuration or unavailable metadata falls back
to `/login` after local cleanup; the upstream SSO session may remain active.

ID tokens are kept server-side using `store_oauth_logout_hint` (Redis when
available, otherwise process memory). A worker restart, cache expiry, or a request
to another worker without shared Redis can leave logout without a hint.

Microsoft defines `id_token_hint` as optional, but custom policies with
`EnforceIdTokenHintOnLogout` enabled (**Require ID Token in logout requests**) may
reject tokenless requests and show a B2C error instead of returning to the app.
Local logout has already completed even in that case; the application cannot
bypass the policy or guarantee upstream SSO termination without the token.
Keep hints available via shared Redis, or have the identity-policy owner permit
tokenless logout after reviewing the logout-redirect security implications.
Logs distinguish requests with/without a hint and skipped B2C logout, without
recording tokens, credentials, or credential-bearing URLs.

See Microsoft's [OIDC sign-out request documentation](https://learn.microsoft.com/en-us/azure/active-directory-b2c/active-directory-b2c-reference-oidc#send-a-sign-out-request).

---

## 4. Presence Heartbeats (Form Collaboration)

Real-time presence indicators (showing which user is currently editing a form) use **Redis or in-memory cache** — **not** the `user_activity_log` database table.

**Key rules:**
- `user_activity_log` is for meaningful audit events (login, submission, approval). Do not write heartbeat data there.
- Presence data has a short TTL (typically 60–120 seconds). Stale presence (user closed tab without logging out) clears automatically.
- If presence shows as "stuck" for a departed user: wait for TTL to expire, or flush the Redis key manually if you have Redis access.

**Endpoints:** `/api/forms/presence/...` (see source in `app/routes/forms.py` for exact paths).

---

## 5. Viewing and Terminating Sessions

### View all active sessions
```bash
python -m flask show-all-sessions
```

Output shows: session ID, user email, last activity timestamp, IP address (if recorded).

### Terminate a specific user's session

There is no single-user session termination command. Options:

1. **Deactivate the user account** (Admin → User Management → [user] → Active = No). Deactivated users cannot log in and their session is rejected on next request.
2. **Rotate `SECRET_KEY`** — terminates **all** sessions site-wide (use for security incidents only).
3. If Redis is in use and you have Redis CLI access: identify the session key and `DEL` it directly.

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---------|-------------|-----|
| Users report being logged out frequently | Session timeout set too short, or affinity broken | Check `PERMANENT_SESSION_LIFETIME` in config; enable ARR Affinity |
| Login succeeds, then the next admin/sidebar click flashes “Access denied. Please log in.” (more common on phones) | Session cookie dropped by the browser for being too large (e.g. an Azure ID token stuffed into the cookie) | Do not store JWTs in `session`; keep large per-login values (e.g. the B2C `id_token` used for logout) server-side via `store_oauth_logout_hint`/`pop_oauth_logout_hint`. Check logs for “Session cookie is … bytes”. |
| Login works, first country/entity pick returns to `/login` with “session needed a refresh / changes were not saved” (phones) | CSRF failed on the context-switch POST *and* the handler replaced the login cookie with a fresh anonymous one, so the recoverable case became a real logout | Context switch is GET (no CSRF token to go stale). An unauthenticated CSRF failure must not emit a replacement session cookie — `g.suppress_session_cookie` stops `save_session` — so a browser that merely omitted the cookie can present it on the next request and stay logged in. |
| CSRF errors immediately after login | `SECRET_KEY` inconsistent across instances/workers | Ensure the same `SECRET_KEY` is set on the app (all instances read the same app setting) |
| CSRF errors after long idle on form | Session expired (2h timeout) | Expected — user must refresh and re-login |
| Presence indicator stuck on departed user | Redis TTL not yet expired | Wait for TTL, or manually flush the Redis key |
| `cleanup-sessions` removes 0 sessions | Sessions expiring naturally before cleanup runs | Normal — no action needed |
| API client `401` after `SECRET_KEY` rotation | JWT signed with old key is invalid | Client must obtain a new token (re-authenticate) |
| Sessions not shared across workers | N/A for Flask cookies (they are client-side). In-memory rate limits/presence need Redis or ARR Affinity | Set `REDIS_URL` or enable ARR Affinity in Azure |
