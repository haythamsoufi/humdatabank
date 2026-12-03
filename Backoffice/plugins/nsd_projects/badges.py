"""KPI badges for the NSD report cards on the dashboard (core hook ``get_assignment_badges``).

A quarterly report (and NSIA's half-year and annual reports) shows Overall, Activities and Spending (actual to date divided by expected spending, both read from
the report's own Spending table); a final report shows Overall and Activities. Reports without an overall assessment
yet show nothing. One batch of queries serves all cards of a page.
"""
from typing import Any, Dict, List

from app import db
from app.models import FormData

from plugins.nsd_projects.overview import data

TONE = {"green": "success", "amber": "warning", "red": "danger", "grey": "neutral"}


def project_report_answers(reports: List[Any]) -> Dict[int, dict]:
    """Core hook ``get_project_report_answers``: overall/activities assessment and spending to date per report.

    ``reports`` are dicts with ``aes_id`` and ``template_id``; only reports of the NSD quarterly and final templates
    are answered. Used by Admin → Projects → Monitoring.
    """
    ctx = data.Ctx()
    by_template = {ctx.tpl[k]: k for k in data.REPORT_KINDS if ctx.tpl[k] is not None}
    if not by_template:
        return {}
    wanted = {}
    for r in reports:
        kind = by_template.get(r.get("template_id"))
        if kind:
            wanted[r["aes_id"]] = {"kind": kind, "overall": None, "activities": None, "actual": None,
                                   "author": None, "frame": None}
    if not wanted:
        return {}
    data._attach_answers(ctx, wanted)
    return {aes_id: {"overall": a["overall"], "activities": a["activities"], "actual": a["actual"]}
            for aes_id, a in wanted.items()}


def assignment_badges(assignment_entity_statuses: List[Any]):
    from app.plugins.base import AssignmentBadge

    by_template: Dict[int, str] = {}
    ctx = None
    relevant = []
    for aes in assignment_entity_statuses:
        form = getattr(aes, "assigned_form", None)
        if form is None:
            continue
        if ctx is None:
            ctx = data.Ctx()
            by_template = {ctx.tpl[k]: k for k in data.REPORT_KINDS if ctx.tpl[k] is not None}
            if not by_template:
                return {}
        kind = by_template.get(form.template_id)
        if kind:
            relevant.append((aes, kind))
    if not relevant:
        return {}

    item_ids: Dict[int, tuple] = {}
    for kind, labels in data.KIND_LABELS.items():
        for item_id, short in ctx.ids(kind, labels).items():
            item_ids[item_id] = (kind, short)
    rows = (db.session.query(FormData.assignment_entity_status_id, FormData.form_item_id, FormData.value, FormData.disagg_data)
            .filter(FormData.assignment_entity_status_id.in_([a.id for a, _ in relevant]),
                    FormData.form_item_id.in_(list(item_ids))).all())
    answers: Dict[int, dict] = {}
    for aes_id, item_id, value, disagg in rows:
        _, short = item_ids[item_id]
        a = answers.setdefault(aes_id, {})
        if short == "spending":
            expected_cell, actual_cell = data.spending_cells(item_ids[item_id][0])
            a["actual"] = data.parse_amount((disagg or {}).get(actual_cell))
            a["expected"] = data.parse_amount((disagg or {}).get(expected_cell))
        elif value:
            a[short] = str(value)

    out: Dict[int, list] = {}
    for aes, kind in relevant:
        a = answers.get(aes.id, {})
        if not a.get("overall"):
            continue
        # on a project card: Overall (dot), spending rate (value), Activities (dot)
        badges = [AssignmentBadge("Overall", a["overall"], TONE[data.assessment_light(a["overall"])], display="dot", order=1)]
        if a.get("activities"):
            badges.append(AssignmentBadge("Activities", a["activities"], TONE[data.assessment_light(a["activities"])],
                                          display="dot", order=3))
        if kind in data.SPENDING_KINDS and a.get("actual") is not None and a.get("expected"):
            rate = round(100.0 * a["actual"] / a["expected"], 1)
            badges.append(AssignmentBadge("Spending", f"{rate:g}%", TONE[data.spend_light(rate)], display="value", order=2))
        out[aes.id] = badges
    return out
