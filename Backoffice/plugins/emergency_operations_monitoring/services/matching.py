"""How well the indicators in DREF applications line up with the indicator bank.

A DREF application already names its indicators, so nothing is chosen here. Each title GO
published ends up in one of three states, which the plan stores on ``DrefIndicator``:

* ``matched``   the strict, in-sector match against an emergency bank indicator;
* ``adapted``   linked by the temporary GO-title adapter (``bank_adapted``);
* ``unmatched`` no bank indicator found (``unmatched``).

This module only reads. It reports on the current plan of each DREF.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from plugins.emergency_operations_monitoring.models import DrefGroup, DrefIndicator, DrefOperation, DrefPlan
from plugins.emergency_operations_monitoring.services.go_parse import is_dref_appeal
from plugins.emergency_operations_monitoring.services.plans import _SYNTHETIC_CODES

MATCHED = "matched"
ADAPTED = "adapted"
UNMATCHED = "unmatched"
STATES = (MATCHED, ADAPTED, UNMATCHED)

TOP_UNMATCHED = 15


def match_state(indicator: DrefIndicator) -> str:
    """The match state of one plan indicator."""
    if indicator.indicator_bank_id and indicator.bank_adapted and not indicator.unmatched:
        return ADAPTED
    if indicator.indicator_bank_id and not indicator.unmatched:
        return MATCHED
    return UNMATCHED


def dref_operations(operations) -> list[DrefOperation]:
    """DREF and Imminent DREF operations only. Emergency Appeals take the bank's indicators, so they are not matched."""
    return [operation for operation in operations if is_dref_appeal(operation.appeal_type or "")]


def _latest_plans(operation_ids: list[int]) -> dict[int, DrefPlan]:
    found: dict[int, DrefPlan] = {}
    if not operation_ids:
        return found
    rows = (
        DrefPlan.query.filter(DrefPlan.operation_id.in_(operation_ids))
        .order_by(DrefPlan.operation_id, DrefPlan.version.desc(), DrefPlan.id.desc())
        .all()
    )
    for plan in rows:
        found.setdefault(plan.operation_id, plan)
    return found


def _bank_index(ids: set[int]) -> dict[int, dict]:
    if not ids:
        return {}
    from app.models.indicator_bank import IndicatorBank

    return {
        row.id: {"name": row.name or "", "unit": row.unit or ""}
        for row in IndicatorBank.query.filter(IndicatorBank.id.in_(ids)).all()
    }


def indicator_rows(operations) -> tuple[list[dict], list[DrefOperation]]:
    """One row per indicator on the current plan of each DREF, and the DREFs that were read.

    The second value is every DREF given, so a DREF without a plan or without indicators still
    counts in the summary.
    """
    drefs = dref_operations(operations)
    by_id = {operation.id: operation for operation in drefs}
    plans = _latest_plans(list(by_id))
    plan_ids = [plan.id for plan in plans.values()]
    if not plan_ids:
        return [], drefs
    plan_operation = {plan.id: plan.operation_id for plan in plans.values()}
    groups = (
        DrefGroup.query.filter(DrefGroup.plan_id.in_(plan_ids))
        .order_by(DrefGroup.plan_id, DrefGroup.sort_order, DrefGroup.id)
        .all()
    )
    group_by_id = {group.id: group for group in groups}
    indicators = (
        DrefIndicator.query.filter(DrefIndicator.group_id.in_(list(group_by_id)))
        .order_by(DrefIndicator.group_id, DrefIndicator.id)
        .all()
        if group_by_id
        else []
    )
    bank = _bank_index({int(row.indicator_bank_id) for row in indicators if row.indicator_bank_id})
    plan_by_operation = {plan.operation_id: plan for plan in plans.values()}
    rows: list[dict] = []
    for indicator in indicators:
        if indicator.standard_code in _SYNTHETIC_CODES:
            continue
        group = group_by_id.get(indicator.group_id)
        if group is None:
            continue
        operation = by_id.get(plan_operation.get(group.plan_id))
        if operation is None:
            continue
        state = match_state(indicator)
        linked = bank.get(int(indicator.indicator_bank_id)) if indicator.indicator_bank_id else None
        rows.append(
            {
                "operation_id": operation.id,
                "appeal_code": operation.appeal_code,
                "country": operation.country_name,
                "plan_status": plan_by_operation[operation.id].status,
                "plan_version": plan_by_operation[operation.id].version,
                "sector": group.label,
                "sector_in_bank": not group.unmatched,
                "title": indicator.title,
                "state": state,
                "bank_id": indicator.indicator_bank_id,
                "bank_name": (linked or {}).get("name", ""),
                "unit": indicator.unit or (linked or {}).get("unit", ""),
                "target": indicator.target,
            }
        )
    return rows, drefs


