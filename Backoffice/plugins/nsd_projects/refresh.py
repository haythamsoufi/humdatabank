"""Refresh NSD projects from MOMO when the application starts, then once a day.

Works like MOMO's own start-up refresh: an optional command first brings the source up to date (for example: copy
MOMO's tables and build the master workbook), then the master workbook is imported with the normal NSD import. If the
command fails, the import is skipped, so a half-built workbook is never loaded. The import never overwrites reports
that already have answers unless ``NSD_REFRESH_OVERWRITE_REPORTS`` is set.

Off unless ``NSD_REFRESH_ENABLED`` is true. It runs as a core scheduled job (one worker, skipped in tests and
migrations; in development the scheduler itself needs ``SCHEDULER_ENABLED=true``). A run within
``NSD_REFRESH_MIN_INTERVAL_MINUTES`` of the previous one is skipped, so restarts and code reloads do not repeat it.

Settings (environment or app config):
    NSD_REFRESH_ENABLED               true / false (default false)
    NSD_REFRESH_COMMAND               shell command run first (optional)
    NSD_REFRESH_WORKBOOK              path of the master workbook to import (required)
    NSD_REFRESH_TIMEOUT_SECONDS       limit for the command (default 1800)
    NSD_REFRESH_INTERVAL_HOURS        hours between runs after the first (default 24)
    NSD_REFRESH_MIN_INTERVAL_MINUTES  skip a run this soon after the previous one (default 60)
    NSD_REFRESH_OVERWRITE_REPORTS     true replaces answers in existing reports (default false)
    NSD_REFRESH_USER_EMAIL            account the import is recorded under (default: the first System Manager)
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from flask import current_app

SOURCE_LABEL = "Scheduled refresh"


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


def interval_hours() -> float:
    return max(1.0, _number("NSD_REFRESH_INTERVAL_HOURS", 24))


def _stamp_path() -> Path:
    return Path(current_app.instance_path) / "nsd_refresh_last_run.txt"


def _ran_recently() -> bool:
    minutes = _number("NSD_REFRESH_MIN_INTERVAL_MINUTES", 60)
    try:
        last = float(_stamp_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return time.time() - last < minutes * 60


def _stamp() -> None:
    path = _stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(time.time()), encoding="utf-8")


def _import_user_id() -> Optional[int]:
    from app import db
    from app.models import User
    from app.models.rbac import RbacRole, RbacUserRole

    email = (_setting("NSD_REFRESH_USER_EMAIL") or "").strip().lower()
    if email:
        user = User.query.filter(db.func.lower(User.email) == email, User.active.is_(True)).first()
        if user:
            return user.id
    row = (
        db.session.query(RbacUserRole.user_id)
        .join(RbacRole, RbacRole.id == RbacUserRole.role_id)
        .join(User, User.id == RbacUserRole.user_id)
        .filter(RbacRole.code == "system_manager", User.active.is_(True))
        .order_by(RbacUserRole.user_id.asc())
        .first()
    )
    return int(row[0]) if row else None


def _tail(text: Optional[str], lines: int = 20) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def run_refresh() -> dict:
    """One refresh: the command, then the import. Returns what happened (also logged)."""
    log = current_app.logger
    from plugins.nsd_projects.importer import jobs

    if jobs.any_running():
        log.info("NSD refresh skipped: an NSD import is already running.")
        return {"state": "skipped", "reason": "import running"}
    if _ran_recently():
        log.info("NSD refresh skipped: it ran less than NSD_REFRESH_MIN_INTERVAL_MINUTES ago.")
        return {"state": "skipped", "reason": "ran recently"}
    workbook_path = _setting("NSD_REFRESH_WORKBOOK")
    if not workbook_path:
        log.warning("NSD refresh skipped: NSD_REFRESH_WORKBOOK is not set.")
        return {"state": "skipped", "reason": "no workbook"}
    _stamp()
    try:
        from plugins.nsd_projects.importer import restrictions

        restrictions.add_nsd_admins_to_team()
    except Exception:
        log.warning("NSD refresh: could not add NSD admins to the NSD Team", exc_info=True)

    command = (_setting("NSD_REFRESH_COMMAND") or "").strip()
    if command:
        timeout = _number("NSD_REFRESH_TIMEOUT_SECONDS", 1800)
        log.info("NSD refresh: running the refresh command.")
        try:
            result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            log.error("NSD refresh: the refresh command took longer than %.0f s; import skipped.", timeout)
            return {"state": "failed", "reason": "command timed out"}
        if result.returncode != 0:
            log.error("NSD refresh: the refresh command failed with code %s; import skipped.\n%s",
                      result.returncode, _tail(result.stderr or result.stdout))
            return {"state": "failed", "reason": f"command exit code {result.returncode}"}
        log.info("NSD refresh: refresh command finished.\n%s", _tail(result.stdout, 8))

    return _import(Path(workbook_path))


def _import(path: Path) -> dict:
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
    user_id = _import_user_id()
    if user_id is None:
        log.error("NSD refresh: no account to record the import under (set NSD_REFRESH_USER_EMAIL).")
        return {"state": "failed", "reason": "no import user"}

    log_id = uuid.uuid4().hex
    set_import_audit_details(log_id=log_id, import_kind=routes.IMPORT_KIND, filename=path.name, dry_run=False,
                             extra={"source": SOURCE_LABEL})
    try:
        book = workbook.parse(str(path))
        if book.errors:
            message = "; ".join(book.errors[:5])
            routes._safe_publish(log_id, path.name, success=False, summary=message, user_id=user_id,
                                 source=SOURCE_LABEL)
            log.error("NSD refresh: the workbook has errors; import skipped: %s", message)
            return {"state": "failed", "reason": message}
        overwrite = _flag("NSD_REFRESH_OVERWRITE_REPORTS")
        result = importer_apply.run(book, user_id, overwrite, progress=lambda *_: None, cancelled=lambda: False)
        summary = routes._nsd_summary(result, "done")
        routes._safe_publish(
            log_id, path.name,
            success=not result.get("failed"),
            summary=summary,
            stats=result.get("stats") or {},
            messages=result.get("messages") or [],
            failed=result.get("failed") or 0,
            user_id=user_id,
            source=SOURCE_LABEL,
        )
        log.info("NSD refresh: %s Change log: %s", summary, change_log_url_for(log_id))
        return {"state": "done", "summary": summary, "change_log_id": log_id}
    finally:
        db.session.remove()
