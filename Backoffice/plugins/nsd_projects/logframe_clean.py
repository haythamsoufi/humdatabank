"""Drop outcomes that contain nothing.

A project without a planned logframe can still arrive from the master workbook as one blank outcome. It would show
as an empty "Outcome 1" card, so such outcomes are dropped when the logframe is built and when it is shown.
"""
from typing import Any, List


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
        or _number(outcome.get("actual_budget")) > 0
        or outcome.get("indicators")
        or outcome.get("outputs")
    )


def drop_empty_outcomes(outcomes: Any) -> List[dict]:
    return [o for o in (outcomes if isinstance(outcomes, list) else []) if not is_empty_outcome(o)]
