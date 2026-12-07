# Data retention and bulk-send settings

Settings are read from `app.config`, then the environment, then the default. Nothing here needs a migration.

## Retention job (`data_retention`, nightly 04:15, scheduler timezone)

Implemented in `app/services/platform/data_retention.py`, scheduled in `app/runtime/scheduler.py`. A value of `0` (or negative) disables that policy. Deletes run in batches (page of ids, delete, commit) and every policy is isolated: one failure never stops the others.

| Setting | Default | Effect |
|---|---|---|
| `DATA_RETENTION_ENABLED` | `true` | Master switch. |
| `DATA_RETENTION_DRY_RUN` | `true` | Log counts only; change nothing. **On by default: no data is removed until you set it to `false`.** |
| `DATA_RETENTION_BATCH_SIZE` | `5000` | Rows per statement/commit (1..100000). |
| `DATA_RETENTION_MAX_BATCHES` | `200` | Per policy per run; the next night continues. |
| `RETENTION_LOGIN_LOG_DAYS` | `365` | `user_login_log` |
| `RETENTION_ACTIVITY_LOG_DAYS` | `365` | `user_activity_log` |
| `RETENTION_SESSION_LOG_DAYS` | `365` | `user_session_log` (by `session_start`) |
| `RETENTION_SECURITY_EVENT_DAYS` | `730` | `security_event`; unresolved high/critical events are never deleted |
| `RETENTION_ADMIN_ACTION_LOG_DAYS` | `2555` | `admin_action_log` (7 years). Also the window in which translation-review edits can be reverted |
| `RETENTION_ENTITY_ACTIVITY_DAYS` | `2555` | `entity_activity_log` |
| `RETENTION_READ_NOTIFICATION_DAYS` | `365` | Notifications read more than N days ago and never archived (archived/expired ones are handled by `cleanup_notifications`) |
| `RETENTION_PUBLIC_SUBMISSION_PII_DAYS` | `365` | `public_submission.submitter_name` / `submitter_email` set to NULL; the submission and answers stay |

Only one scheduler worker runs the job (scheduler lock).

**Enabling real deletion.** The job ships in dry-run mode (since the PL-14 config pass; earlier builds defaulted to deleting). After deploy:

1. Wait for the 04:15 run and read the `[RETENTION] ... [dry-run]` log lines: each shows how many rows each policy would remove.
2. Adjust the `RETENTION_*_DAYS` values if a count is higher than expected (`0` disables a policy).
3. Set `DATA_RETENTION_DRY_RUN=false` and restart. Only `true`/`false` are accepted in `config.py`; any other value keeps dry-run on.

All keys are declared in `config/config.py` and documented in `env.example`.

## Communication Center / push

| Setting | Default | Effect |
|---|---|---|
| `COMMUNICATION_MAX_RECIPIENTS` | `1000` | Per-send recipient cap (admin send and campaign send); inactive users are always skipped |
| `PUSH_JOB_MAX_WORKERS` | `2` | Threads for background bulk push |
| `PUSH_JOB_BATCH_SIZE` | `50` | Users per batch inside a push job |
| `TRANSLATION_REVIEW_MAX_LENGTH` | `5000` | Max characters of an inline translation edit (100..100000) |

Sends that include push answer `202` with `push_job_id` and `push_status_url` (`GET /notifications/api/admin/push-jobs/<job_id>`). Job state is in memory per worker (last 100 jobs); a status poll that lands on another worker answers 404. Notification rows are stored before the job starts, so a lost job only loses best-effort push delivery.

Overriding a recipient's notification preferences needs the RBAC permission `admin.communication.override_preferences` (system managers always pass) and writes a high-risk `notification_override_preferences` audit entry.