def _rate(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def _tally(rows: list[dict]) -> dict:
    counts = Counter(row["state"] for row in rows)
    total = len(rows)
    return {
        "total": total,
        MATCHED: counts[MATCHED],
        ADAPTED: counts[ADAPTED],
        UNMATCHED: counts[UNMATCHED],
        "rate": _rate(counts[MATCHED] + counts[ADAPTED], total),
    }


def summarize(rows: list[dict], drefs: list[DrefOperation]) -> dict:
    """Totals, then the same tally by sector and by DREF, and the titles that miss most often."""
    overall = _tally(rows)
    by_sector: dict[str, list[dict]] = defaultdict(list)
    by_operation: dict[int, list[dict]] = defaultdict(list)
    missed: dict[str, dict] = {}
    for row in rows:
        by_sector[row["sector"]].append(row)
        by_operation[row["operation_id"]].append(row)
        if row["state"] == UNMATCHED:
            key = " ".join(str(row["title"] or "").lower().split())
            entry = missed.setdefault(key, {"title": row["title"], "count": 0, "operations": set()})
            entry["count"] += 1
            entry["operations"].add(row["operation_id"])
    sectors = [{"label": label, **_tally(items)} for label, items in by_sector.items()]
    sectors.sort(key=lambda item: (-item[UNMATCHED], item["label"]))
    operations = []
    for operation in drefs:
        items = by_operation.get(operation.id, [])
        operations.append(
            {
                "id": operation.id,
                "appeal_code": operation.appeal_code,
                "country": operation.country_name,
                **_tally(items),
            }
        )
    # Worst first: most misses, then the lowest rate. A DREF with no indicators goes last.
    operations.sort(key=lambda item: (item["total"] == 0, -item[UNMATCHED], item["rate"], item["appeal_code"]))
    top_missed = sorted(
        (
            {"title": entry["title"], "count": entry["count"], "operations": len(entry["operations"])}
            for entry in missed.values()
        ),
        key=lambda item: (-item["count"], -item["operations"], str(item["title"]).lower()),
    )[:TOP_UNMATCHED]
    return {
        "overall": overall,
        "dref_count": len(drefs),
        "with_indicators": sum(1 for item in operations if item["total"]),
        "without_indicators": sum(1 for item in operations if not item["total"]),
        "sectors": sectors,
        "operations": operations,
        "top_unmatched": top_missed,
    }


def filter_rows(rows: list[dict], state: str = "", q: str = "", sector: str = "") -> list[dict]:
    """Narrow the detailed list. An unknown state shows every row."""
    wanted = state if state in STATES else ""
    needle = " ".join((q or "").lower().split())
    kept = []
    for row in rows:
        if wanted and row["state"] != wanted:
            continue
        if sector and row["sector"] != sector:
            continue
        if needle:
            haystack = " ".join(
                str(row.get(key) or "") for key in ("appeal_code", "country", "sector", "title", "bank_name")
            ).lower()
            if needle not in haystack:
                continue
        kept.append(row)
    return kept


def export_workbook(rows: list[dict], labels: dict[str, str]) -> bytes:
    """The detailed list as a workbook. ``labels`` supplies the column heads and state names in the user's language."""
    from io import BytesIO

    import openpyxl

    from app.utils.files.export_safety import sanitize_workbook

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Indicator matching"
    sheet.append(
        [
            labels["appeal"],
            labels["country"],
            labels["sector"],
            labels["indicator"],
            labels["match"],
            labels["bank_indicator"],
            labels["unit"],
            labels["target"],
        ]
    )
    for row in rows:
        sheet.append(
            [
                row["appeal_code"],
                row["country"],
                row["sector"],
                row["title"],
                labels.get(row["state"], row["state"]),
                row["bank_name"],
                row["unit"],
                None if row["target"] is None else float(row["target"]),
            ]
        )
    sanitize_workbook(book)
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


__all__ = [
    "ADAPTED",
    "MATCHED",
    "STATES",
    "UNMATCHED",
    "dref_operations",
    "export_workbook",
    "filter_rows",
    "indicator_rows",
    "match_state",
    "summarize",
]
