"""Outcomes with nothing in them.

A project without a planned logframe can still arrive from the master workbook as one blank outcome (no text, no
budget, no indicators, no outputs). It would show as an empty "Outcome 1" card on the project page and in the final
report, so such outcomes are dropped when they are built, when they are shown, and once by ``flask
nsd-clean-empty-outcomes`` for data imported before.
"""
from typing import Any, Dict, List


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def is_empty_outcome(outcome: Any) -> bool:
    if not isinstance(outcome, dict):
        return True
    return not (
        str(outcome.get("category") or "").strip()
        or str(outcome.get("definition") or "").strip()
        or _number(outcome.get("planned_budget")) > 0
        or _number(outcome.get("actual_budget")) > 0  # a report's amount spent is an answer, even on a bare outcome
        or outcome.get("indicators")
        or outcome.get("outputs")
    )


def drop_empty_outcomes(outcomes: Any) -> List[dict]:
    return [o for o in (outcomes if isinstance(outcomes, list) else []) if not is_empty_outcome(o)]


def clean(dry_run: bool = False) -> Dict[str, int]:
    """Remove blank outcomes from the plans of NSD projects and from the saved outcomes tables of reports."""
    from app import db
    from app.models import FormData, FormItem
    from app.models.projects import Project

    stats = {"plans": 0, "reports": 0}
    for project in Project.query.filter_by(portfolio="NSD").all():
        plan = project.plan_data
        if isinstance(plan, list) and plan and len(drop_empty_outcomes(plan)) != len(plan):
            project.plan_data = drop_empty_outcomes(plan)
            stats["plans"] += 1
    item_ids = [i for (i,) in db.session.query(FormItem.id).filter(FormItem.item_type == "plugin_nsd_logframe").all()]
    if item_ids:
        for answer in FormData.query.filter(FormData.form_item_id.in_(item_ids)).all():
            frame = answer.disagg_data
            if isinstance(frame, list) and frame and len(drop_empty_outcomes(frame)) != len(frame):
                answer.disagg_data = drop_empty_outcomes(frame)
                stats["reports"] += 1
    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()
    return stats
