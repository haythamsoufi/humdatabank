"""What a project card on the dashboard shows beyond the current round: how many reports are handed in, the next
report to hand in, and a short facts line (period, plus what plugins add, such as the amount granted).

The card itself is ``core/dashboard/_project_group_card.html``; the rounds come from
``group_dashboard_project_assignments``.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List, Optional

from app import db
from app.models.assignments import AssignedForm, AssignmentEntityStatus
from app.models.enums import AssignmentScope, EntityType
from app.models.projects import Project

# A report counts as handed in once it left the reporter: submitted, approved, or waiting for a reviewer.
HANDED_IN = ("submitted", "approved", "sent_for_review")


def _status(value) -> str:
    return str(getattr(value, "value", value) or "")


def _date(value) -> Optional[dt.date]:
    if value is None:
        return None
    return value.date() if isinstance(value, dt.datetime) else value


def my_project_ids(user) -> List[int]:
    """Projects that name the user (by email) as project manager or focal person."""
    email = (getattr(user, "email", "") or "").strip().casefold()
    if not email:
        return []
    rows = (
        db.session.query(Project.id)
        .filter(db.or_(
            db.func.lower(db.func.trim(Project.manager_email)) == email,
            db.func.lower(db.func.trim(Project.focal_email)) == email,
        ))
        .all()
    )
    return [pid for (pid,) in rows]


def project_report_progress(
    project_ids: Iterable[int], current_date: dt.date, visible_aes_ids: Optional[Iterable[int]] = None
) -> Dict[int, Dict[str, Any]]:
    """Per project: reports handed in out of all reports, the next report to hand in, and how many are overdue.

    ``visible_aes_ids`` limits this to the reports the viewer may open (a focal point may see only the final
    report); None counts every report.

    The next report is the first one not handed in after the latest one handed in, so an old gap does not hide the
    report that is due now; older gaps still count as overdue. Closed reports and cancelled ones are left out.
    """
    from app.services.projects.service import parse_cycle_slot

    ids = sorted({int(i) for i in project_ids if i})
    if not ids:
        return {}
    rows = (
        db.session.query(
            AssignedForm.project_id, AssignmentEntityStatus.id, AssignmentEntityStatus.status,
            AssignmentEntityStatus.due_date, AssignedForm.period_name, AssignedForm.is_closed,
            AssignmentEntityStatus.reopened_after_close,
        )
        .join(AssignedForm, AssignedForm.id == AssignmentEntityStatus.assigned_form_id)
        .filter(
            AssignedForm.scope == AssignmentScope.project_cycle.value,
            AssignedForm.project_id.in_(ids),
            AssignedForm.is_active.is_(True),
            AssignmentEntityStatus.entity_type == EntityType.project.value,
        )
        .all()
    )
    visible = None if visible_aes_ids is None else {int(i) for i in visible_aes_ids}
    by_project: Dict[int, List[dict]] = {}
    for pid, aes_id, status, due, period, closed, reopened in rows:
        status = _status(status)
        if status == "cancelled" or (visible is not None and aes_id not in visible):
            continue
        by_project.setdefault(int(pid), []).append({
            "aes_id": aes_id,
            "status": status,
            "due": _date(due),
            "label": parse_cycle_slot(period) or (period or ""),
            "open": not closed or bool(reopened),
        })

    return {pid: summarize_cycles(cycles, current_date) for pid, cycles in by_project.items()}


def summarize_cycles(cycles: List[dict], current_date: dt.date) -> Dict[str, Any]:
    """Progress of one project from its reports (dicts with aes_id, status, due, label, open)."""
    cycles = sorted(cycles, key=lambda c: (c["due"] is None, c["due"] or dt.date.max, c["label"]))
    handed = [i for i, c in enumerate(cycles) if c["status"] in HANDED_IN]
    start = handed[-1] + 1 if handed else 0

    def to_do(c):
        return c["open"] and c["status"] not in HANDED_IN

    nxt = next((c for c in cycles[start:] if to_do(c)), None) or next((c for c in cycles if to_do(c)), None)
    overdue = [c for c in cycles if to_do(c) and c["due"] and c["due"] < current_date]
    done = len(handed)
    return {
        "done": done,
        "total": len(cycles),
        "pct": round(100 * done / len(cycles)) if cycles else 0,
        "overdue_count": len(overdue),
        "next": dict(nxt, overdue=bool(nxt["due"] and nxt["due"] < current_date)) if nxt else None,
    }


def enrich_project_groups(
    items: List[dict], current_date: dt.date, visible_aes_ids: Optional[Iterable[int]] = None
) -> None:
    """Add report progress, the next report and the facts line to the project cards in ``items`` (in place).

    ``visible_aes_ids``: the reports the viewer may open; progress and the next report count only those.
    """
    groups = [i for i in items or [] if i.get("type") == "project_group"]
    if not groups:
        return
    ids = [g["project_id"] for g in groups]
    progress = project_report_progress(ids, current_date, visible_aes_ids)
    projects = {p.id: p for p in Project.query.filter(Project.id.in_(ids)).all()}
    facts: Dict[int, List[str]] = {}
    try:
        from flask import current_app

        manager = getattr(current_app, "plugin_manager", None)
        if manager is not None:
            facts = manager.get_project_card_facts(list(projects.values()))
    except Exception:  # plugin facts are extras; the card works without them
        facts = {}
    for group in groups:
        pid = group["project_id"]
        project = projects.get(pid)
        group["report_progress"] = progress.get(pid)
        group["card_facts"] = facts.get(pid, [])
        group["period_start"] = project.start_date if project else None
        group["period_end"] = project.end_date if project else None


def card_sort_key(group: dict):
    """Overdue projects first, then by the due date of the next report, then by reference."""
    progress = group.get("report_progress") or {}
    nxt = progress.get("next") or {}
    return (
        not progress.get("overdue_count"),
        nxt.get("due") is None,
        nxt.get("due") or dt.date.max,
        group.get("project_reference") or "",
    )
