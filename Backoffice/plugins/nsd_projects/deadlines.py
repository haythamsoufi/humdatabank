"""Deadlines tracker of the NSD programme page (Admin → Assignments → NSD → Deadlines).

Lists the report deadlines of the programme's projects, like MOMO's "Deadlines Tracker": who to chase, which report,
when it is due, whether the report was started or handed in, and whether the chase email and the follow-up were sent.
The two "sent" marks are kept per report in ``nsd_deadline_mark`` (who marked it and when included).
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

MARK_FIELDS = ("mail", "followup")
MAIL_LEAD_DAYS = 7      # the chase email is due this long before the deadline
FOLLOWUP_DAYS = 7       # the follow-up is due this long after the chase email


def load_marks(aes_ids: Optional[List[int]] = None) -> Dict[str, Dict[str, str]]:
    """``{"<aes_id>": {"mail": "2026-11-02", "followup": ...}}`` for the given reports (all when None)."""
    from plugins.nsd_projects.models import NsdDeadlineMark

    query = NsdDeadlineMark.query
    if aes_ids is not None:
        ids = [int(i) for i in aes_ids if i is not None]
        if not ids:
            return {}
        query = query.filter(NsdDeadlineMark.assignment_entity_status_id.in_(ids))
    marks: Dict[str, Dict[str, str]] = {}
    for mark in query.all():
        marks.setdefault(str(mark.assignment_entity_status_id), {})[mark.kind] = mark.sent_on.isoformat()
    return marks


def set_mark(aes_id: int, field: str, value: Optional[str], user_id: Optional[int] = None) -> Dict[str, str]:
    """Set (an ISO date) or clear (None) one mark of an NSD report; returns the marks of that report.

    Raises ValueError for an unknown field, a bad date, or a report that is not an NSD project report.
    One row per report and kind (unique), locked while it changes, so two admins clicking at once do not
    overwrite each other's other marks.
    """
    from sqlalchemy.exc import IntegrityError

    from app import db
    from app.models import AssignedForm, AssignmentEntityStatus
    from app.models.projects import Project
    from app.utils.common.datetime_helpers import utcnow
    from plugins.nsd_projects.models import NsdDeadlineMark

    if field not in MARK_FIELDS:
        raise ValueError("unknown mark")
    sent_on = dt.date.fromisoformat(value) if value else None  # raises ValueError for anything else
    is_nsd_report = (
        db.session.query(AssignmentEntityStatus.id)
        .join(AssignedForm, AssignedForm.id == AssignmentEntityStatus.assigned_form_id)
        .join(Project, Project.id == AssignedForm.project_id)
        .filter(AssignmentEntityStatus.id == int(aes_id), Project.portfolio == "NSD")
        .first()
    )
    if not is_nsd_report:
        raise ValueError("not an NSD report")

    def apply():
        row = (
            NsdDeadlineMark.query.filter_by(assignment_entity_status_id=int(aes_id), kind=field)
            .with_for_update()
            .first()
        )
        if sent_on is None:
            if row is not None:
                db.session.delete(row)
            return
        if row is None:
            row = NsdDeadlineMark(assignment_entity_status_id=int(aes_id), kind=field)
            db.session.add(row)
        row.sent_on = sent_on
        row.marked_by_user_id = user_id
        row.marked_at = utcnow()

    try:
        apply()
        db.session.commit()
    except IntegrityError:
        # someone created the same mark a moment ago: update theirs instead
        db.session.rollback()
        apply()
        db.session.commit()
    return load_marks([int(aes_id)]).get(str(int(aes_id)), {})


def _date(iso: Optional[str]) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(iso) if iso else None
    except ValueError:
        return None


def label(iso: Optional[str]) -> str:
    d = _date(iso)
    return d.strftime("%d/%m/%Y") if d else ""


def _progress(row: Dict[str, Any]) -> str:
    """not_started / saved / submitted, from the report's bucket and status."""
    if row.get("bucket") == "done":
        return "submitted"
    if row.get("status") in ("in_progress", "requires_revision") or row.get("bucket") == "in_progress":
        return "saved"
    return "not_started"


def build_rows(monitoring: Dict[str, Any], today: Optional[dt.date] = None) -> List[Dict[str, Any]]:
    """One row per report with a deadline, newest deadline last; see the keys below."""
    today = today or dt.date.today()
    marks = load_marks([r.get("aes_id") for r in monitoring.get("report_rows", []) if r.get("aes_id")])
    rows: List[Dict[str, Any]] = []
    for r in monitoring.get("report_rows", []):
        due = _date(r.get("due"))
        if due is None or r.get("aes_id") is None:
            continue
        mark = marks.get(str(r["aes_id"]), {})
        mail, followup = mark.get("mail") or "", mark.get("followup") or ""
        mail_due = due - dt.timedelta(days=MAIL_LEAD_DAYS)
        mail_date = _date(mail)
        followup_due = (mail_date + dt.timedelta(days=FOLLOWUP_DAYS)) if mail_date else None
        progress = _progress(r)
        open_report = progress != "submitted"
        is_open_project = str(r.get("project_status") or "").casefold() in ("open", "active")
        fund = r.get("fund") or ""
        kind = "final" if r.get("type") == "final" else "quarter"
        rows.append({
            "aes_id": r["aes_id"],
            "project_id": r["project_id"],
            "reference": r.get("reference") or "",
            "title": r.get("title") or "",
            "country": r.get("country") or "",
            "fund": fund,
            "project_open": is_open_project,
            "pm": r.get("pm") or "",
            "pm_email": r.get("pm_email") or "",
            "period": r.get("period") or "",
            "kind": kind,
            "kind_label": f"{fund} {kind}".strip(),
            "due": due.isoformat(),
            "due_label": due.strftime("%d/%m/%Y"),
            "progress": progress,
            "report_overdue": open_report and due < today,
            "mail": mail,
            "mail_label": label(mail),
            "mail_due": mail_due.isoformat(),
            "mail_overdue": open_report and not mail and mail_due < today,
            "followup": followup,
            "followup_label": label(followup),
            "followup_due": followup_due.isoformat() if followup_due else "",
            "followup_due_label": followup_due.strftime("%d/%m/%Y") if followup_due else "",
            "followup_overdue": bool(open_report and mail and not followup and followup_due and followup_due < today),
        })
    rows.sort(key=lambda row: (row["due"], row["reference"], row["period"]))
    return rows
