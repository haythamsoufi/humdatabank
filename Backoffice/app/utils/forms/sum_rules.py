"""Cross-item sum rules: parts must add up to a total.

Stored on the target item as ``config.sum_rule``:

```
{"source_item_ids": [12, 13], "gate_item_id": 4}
```

Matrices add numeric cells and skip columns with ``include_in_row_total: false``.
The check runs on submit, send for review, and page submit. A draft save is not blocked.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

TOLERANCE = 0.02


def sum_rule_of(item: Any) -> Optional[dict]:
    config = getattr(item, "config", None)
    if not isinstance(config, dict):
        return None
    rule = config.get("sum_rule")
    if not isinstance(rule, dict):
        return None
    sources = rule.get("source_item_ids") or []
    if not sources:
        return None
    return rule


def remap_sum_rule_config(config: Any, item_id_map: dict) -> Any:
    """``config`` with its sum-rule item ids pointed at cloned items."""
    if not isinstance(config, dict) or not isinstance(config.get("sum_rule"), dict):
        return config

    def mapped(raw):
        try:
            return item_id_map.get(int(raw), int(raw))
        except (TypeError, ValueError):
            return raw

    rule = dict(config["sum_rule"])
    rule["source_item_ids"] = [mapped(raw) for raw in rule.get("source_item_ids") or []]
    if rule.get("gate_item_id") not in (None, ""):
        rule["gate_item_id"] = mapped(rule["gate_item_id"])
    return {**config, "sum_rule": rule}


def _numeric(value: Any) -> Optional[float]:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _skip_columns(matrix_config: Any) -> set:
    skipped = set()
    if not isinstance(matrix_config, dict):
        return skipped
    for column in matrix_config.get("columns") or []:
        if not isinstance(column, dict):
            continue
        if column.get("include_in_row_total") is False:
            name = str(column.get("name") or "")
            if name:
                skipped.add(name)
    return skipped


def matrix_numeric_total(matrix_data: Any, matrix_config: Any = None) -> float:
    """Sum numeric matrix cells, skipping columns excluded from the row total."""
    from app.utils.api.api_serialization import (
        _is_matrix_metadata_key,
        _matrix_cell_value_to_number,
        _parse_matrix_cell_key,
        _resolve_matrix_cell,
    )

    if not isinstance(matrix_data, dict):
        number = _numeric(matrix_data)
        return number or 0.0
    skipped = _skip_columns(matrix_config)
    total = 0.0
    for key, raw in matrix_data.items():
        if not isinstance(key, str) or key.startswith("_") or _is_matrix_metadata_key(key):
            continue
        _row, column = _parse_matrix_cell_key(key, matrix_config if isinstance(matrix_config, dict) else {})
        if column and column in skipped:
            continue
        resolved = _resolve_matrix_cell(raw)
        if resolved is None or resolved == "":
            continue
        total += _matrix_cell_value_to_number(raw)
    return total


def item_numeric_total(item: Any, value: Any, disagg_data: Any = None) -> float:
    item_type = str(getattr(item, "item_type", "") or "").lower()
    config = getattr(item, "config", None) if isinstance(getattr(item, "config", None), dict) else {}
    if item_type == "matrix":
        payload = disagg_data if isinstance(disagg_data, dict) else value
        return matrix_numeric_total(payload, (config or {}).get("matrix_config"))
    if isinstance(disagg_data, dict) and "values" in disagg_data:
        total = 0.0
        for raw in (disagg_data.get("values") or {}).values():
            number = _numeric(raw)
            if number is not None:
                total += number
        return total
    number = _numeric(value)
    return number or 0.0


def _gate_is_yes(gate_item_id: Optional[int], values_by_item: Dict[int, Any]) -> bool:
    if not gate_item_id:
        return True
    raw = values_by_item.get(int(gate_item_id))
    if isinstance(raw, dict):
        raw = raw.get("value")
    text = str(raw or "").strip().lower()
    return text in {"yes", "true", "1", "y"}


def evaluate_sum_rule(
    target_item: Any,
    rule: dict,
    *,
    target_total: float,
    source_totals: Iterable[float],
    gate_yes: bool = True,
) -> Optional[str]:
    if not gate_yes:
        return None
    parts = sum(source_totals)
    if abs(parts - target_total) <= TOLERANCE:
        return None
    label = getattr(target_item, "label", None) or "This field"
    return (
        f"{label}: the parts must add up to the total "
        f"(parts {parts:g}, total {target_total:g})."
    )


def collect_saved_sum_rule_errors(assignment_entity_status, sections: Iterable[Any]) -> List[str]:
    """Check saved answers after a submit-style save."""
    from app.models import FormData, FormItem, RepeatGroupData, RepeatGroupInstance

    errors: List[str] = []
    items = []
    for section in sections or []:
        items.extend(
            FormItem.query.filter_by(section_id=section.id, archived=False).all()
        )
    by_id = {item.id: item for item in items}
    aes_id = assignment_entity_status.id

    form_rows = {
        row.form_item_id: row
        for row in FormData.query.filter_by(assignment_entity_status_id=aes_id).all()
    }
    values_by_item = {
        item_id: (row.value if row.disagg_data is None else row.disagg_data)
        for item_id, row in form_rows.items()
    }

    instances = RepeatGroupInstance.query.filter_by(
        assignment_entity_status_id=aes_id, is_hidden=False
    ).all()
    instance_ids = [inst.id for inst in instances]
    repeat_rows = []
    if instance_ids:
        repeat_rows = RepeatGroupData.query.filter(
            RepeatGroupData.repeat_instance_id.in_(instance_ids)
        ).all()
    repeat_by_item: Dict[int, List[Any]] = {}
    for row in repeat_rows:
        repeat_by_item.setdefault(row.form_item_id, []).append(row)

    def totals_for(item_id: int) -> List[float]:
        item = by_id.get(item_id) or FormItem.query.get(item_id)
        if item is None:
            return [0.0]
        # Items that live on a repeat section are also stored per instance.
        section = getattr(item, "form_section", None)
        if section is not None and getattr(section, "section_type", None) == "repeat":
            rows = repeat_by_item.get(item_id) or []
            return [item_numeric_total(item, row.value, row.disagg_data) for row in rows] or [0.0]
        row = form_rows.get(item_id)
        if row is None:
            return [0.0]
        return [item_numeric_total(item, row.value, row.disagg_data)]

    for item in items:
        rule = sum_rule_of(item)
        if not rule:
            continue
        gate_id = rule.get("gate_item_id")
        try:
            gate_id = int(gate_id) if gate_id not in (None, "") else None
        except (TypeError, ValueError):
            gate_id = None
        gate_yes = _gate_is_yes(gate_id, values_by_item)
        target_total = sum(totals_for(item.id))
        source_totals = []
        for raw in rule.get("source_item_ids") or []:
            try:
                source_id = int(raw)
            except (TypeError, ValueError):
                continue
            source_totals.append(sum(totals_for(source_id)))
        message = evaluate_sum_rule(
            item,
            rule,
            target_total=target_total,
            source_totals=source_totals,
            gate_yes=gate_yes,
        )
        if message:
            errors.append(message)
    return errors
