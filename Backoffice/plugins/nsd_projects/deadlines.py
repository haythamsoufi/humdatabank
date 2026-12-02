"""Deadlines tracker of the NSD programme page (Admin → Assignments → NSD → Deadlines).

Lists the report deadlines of the programme's projects, like MOMO's "Deadlines Tracker": who to chase, which report,
when it is due, whether the report was started or handed in, and whether the chase email and the follow-up were sent.
The two "sent" marks are kept per report in the plugin's JSON document (``deadline_marks``).
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

MARK_KEY = "deadline_marks"
MARK_FIELDS = ("mail", "followup")
MAIL_LEAD_DAYS = 7      # the chase email is due this long before the deadline
FOLLOWUP_DAYS = 7       # the follow-up is due this long after the chase email


def _plugin_row(create: bool = False):
    from app import db
    from app.models.plugin_data import PluginData

    row = PluginData.query.filter_by(plugin_id="nsd_projects").first()
    if row is None and create:
        row = PluginData(plugin_id="nsd_projects", data={})
        db.session.add(row)
    return row


def load_marks() -> Dict[str, Dict[str, str]]:
    row = _plugin_row()
    marks = (row.data or {}).get(MARK_KEY) if row is not None else None
    return marks if isinstance(marks, dict) else {}


def set_mark(aes_id: int, field: str, value: Optional[str]) -> Dict[str, str]:
    """Set (an ISO date) or clear (None) one mark of a report; returns the marks of that report."""
    from sqlalchemy.orm.attributes import flag_modified

    from app import db

    if field not in MARK_FIELDS:
        raise ValueError("unknown mark")
    if value:
        dt.date.fromisoformat(value)  # raises ValueError for anything else
    row = _plugin_row(create=True)
    data = dict(row.data or {})
    marks = dict(data.get(MARK_KEY) or {})
    entry = dict(marks.get(str(aes_id)) or {})
    if value:
        entry[field] = value
    else:
        entry.pop(field, None)
    if entry:
        marks[str(aes_id)] = entry
    else:
        marks.pop(str(aes_id), None)
    data[MARK_KEY] = marks
    row.data = data
    flag_modified(row, "data")
    db.session.commit()
    return entry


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
    marks = load_marks()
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
