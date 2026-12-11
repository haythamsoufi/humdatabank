"""A matrix column that must add up to a fixed number (for example 100 for percentages).

A column opts in with ``"total_must_equal": 100`` in its matrix config entry. The rule only
applies once someone has entered a value in that column, so an untouched matrix stays valid
(use ``is_required`` on the matrix to demand data). The entry form shows the live total and
the server repeats the check on submit; both read the same config key.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# Decimal columns cannot always add up exactly (33.33 + 33.33 + 33.34), so allow rounding noise.
DEFAULT_TOLERANCE = 0.01


def column_total_target(column: Any) -> Optional[float]:
    """The number this column must add up to, or ``None`` when it has no such rule."""
    if not isinstance(column, dict):
        return None
    raw = column.get("total_must_equal")
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def column_total_violations(matrix_data: Any, matrix_config: Any) -> List[Dict[str, Any]]:
    """Columns whose entered values do not add up to their target.

    Each row of the result has ``column`` (the code), ``label``, ``total`` and ``target``.
    """
    from app.utils.api.api_serialization import (
        _is_matrix_metadata_key,
        _matrix_cell_value_to_number,
        _parse_matrix_cell_key,
        _resolve_matrix_cell,
    )

    if not isinstance(matrix_data, dict) or not isinstance(matrix_config, dict):
        return []
    targets = {}
    labels = {}
    for column in matrix_config.get("columns") or []:
        target = column_total_target(column)
        name = str(column.get("name") or "") if isinstance(column, dict) else ""
        if target is None or not name:
            continue
        targets[name] = target
        translations = column.get("name_translations")
        label = ""
        if isinstance(translations, dict):
            label = str(translations.get("en") or "").strip()
        labels[name] = label or str(column.get("label") or name)
    if not targets:
        return []

    totals = {name: 0.0 for name in targets}
    entered = {name: False for name in targets}
    for key, raw in matrix_data.items():
        if not isinstance(key, str) or key.startswith("_") or _is_matrix_metadata_key(key):
            continue
        _row, column = _parse_matrix_cell_key(key, matrix_config)
        if column not in targets:
            continue
        resolved = _resolve_matrix_cell(raw)
        if resolved is None or resolved == "":
            continue
        entered[column] = True
        totals[column] += _matrix_cell_value_to_number(raw)

    return [
        {"column": name, "label": labels[name], "total": totals[name], "target": targets[name]}
        for name in targets
        if entered[name] and abs(totals[name] - targets[name]) > DEFAULT_TOLERANCE
    ]


def format_number(value: float) -> str:
    """``100`` for whole numbers, up to two decimals otherwise."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def violation_message(violation: Dict[str, Any], matrix_label: str = "") -> str:
    prefix = f"{matrix_label}: " if matrix_label else ""
    return (
        f"{prefix}{violation['label']} must add up to {format_number(violation['target'])} "
        f"(currently {format_number(violation['total'])})."
    )
