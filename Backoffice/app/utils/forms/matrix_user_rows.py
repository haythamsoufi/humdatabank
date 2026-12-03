"""Server-side rules for matrix rows added in the entry form, text/dropdown cells and
columns marked ``required``.

The browser applies the same rules (``static/js/forms/modules/matrix/user-rows.js``,
``text-cells.js`` and ``validation.js``); the server enforces them so a crafted POST
cannot store more than the form allows.

Storage reminder (flat ``disagg_data``): ``"<rowId>_<column>": value`` and
``"row_label|<rowId>": "name"`` for rows added with "Add row".
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

from app.utils.api.api_serialization import (
    MATRIX_HEADER_KEY_PREFIX,
    MATRIX_ROW_LABEL_PREFIX,
    MATRIX_ROW_TOTAL_COLUMN,
    MATRIX_USER_ROW_ID_RE,
    _is_matrix_metadata_key,
    _lookup_matrix_column_label,
    _parse_matrix_cell_key,
    _resolve_matrix_cell,
    matrix_allows_user_rows,
    matrix_flag_on,
)
from app.utils.forms.matrix_calculation import is_matrix_text_column

logger = logging.getLogger(__name__)

# What one save may store. matrix_table.html passes these to the browser
# (data-user-rows-max, maxlength on the row name and text cells).
MATRIX_USER_ROWS_MAX = 200
MATRIX_USER_ROW_LABEL_MAX_LENGTH = 500
MATRIX_TEXT_CELL_MAX_LENGTH = 5000

_EMPTY_SENTINELS = frozenset({'', 'None', 'null', 'undefined'})
_TICKED = (True, 1, '1', 'true', 'True', 'yes', 'Yes')


def matrix_fixed_row_ids(matrix_config: Any) -> Set[str]:
    """Ids of the rows set in the form builder (the value stored in their cell keys)."""
    if not isinstance(matrix_config, dict):
        return set()
    out: Set[str] = set()
    for row in matrix_config.get('rows') or []:
        if isinstance(row, dict):
            text = row.get('text')
            if text not in (None, ''):
                out.add(str(text))
        elif row not in (None, ''):
            out.add(str(row))
    return out


def _matrix_columns(matrix_config: Any) -> List[dict]:
    if not isinstance(matrix_config, dict):
        return []
    return [c for c in (matrix_config.get('columns') or []) if isinstance(c, dict) and c.get('name')]


def _column_type(column: Optional[dict]) -> str:
    return str((column or {}).get('type') or '').strip().lower()


def _select_options(column: dict) -> Set[str]:
    raw = column.get('options')
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(option).strip() for option in raw if option is not None and str(option).strip()}


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def is_user_row_id(row_id: Any, fixed_row_ids: Iterable[str] = ()) -> bool:
    """True for an id the entry form generates for an added row (never a fixed row)."""
    text = '' if row_id is None else str(row_id)
    return bool(MATRIX_USER_ROW_ID_RE.match(text)) and text not in set(fixed_row_ids or ())


def sanitize_matrix_submission(
    matrix_data: Any,
    matrix_config: Any,
    previous_data: Any = None,
    *,
    log_prefix: str = 'matrix',
) -> Any:
    """Apply the "Add row" / text / dropdown rules to a submitted matrix payload.

    - ``row_label|<id>`` keys are kept only for a manual matrix with ``allow_user_rows``
      and an id the entry form generates (``MATRIX_USER_ROW_ID_RE``) that is not a
      fixed row. If the setting was turned off later, a name already saved unchanged is
      kept, so the next save does not wipe it. In a manual matrix, cells under
      generated ids follow the same rule (they belong to added rows).
    - At most ``MATRIX_USER_ROWS_MAX`` added rows are kept (the oldest: ids sort by
      creation time).
    - Row names are cut to ``MATRIX_USER_ROW_LABEL_MAX_LENGTH`` characters and text
      cells to ``MATRIX_TEXT_CELL_MAX_LENGTH``. A string longer than that in any other
      column is dropped (numbers are never that long). Objects/lists in text cells are
      dropped.
    - A dropdown value must be one of the column options, or the value already saved
      under that key (the form keeps a saved choice that was later removed from the
      options).

    ``matrix_config`` should be resolved for the assignment (column names as saved).
    Returns a new dict (``matrix_data`` itself when it is not a non-empty dict).
    """
    if not isinstance(matrix_data, dict) or not matrix_data:
        return matrix_data
    config = matrix_config if isinstance(matrix_config, dict) else {}
    previous = previous_data if isinstance(previous_data, dict) else {}
    if previous.get('mode') == 'matrix' and isinstance(previous.get('values'), dict):
        previous = previous['values']

    allows = matrix_allows_user_rows(config)
    # List / hybrid matrices have no added rows: their row ids come from the list or
    # from a typed custom row name (which may look like a generated id), so their
    # cells are never treated as added-row cells.
    manual = str(config.get('row_mode') or 'manual').strip().lower() == 'manual'
    fixed = matrix_fixed_row_ids(config)
    columns = {str(c['name']): c for c in _matrix_columns(config)}
    dropped: Set[str] = set()

    # 1) Names of added rows.
    labels: Dict[str, str] = {}
    for key, raw in matrix_data.items():
        if not isinstance(key, str) or not key.startswith(MATRIX_ROW_LABEL_PREFIX):
            continue
        row_id = key[len(MATRIX_ROW_LABEL_PREFIX):]
        keep = is_user_row_id(row_id, fixed) and _is_scalar(raw) and (allows or previous.get(key) == raw)
        if not keep:
            dropped.add(key)
            continue
        labels[row_id] = '' if raw is None else str(raw).strip()[:MATRIX_USER_ROW_LABEL_MAX_LENGTH]

    # 2) Split cell keys once; added rows are also known by their cells.
    parsed: Dict[str, tuple] = {}
    user_rows: Set[str] = set(labels)
    for key in matrix_data:
        if not isinstance(key, str) or key.startswith('_') or _is_matrix_metadata_key(key):
            continue
        row_id, column_name = _parse_matrix_cell_key(key, config)
        parsed[key] = (row_id, column_name)
        if manual and row_id is not None and is_user_row_id(row_id, fixed) and (allows or key in previous):
            user_rows.add(str(row_id))

    kept_rows = set(sorted(user_rows)[:MATRIX_USER_ROWS_MAX])
    if len(user_rows) > len(kept_rows):
        logger.warning('%s: %d added row(s) over the limit of %d were not saved',
                       log_prefix, len(user_rows) - len(kept_rows), MATRIX_USER_ROWS_MAX)

    out: Dict[str, Any] = {}
    for key, value in matrix_data.items():
        if not isinstance(key, str):
            dropped.add(str(key))
            continue
        if key.startswith(MATRIX_ROW_LABEL_PREFIX):
            row_id = key[len(MATRIX_ROW_LABEL_PREFIX):]
            if row_id in labels and row_id in kept_rows:
                out[key] = labels[row_id]
            else:
                dropped.add(key)
            continue
        if key not in parsed:
            # "_table" etc. and other metadata (column-header choices, GO flags).
            out[key] = value
            continue

        row_id, column_name = parsed[key]
        if manual and row_id is not None and is_user_row_id(row_id, fixed) and str(row_id) not in kept_rows:
            dropped.add(key)
            continue

        column = columns.get(column_name) if column_name else None
        if column is not None and is_matrix_text_column(column):
            # A prefilled cell may be {"original", "modified"}; check its effective value
            # and keep the stored shape unless it has to be cut.
            wrapped = isinstance(value, dict)
            effective = (value.get('modified') if value.get('modified') is not None else value.get('original'))                 if wrapped and ('modified' in value or 'original' in value) else value
            if effective is None:
                out[key] = value
                continue
            if not _is_scalar(effective) or (wrapped and not ('modified' in value or 'original' in value)):
                dropped.add(key)
                continue
            text = str(effective)
            if _column_type(column) == 'select' and text.strip():
                if text.strip() not in _select_options(column) and previous.get(key) != value:
                    dropped.add(key)
                    continue
            if len(text) > MATRIX_TEXT_CELL_MAX_LENGTH:
                out[key] = text[:MATRIX_TEXT_CELL_MAX_LENGTH]
            else:
                out[key] = value if wrapped else text
            continue
        if isinstance(value, str) and len(value) > MATRIX_TEXT_CELL_MAX_LENGTH:
            dropped.add(key)
            continue
        out[key] = value

    if dropped:
        logger.warning('%s: dropped %d submitted key(s) the form cannot produce: %s',
                       log_prefix, len(dropped), sorted(dropped)[:20])
    return out


def _cell_filled(raw: Any, column: Optional[dict]) -> bool:
    """True when a stored cell holds an answer ("0" is a number; an unticked box is not)."""
    value = _resolve_matrix_cell(raw)
    if value is None:
        return False
    if _column_type(column) == 'tick':
        return value in _TICKED
    if isinstance(value, (dict, list)):
        return bool(value)
    return str(value).strip() not in _EMPTY_SENTINELS


def _person_fills_column(column: dict) -> bool:
    """False for calculated and read-only lookup (variable) columns: the form fills those."""
    col_type = _column_type(column)
    if col_type == 'calculated':
        return False
    if (column.get('is_variable') is True or col_type == 'variable') and column.get('variable_readonly') is not False:
        return False
    return True


def required_matrix_columns(matrix_config: Any) -> List[dict]:
    """Columns marked ``required`` that a person fills in.

    Calculated columns and read-only lookup (variable) columns are filled by the form,
    so ``required`` is ignored on them (their inputs are disabled in the browser too).
    """
    return [
        column for column in _matrix_columns(matrix_config)
        if matrix_flag_on(column.get('required')) and _person_fills_column(column)
    ]


def matrix_required_column_gaps(matrix_data: Any, matrix_config: Any) -> List[str]:
    """Names (as shown in the form) of required columns left empty in a row with data.

    One rule for the browser (``collectMatrixValidationErrors``) and the server: a
    required column needs a value in every row that has any value (a cell, or the name
    of an added row). Rows with nothing in them are ignored, so an optional, empty
    matrix passes. A column whose header still has to be chosen (``header_type:
    selectable``) is locked in the form and skipped.

    ``matrix_config`` must be resolved for the assignment so column names match the
    saved keys; a column that still carries a ``[variable]`` placeholder is skipped.
    """
    if not isinstance(matrix_data, dict) or not matrix_data:
        return []
    if matrix_data.get('mode') == 'matrix' and isinstance(matrix_data.get('values'), dict):
        matrix_data = matrix_data['values']
    required = required_matrix_columns(matrix_config)
    if not required:
        return []
    # Only cells a person fills make a row "have data" (a calculated or looked-up value
    # appears in every row by itself).
    columns = {str(c['name']): c for c in _matrix_columns(matrix_config) if _person_fills_column(c)}

    rows_with_data: Set[str] = set()
    for key, raw in matrix_data.items():
        if not isinstance(key, str) or key.startswith('_'):
            continue
        if key.startswith(MATRIX_ROW_LABEL_PREFIX):
            if raw is not None and str(raw).strip():
                rows_with_data.add(key[len(MATRIX_ROW_LABEL_PREFIX):])
            continue
        if _is_matrix_metadata_key(key):
            continue
        row_id, column_name = _parse_matrix_cell_key(key, matrix_config)
        if row_id is None or column_name not in columns or column_name == MATRIX_ROW_TOTAL_COLUMN:
            continue
        if _cell_filled(raw, columns[column_name]):
            rows_with_data.add(str(row_id))
    if not rows_with_data:
        return []

    language = _current_language()
    gaps: List[str] = []
    for column in required:
        name = str(column['name'])
        if '[' in name:
            continue
        if column.get('header_type') == 'selectable':
            header = matrix_data.get(f'{MATRIX_HEADER_KEY_PREFIX}{name}')
            if header is None or not str(header).strip():
                continue
        if any(not _cell_filled(matrix_data.get(f'{row}_{name}'), column) for row in rows_with_data):
            gaps.append(str(_lookup_matrix_column_label(matrix_config, name, language=language) or name).strip())
    return gaps


def _current_language() -> str:
    """Language of the current request (column names in messages), else 'en'."""
    try:
        from flask_babel import get_locale

        locale = get_locale()
        return (getattr(locale, 'language', None) or 'en') if locale else 'en'
    except Exception:
        return 'en'
