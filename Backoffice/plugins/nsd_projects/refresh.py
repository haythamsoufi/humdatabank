"""Daily NSD refresh from MOMO: import the prepared master workbook with the normal NSD import.

Two ways in, one lock (``importer/lock.py``, also taken by the upload import):

* The scheduled job (core scheduler, ``NSD_REFRESH_ENABLED=true``) runs once a day at a fixed UTC time, like the
  Emergency Operations GO sync, and imports ``NSD_REFRESH_WORKBOOK``. It never runs ``NSD_REFRESH_COMMAND``: a long
  MOMO copy does not belong in a web worker's scheduler thread.
* ``flask nsd-refresh`` runs ``NSD_REFRESH_COMMAND`` first (for example: copy MOMO's tables and build the workbook),
  then the same import. Use it from cron / an App Service WebJob, and wherever ``SCHEDULER_DISABLE_ALL_WORKERS=true``.
  If the command fails, the import is skipped, so a half-built workbook is never loaded.

Whoever finds the lock taken (another instance, the scheduler, cron or an upload) skips the run; nothing runs twice.
The import never overwrites reports that already have answers unless ``NSD_REFRESH_OVERWRITE_REPORTS`` is set, and never
touches handed-in reports (see ``importer/apply.py``).

Settings (environment or app config):
    NSD_REFRESH_ENABLED             scheduled job on: true / false (default false)
    NSD_REFRESH_HOUR_UTC            hour of the daily run, UTC (default 4)
    NSD_REFRESH_MINUTE_UTC          minute of the daily run (default 40)
    NSD_REFRESH_WORKBOOK            path of the master workbook to import (required)
    NSD_REFRESH_USER_EMAIL          active (service) account the import is recorded under (required, no fallback)
    NSD_REFRESH_COMMAND             shell command run first by ``flask nsd-refresh`` only (optional)
    NSD_REFRESH_TIMEOUT_SECONDS     limit for the command (default 1800)
    NSD_REFRESH_MAX_AGE_HOURS       warn in the change log when the workbook is older (default 36; 0 = no check)
    NSD_REFRESH_OVERWRITE_REPORTS   true replaces answers in reports that are not handed in (default false)
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Optional, Tuple

from flask import current_app

SOURCE_LABEL = "Scheduled refresh"
CLI_SOURCE_LABEL = "flask nsd-refresh"


def _setting(name: str, default: Any = None) -> Any:
    value = current_app.config.get(name) if current_app else None
    if value is None:
        value = os.environ.get(name)
    return default if value is None or value == "" else value


def _flag(name: str, default: bool = False) -> bool:
    value = _setting(name)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _number(name: str, default: float) -> float:
    try:
        return float(_setting(name, default))
    except (TypeError, ValueError):
        return default


def is_enabled() -> bool:
    return _flag("NSD_REFRESH_ENABLED")


def schedule_utc() -> Tuple[int, int]:
    """(hour, minute) of the daily scheduled run, in UTC."""
    hour = int(_number("NSD_REFRESH_HOUR_UTC", 4))
    minute = int(_number("NSD_REFRESH_MINUTE_UTC", 40))
    return min(max(hour, 0), 23), min(max(minute, 0), 59)


class RefreshConfigError(RuntimeError):
    """A required refresh setting is missing or wrong."""


def import_user_id() -> int:
    """The active account named by ``NSD_REFRESH_USER_EMAIL``. There is no fallback to another account."""
    from app import db
    from app.models import User

    email = (_setting("NSD_REFRESH_USER_EMAIL") or "").strip().lower()
    if not email:
        raise RefreshConfigError("NSD_REFRESH_USER_EMAIL is not set; set it to the service account the refresh runs as.")
    users = User.query.filter(db.func.lower(db.func.trim(User.email)) == email, User.active.is_(True)).all()
    if len(users) != 1:
        raise RefreshConfigError(
            f"NSD_REFRESH_USER_EMAIL={email} matches {len(users)} active accounts; it must match exactly one."
        )
    return int(users[0].id)


def _tail(text: Optional[str], lines: int = 20) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def run_command() -> dict:
    """Run ``NSD_REFRESH_COMMAND`` (CLI only). Returns {'state': 'done'|'failed'|'skipped', ...}."""
    log = current_app.logger
    command = (_setting("NSD_REFRESH_COMMAND") or "").strip()
    if not command:
        return {"state": "skipped", "reason": "no command"}
    timeout = _number("NSD_REFRESH_TIMEOUT_SECONDS", 1800)
    log.info("NSD refresh: running the refresh command.")
    try:
        # The command comes from the operator's configuration, not from users; it may chain steps, so a shell runs it.
        result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.error("NSD refresh: the refresh command took longer than %.0f s; import skipped.", timeout)
        return {"state": "failed", "reason": "command timed out"}
    if result.returncode != 0:
        log.error("NSD refresh: the refresh command failed with code %s; import skipped.\n%s",
                  result.returncode, _tail(result.stderr or result.stdout))
        return {"state": "failed", "reason": f"command exit code {result.returncode}"}
    log.info("NSD refresh: refresh command finished.\n%s", _tail(result.stdout, 8))
    return {"state": "done"}


def run_refresh(*, with_command: bool = False, source: str = SOURCE_LABEL) -> dict:
    """One refresh under the NSD import lock: optionally the command, then the import of the workbook."""
    from plugins.nsd_projects.importer import lock

    log = current_app.logger
    workbook_path = _setting("NSD_REFRESH_WORKBOOK")
    if not workbook_path:
        log.error("NSD refresh skipped: NSD_REFRESH_WORKBOOK is not set.")
        return {"state": "failed", "reason": "NSD_REFRESH_WORKBOOK is not set"}
    try:
        user_id = import_user_id()
    except RefreshConfigError as exc:
        log.error("NSD refresh skipped: %s", exc)
        return {"state": "failed", "reason": str(exc)}
    try:
        with lock.single_import():
            if with_command:
                outcome = run_command()
                if outcome["state"] == "failed":
                    return outcome
            return _import(Path(workbook_path), user_id, source)
    except lock.ImportBusy:
        log.info("NSD refresh skipped: another NSD import or refresh is running.")
        return {"state": "skipped", "reason": "another NSD import or refresh is running"}


def scheduled_refresh() -> dict:
    """The daily scheduled job: import only, never the command."""
    return run_refresh(with_command=False, source=SOURCE_LABEL)


def _age_warning(path: Path) -> Optional[str]:
    limit = _number("NSD_REFRESH_MAX_AGE_HOURS", 36)
    if limit <= 0:
        return None
    try:
        hours = (time.time() - path.stat().st_mtime) / 3600
    except OSError:
        return None
    if hours <= limit:
        return None
    return (f"The MOMO workbook is {hours:.0f} hours old (limit NSD_REFRESH_MAX_AGE_HOURS={limit:g}); "
            "check that the MOMO export still runs.")


def _import(path: Path, user_id: int, source: str) -> dict:
    import uuid

    from app import db
    from app.services.imports.import_change_log import change_log_url_for, set_import_audit_details
    from plugins.nsd_projects import routes
    from plugins.nsd_projects.importer import apply as importer_apply
    from plugins.nsd_projects.importer import workbook

    log = current_app.logger
    if not path.is_file():
        log.error("NSD refresh: workbook %s not found; import skipped.", path)
        return {"state": "failed", "reason": "workbook not found"}
    stale = _age_warning(path)
    if stale:
        log.warning("NSD refresh: %s", stale)

    log_id = uuid.uuid4().hex
    set_import_audit_details(log_id=log_id, import_kind=routes.IMPORT_KIND, filename=path.name, dry_run=False,
                             extra={"source": source})
    try:
        book = workbook.parse(str(path))
        if book.errors:
            message = "; ".join(book.errors[:5])
            routes._safe_publish(log_id, path.name, success=False, summary=message, user_id=user_id, source=source)
            log.error("NSD refresh: the workbook has errors; import skipped: %s", message)
            return {"state": "failed", "reason": message}
        overwrite = _flag("NSD_REFRESH_OVERWRITE_REPORTS")
        result = importer_apply.run(book, user_id, overwrite, progress=lambda *_: None, cancelled=lambda: False)
        if result.get("busy"):
            return {"state": "skipped", "reason": "another NSD import or refresh is running"}
        messages = ([stale] if stale else []) + list(result.get("messages") or [])
        summary = routes._nsd_summary(result, "done")
        routes._safe_publish(
            log_id, path.name,
            success=not result.get("failed"),
            summary=summary,
            stats=result.get("stats") or {},
            messages=messages,
            failed=result.get("failed") or 0,
            user_id=user_id,
            source=source,
        )
        log.info("NSD refresh: %s Change log: %s", summary, change_log_url_for(log_id))
        return {"state": "done", "summary": summary, "change_log_id": log_id, "failed": result.get("failed") or 0}
    finally:
        db.session.remove()
