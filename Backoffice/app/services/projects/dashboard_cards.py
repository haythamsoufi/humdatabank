"""What a project card on the dashboard shows beyond the current round: how many reports are handed in, the next
report to hand in, and a short facts line (country and period, plus what plugins add, such as the amount granted).

The card itself is ``core/dashboard/_project_group_card.html``; the rounds come from
``group_dashboard_project_assignments``.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, Iterable, List, Optional

from app import db
from app.models.assignments import AssignedForm, AssignmentEntityStatus
from app.models.enums import AssignmentScope, EntityType
from app.models.projects import Project
from app.services.projects.monitoring import DONE_STATUSES

# Handed in means the same as "done" on the programme's monitoring page: submitted or approved.
HANDED_IN = DONE_STATUSES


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

    The next report is the earliest one still to hand in, as on the programme's monitoring page. For funded
    projects (those with a fund, i.e. NSD) it is the one with the next deadline from today instead; overdue
    reports are counted and marked, not "next". Closed reports and cancelled ones are left out.
    """
    from app.services.projects.service import cycle_phase, parse_cycle_slot

    ids = sorted({int(i) for i in project_ids if i})
    if not ids:
        return {}
    rows = (
        db.session.query(
            AssignedForm.project_id, AssignmentEntityStatus.id, AssignmentEntityStatus.status,
            AssignmentEntityStatus.due_date, AssignedForm.period_name, AssignedForm.is_closed,
            AssignmentEntityStatus.reopened_after_close, AssignedForm.period_start, AssignedForm.period_end,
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
    funded = {int(pid) for (pid,) in db.session.query(Project.id).filter(Project.id.in_(ids), Project.fund.isnot(None), Project.fund != "").all()}
    visible = None if visible_aes_ids is None else {int(i) for i in visible_aes_ids}
    by_project: Dict[int, List[dict]] = {}
    for pid, aes_id, status, due, period, closed, reopened, start, end in rows:
        status = _status(status)
        if status == "cancelled" or (visible is not None and aes_id not in visible):
            continue
        # same rule as the entry form: a pending report whose window has not started opens read-only ("Upcoming")
        upcoming = status == "pending" and cycle_phase(start, end, current_date) == "upcoming"
        by_project.setdefault(int(pid), []).append({
            "aes_id": aes_id,
            "status": status,
            "due": _date(due),
            "label": parse_cycle_slot(period) or (period or ""),
            "open": not closed or bool(reopened),
            "upcoming": upcoming,
            "opens_on": _date(start) if upcoming else None,
        })

    return {pid: summarize_cycles(cycles, current_date, next_deadline_only=pid in funded) for pid, cycles in by_project.items()}


def summarize_cycles(cycles: List[dict], current_date: dt.date, next_deadline_only: bool = False) -> Dict[str, Any]:
    """Progress of one project from its reports (dicts with aes_id, status, due, label, open, and optionally
    upcoming and opens_on)."""
    cycles = sorted(cycles, key=lambda c: (c["due"] is None, c["due"] or dt.date.max, c["label"]))

    def to_do(c):
        return c["open"] and c["status"] not in HANDED_IN

    if next_deadline_only:
        # funded (NSD) projects: the next deadline from today. Once every deadline has passed, the last report
        # (the final one) is the one to hand in next; earlier overdue ones are only marked overdue.
        remaining = [c for c in cycles if to_do(c)]
        nxt = next((c for c in remaining if c["due"] and c["due"] >= current_date), None) or (remaining[-1] if remaining else None)
    else:
        nxt = next((c for c in cycles if to_do(c)), None)
    overdue = [c for c in cycles if to_do(c) and c["due"] and c["due"] < current_date]
    done = sum(1 for c in cycles if c["status"] in HANDED_IN)
    reports = [
        {
            "aes_id": c["aes_id"], "label": c["label"], "status": c["status"], "due": c["due"],
            "done": c["status"] in HANDED_IN,
            "overdue": bool(to_do(c) and c["due"] and c["due"] < current_date),
            "is_next": bool(nxt and c["aes_id"] == nxt["aes_id"]),
            # what the row's button does: fill in the report, or only look at it
            "editable": bool(c["open"] and not c.get("upcoming") and c["status"] not in HANDED_IN),
            "upcoming": bool(c.get("upcoming")),
            "opens_on": c.get("opens_on"),
        }
        for c in cycles
    ]
    return {
        "done": done,
        "total": len(cycles),
        "pct": round(100 * done / len(cycles)) if cycles else 0,
        "overdue_count": len(overdue),
        "next": dict(nxt, overdue=bool(nxt["due"] and nxt["due"] < current_date)) if nxt else None,
        "reports": reports,
        "report_groups": group_reports(reports),
    }


SHORT_LIST = 4


def group_reports(reports: List[dict]) -> List[Dict[str, Any]]:
    """Split a long list of reports into "Year 1", "Year 2" ... blocks; only the block with the next report starts open.

    Labels like ``Y2Q3`` belong to year 2. A report without a year (``Final``) joins the year before it. Up to four
    reports stay one block without a title.
    """
    if len(reports) <= SHORT_LIST:
        return [{"title": None, "reports": reports, "open": True}]
    blocks: List[Dict[str, Any]] = []
    by_year: Dict[int, Dict[str, Any]] = {}
    for r in reports:
        match = re.match(r"^Y(\d+)", r["label"] or "", re.IGNORECASE)
        year = int(match.group(1)) if match else None
        if year is None:
            if blocks:
                blocks[-1]["reports"].append(r)
                continue
            year = 0
        if year not in by_year:
            # the template says "Year n" in the viewer's language; ``title`` is the plain fallback
            by_year[year] = {"year": year or None, "title": f"Year {year}" if year else (r["label"] or ""),
                             "reports": [], "open": False}
            blocks.append(by_year[year])
        by_year[year]["reports"].append(r)
    for block in blocks:
        block["open"] = any(r["is_next"] for r in block["reports"])
    if not any(b["open"] for b in blocks):
        blocks[0]["open"] = True
    return blocks


def enrich_project_groups(
    items: List[dict], current_date: dt.date, visible_aes_ids: Optional[Iterable[int]] = None, user=None
) -> None:
    """Add report progress, the next report and the facts line to the project cards in ``items`` (in place).

    ``visible_aes_ids``: the reports the viewer may open; progress and the next report count only those.
    ``user``: the viewer, for the plugins' project page links (default: the signed-in user). Cards already
    enriched are skipped, so calling this twice on the same items costs nothing.
    """
    groups = [i for i in items or [] if i.get("type") == "project_group" and "report_progress" not in i]
    if not groups:
        return
    if user is None:
        from flask_login import current_user as user
    ids = [g["project_id"] for g in groups]
    progress = project_report_progress(ids, current_date, visible_aes_ids)
    projects = {p.id: p for p in Project.query.filter(Project.id.in_(ids)).all()}
    facts: Dict[int, List[str]] = {}
    overview_urls: Dict[int, str] = {}
    plain: Dict[int, bool] = {}
    kpi_slots: Dict[int, list] = {}
    try:
        from flask import current_app

        manager = getattr(current_app, "plugin_manager", None)
        if manager is not None:
            facts = manager.get_project_card_facts(list(projects.values()))
            overview_urls = manager.get_project_overview_urls(list(projects.values()), user)
            for group in groups:
                project = projects.get(group["project_id"])
                if project:
                    kpi_slots[project.id] = manager.get_project_report_kpi_slots(project)
                for r in (progress.get(group["project_id"]) or {}).get("reports", []):
                    r["display"] = (manager.get_project_report_label(project, r["label"]) if project else None) or r["label"]
            for group in groups:
                form = _first_assigned_form(group)
                plain[group["project_id"]] = bool(form is not None and manager.get_project_report_layout(form) == "plain")
    except Exception:  # plugin facts are extras; the card works without them
        facts, overview_urls, plain = {}, {}, {}
    for group in groups:
        pid = group["project_id"]
        project = projects.get(pid)
        # Programmes whose reports use the plain layout show every report on the card (report list);
        # the others keep core's card with the current round and its inline actions.
        group["report_list"] = plain.get(pid, False)
        group["report_kpi_slots"] = kpi_slots.get(pid, [])
        group["report_progress"] = progress.get(pid)
        group["card_facts"] = facts.get(pid, [])
        group["project_fund"] = project.fund if project else None
        group["project_country_name"] = _country_name(project.country) if project else None
        group["overview_url"] = overview_urls.get(pid)
        group["period_start"] = project.start_date if project else None
        group["period_end"] = project.end_date if project else None


def _country_name(country) -> Optional[str]:
    """The country's name in the viewer's language (plain name outside a request)."""
    if country is None:
        return None
    try:
        from app.utils.forms.form_localization import get_localized_country_name

        return get_localized_country_name(country) or country.name
    except Exception:
        return getattr(country, "name", None)


def _first_assigned_form(group: dict):
    for cycle in group.get("cycles") or []:
        aes = cycle.get("item_object") if isinstance(cycle, dict) else None
        form = getattr(aes, "assigned_form", None)
        if form is not None:
            return form
    return None


def project_overview_url(assigned_form) -> Optional[str]:
    """The page a project report links back to: the plugin's project overview, else the dashboard. None if not a project report."""
    from flask import current_app, url_for
    from flask_login import current_user

    if assigned_form is None or getattr(assigned_form, "project_id", None) is None:
        return None
    scope = getattr(assigned_form, "scope", None)
    if getattr(scope, "value", scope) != AssignmentScope.project_cycle.value:
        return None
    project = Project.query.get(assigned_form.project_id)
    manager = getattr(current_app, "plugin_manager", None)
    if project is not None and manager is not None:
        try:
            url = manager.get_project_overview_urls([project], current_user).get(project.id)
        except Exception:
            url = None
        if url:
            return url
    return url_for("main.dashboard")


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
