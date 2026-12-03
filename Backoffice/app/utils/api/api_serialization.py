# ========== API Serialization Utilities ==========
"""
Serialization functions for API responses.
Extracted from routes/api.py for better organization and reusability.
"""

import logging
import re
from datetime import date, datetime
from typing import Any, Optional

from app.services.forms.reporting_period_service import period_chronology_sort_key

from app.utils.forms.form_localization import get_localized_indicator_name, get_localized_validation_message
from app.utils.api.api_formatting import format_answer_value
from app.utils.api.api_helpers import extract_numeric_value
from app.utils.api.api_pagination import SQL_IN_BATCH_SIZE
from app.utils.api.api_percentage import apply_api_percentage_scale
from flask import current_app
from sqlalchemy import func
from sqlalchemy.orm import joinedload as _joinedload_impl
from app import db
from app.models import FormTemplate, AssignedForm
from app.models.assignments import AssignmentEntityStatus, AssignmentPageStatus, PublicSubmission
from app.models.forms import DynamicIndicatorData, FormData, RepeatGroupData, RepeatGroupInstance
from app.models.organization import resolve_ns_status

logger = logging.getLogger(__name__)


def _iso_to_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def format_country_info(country):
    """Helper function to format comprehensive country information."""
    if not country:
        return None

    # National Society details are sourced from the related model
    try:
        ns = country.primary_national_society
    except Exception as e:
        logger.debug("Could not get primary_national_society for country %s: %s", country.id if country else None, e)
        ns = None

    translatable_langs = (
        current_app.config.get("TRANSLATABLE_LANGUAGES")
        or current_app.config.get("SUPPORTED_LANGUAGES")
        or []
    )
    # Normalize: keep only base ISO code and drop English
    translatable_langs = [
        (c or "").split("_", 1)[0].split("-", 1)[0].strip().lower()
        for c in translatable_langs
    ]
    translatable_langs = [c for c in translatable_langs if c and c != "en"]

    # Get multilingual names from JSONB field directly (no hardcoded language codes)
    name_translations = country.name_translations if isinstance(getattr(country, "name_translations", None), dict) else {}
    multilingual_names = {lc: name_translations.get(lc) for lc in translatable_langs}

    ns_translations = {}
    if ns and isinstance(getattr(ns, "name_translations", None), dict):
        ns_translations = ns.name_translations
    multilingual_ns_names = {lc: ns_translations.get(lc) for lc in translatable_langs}

    return {
        'id': country.id,
        'name': country.name,
        'iso3': country.iso3,
        'iso2': country.iso2,  # NEW: ISO 2-letter country code
        'national_society_name': (ns.name if ns else None),
        'region': country.region,
        'secretariat_regional_office_id': getattr(country, 'secretariat_regional_office_id', None),
        'status': country.status,
        'preferred_language': country.preferred_language,
        'currency_code': country.currency_code,
        'multilingual_names': multilingual_names,
        'multilingual_national_society_names': multilingual_ns_names
    }


def format_country_info_minimal(country):
    """Lightweight country info formatter that avoids N+1 queries."""
    if not country:
        return None
    return {
        'id': country.id,
        'name': country.name,
        'iso3': country.iso3,
        'iso2': country.iso2,
        'region': country.region,
        'secretariat_regional_office_id': getattr(country, 'secretariat_regional_office_id', None),
    }


def format_national_society_info(national_society):
    """Format a NationalSociety row for API dimension tables."""
    if not national_society:
        return None
    country = getattr(national_society, 'country', None)
    translatable_langs = (
        current_app.config.get("TRANSLATABLE_LANGUAGES")
        or current_app.config.get("SUPPORTED_LANGUAGES")
        or []
    )
    translatable_langs = [
        (c or "").split("_", 1)[0].split("-", 1)[0].strip().lower()
        for c in translatable_langs
    ]
    translatable_langs = [c for c in translatable_langs if c and c != "en"]
    name_translations = (
        national_society.name_translations
        if isinstance(getattr(national_society, "name_translations", None), dict)
        else {}
    )
    multilingual_names = {lc: name_translations.get(lc) for lc in translatable_langs}
    part_of = getattr(national_society, 'part_of', None)
    raw_status = getattr(national_society, 'status', None)
    if not isinstance(raw_status, str):
        raw_status = None
    raw_is_active = getattr(national_society, 'is_active', True)
    if not isinstance(raw_is_active, bool):
        raw_is_active = bool(raw_is_active)
    status, is_active = resolve_ns_status(raw_status, raw_is_active)
    return {
        'id': national_society.id,
        'name': national_society.name,
        'code': national_society.code,
        'description': national_society.description,
        'country_id': national_society.country_id,
        'country_name': country.name if country else None,
        'country_iso2': country.iso2 if country else None,
        'country_iso3': country.iso3 if country else None,
        'is_active': is_active,
        'status': status,
        'part_of': part_of if isinstance(part_of, list) else [],
        'multilingual_names': multilingual_names,
    }


_MATRIX_LOOKUP_DIMENSIONS = {
    'country_map': {
        'row_entity_type': 'country',
        'join_dimension': 'countries',
        'join_key': 'id',
    },
    'national_society': {
        'row_entity_type': 'national_society',
        'join_dimension': 'national_societies',
        'join_key': 'id',
    },
    'indicator_bank': {
        'row_entity_type': 'indicator',
        'join_dimension': 'indicator_bank',
        'join_key': 'id',
    },
}


def resolve_matrix_join_metadata(matrix_config):
    """Derive join hints for matrix row entities from matrix_config."""
    if not isinstance(matrix_config, dict):
        return None
    row_mode = str(matrix_config.get('row_mode') or 'manual').strip().lower()
    lookup_raw = matrix_config.get('lookup_list_id') or matrix_config.get('_table') or ''
    lookup_list_id = str(lookup_raw).strip() if lookup_raw not in (None, '') else ''
    display_raw = matrix_config.get('list_display_column') or matrix_config.get('display_column') or 'name'
    meta = {
        'row_mode': row_mode,
        'lookup_list_id': lookup_list_id or None,
        'list_display_column': str(display_raw).strip() or 'name',
        'row_entity_type': 'manual',
        'join_dimension': None,
        'join_key': None,
    }
    if row_mode == 'list_library' and lookup_list_id:
        known = _MATRIX_LOOKUP_DIMENSIONS.get(lookup_list_id)
        if known:
            meta.update(known)
        elif str(lookup_list_id).isdigit():
            meta.update({
                'row_entity_type': 'lookup_list_row',
                'join_dimension': 'lookup_list_rows',
                'join_key': 'id',
                'lookup_list_id': int(lookup_list_id),
            })
        else:
            meta['row_entity_type'] = 'lookup'
    else:
        rows = matrix_config.get('rows') or []
        if isinstance(rows, list):
            meta['rows'] = rows
    columns = matrix_config.get('columns') or []
    if isinstance(columns, list) and columns:
        meta['columns'] = columns
    # Preserve totals-visibility flags so downstream total computation (matrix_cells[]
    # calculated totals, star-layout disaggregation_data, bridge_disagg_values) matches
    # what the form author actually configured, instead of silently defaulting to "on".
    # include_calculated_totals_in_api is a separate, API-only gate layered on top:
    # it lets a form author keep totals visible on-screen (show_row_totals/
    # show_column_totals) while still excluding them from API/export output.
    for flag in (
        'show_row_totals',
        'show_column_totals',
        'row_total_manual_enabled',
        'include_calculated_totals_in_api',
        'allow_user_rows',
    ):
        if flag in matrix_config:
            meta[flag] = matrix_config[flag]
    position = matrix_config.get('row_total_position')
    if isinstance(position, int) and not isinstance(position, bool) and position >= 0:
        meta['row_total_position'] = position
    return meta


def _index_dimension_table(table):
    """Build an id-indexed lookup from a dimension table array."""
    return {
        row['id']: row
        for row in (table or [])
        if isinstance(row, dict) and row.get('id') is not None
    }


def _lookup_matrix_column_label(matrix_config, column_key, *, language='en'):
    """Resolve a matrix column display label from form item matrix_config.

    Priority: explicit ``label`` -> ``name_translations[language]`` (or any other
    available translation) -> raw ``name`` -> the column key itself. Falling
    straight to the internal key (e.g. ``ns_fun``) skips a human-readable name
    that is often already sitting right next to it in ``name_translations``.
    """
    if not column_key:
        return None
    for col in (matrix_config or {}).get('columns') or []:
        if not isinstance(col, dict):
            continue
        name = col.get('name') if col.get('name') is not None else col.get('key')
        if str(name) != str(column_key):
            continue
        label = col.get('label')
        if label:
            return label
        translations = col.get('name_translations')
        if isinstance(translations, dict):
            translated = translations.get(language) or next(
                (v for v in translations.values() if v), None
            )
            if translated:
                return translated
        return col.get('name') or str(column_key)
    return str(column_key)


def _lookup_matrix_column_type(matrix_config, column_key):
    """Builder type of a matrix column (``number`` when the column has none).

    The row-total column (``Total``) is numeric. Unknown keys return None.
    """
    if not column_key:
        return None
    for col in (matrix_config or {}).get('columns') or []:
        if isinstance(col, dict):
            name = col.get('name') if col.get('name') is not None else col.get('key')
            if str(name) == str(column_key):
                return str(col.get('type') or 'number').strip().lower() or 'number'
        elif col is not None and str(col) == str(column_key):
            return 'number'
    if str(column_key) == MATRIX_ROW_TOTAL_COLUMN:
        return 'number'
    return None


def _lookup_manual_matrix_row_label(matrix_config, row_entity_id):
    """Resolve a manual-matrix row label from configured row definitions."""
    if row_entity_id is None:
        return None
    for row in (matrix_config or {}).get('rows') or []:
        if isinstance(row, str) and str(row) == str(row_entity_id):
            return row
        if isinstance(row, dict):
            row_id = row.get('id') if row.get('id') is not None else row.get('key')
            if str(row_id) == str(row_entity_id):
                return row.get('label') or row.get('name') or str(row_entity_id)
    return str(row_entity_id)


def _resolve_matrix_entity_snapshot(join_dimension, row_entity_id, dim_indexes):
    """Inline entity attributes for list-library matrix rows."""
    lookup_id = row_entity_id
    try:
        lookup_id = int(row_entity_id)
    except (TypeError, ValueError):
        lookup_id = row_entity_id

    snapshot = {
        'entity_id': lookup_id if isinstance(lookup_id, int) else None,
        'entity_name': None,
        'entity_iso2': None,
        'entity_iso3': None,
        'entity_code': None,
        'entity_country_id': None,
        'entity_country_name': None,
    }
    if join_dimension == 'countries':
        entity = dim_indexes.get('countries', {}).get(lookup_id)
        if entity:
            snapshot.update({
                'entity_id': entity.get('id'),
                'entity_name': entity.get('name'),
                'entity_iso2': entity.get('iso2'),
                'entity_iso3': entity.get('iso3'),
            })
    elif join_dimension == 'national_societies':
        entity = dim_indexes.get('national_societies', {}).get(lookup_id)
        if entity:
            snapshot.update({
                'entity_id': entity.get('id'),
                'entity_name': entity.get('name'),
                'entity_code': entity.get('code'),
                # ISO codes of the society's own country.
                'entity_iso2': entity.get('country_iso2'),
                'entity_iso3': entity.get('country_iso3'),
                'entity_country_id': entity.get('country_id'),
                'entity_country_name': entity.get('country_name'),
            })
    elif join_dimension == 'indicator_bank':
        entity = dim_indexes.get('indicator_bank', {}).get(lookup_id)
        if entity:
            snapshot.update({
                'entity_id': entity.get('id'),
                'entity_name': entity.get('name'),
            })
    return snapshot


def build_matrix_context(
    *,
    row_entity_id=None,
    row_entity_type=None,
    row_entity_label=None,
    join_dimension=None,
    column_key=None,
    column_label=None,
    column_type=None,
    column_header=None,
    column_header_code=None,
    source='reported',
    entity_id=None,
    entity_name=None,
    entity_iso2=None,
    entity_iso3=None,
    entity_code=None,
    entity_country_id=None,
    entity_country_name=None,
):
    """Build a grouped matrix context for nested expansion in BI tools."""
    return {
        'source': source,
        'row': {
            'entity_id': row_entity_id,
            'entity_type': row_entity_type,
            'label': row_entity_label,
            'join_dimension': join_dimension,
        },
        'column': {
            'key': column_key,
            'label': column_label,
            # Column type from the builder (number_whole, number_decimal, tick, calculated,
            # text, select, ...). "text" / "select" cells hold strings, so BI tools can
            # split them from numeric values.
            'type': column_type,
            # Value picked in a selectable column header (e.g. the emergency appeal behind
            # "EA1") and the appeal code (MDR...) parsed from it, when there is one.
            'header': column_header,
            'code': column_header_code,
        },
        'entity': {
            'id': entity_id,
            'name': entity_name,
            'iso2': entity_iso2,
            'iso3': entity_iso3,
            'code': entity_code,
            'country_id': entity_country_id,
            'country_name': entity_country_name,
        },
    }


_MATRIX_CELL_NESTED_KEYS = frozenset({
    'row_entity_id',
    'row_entity_type',
    'row_entity_label',
    'join_dimension',
    'column_key',
    'column_label',
    'column_header',
    'column_header_code',
    'source',
    'entity_id',
    'entity_name',
    'entity_iso2',
    'entity_iso3',
    'entity_code',
    'entity_country_id',
    'entity_country_name',
})


def enrich_matrix_cells(
    matrix_cells,
    form_items_table=None,
    *,
    countries_table=None,
    national_societies_table=None,
    indicator_bank_table=None,
):
    """
    Add grouped matrix context with resolved labels and entity attributes.

    Matrix-specific fields are nested under ``matrix`` with ``row``, ``column``,
    and ``entity`` sub-groups for selective expansion in Power Query / BI tools.
    """
    form_items_index = _index_dimension_table(form_items_table)
    dim_indexes = {
        'countries': _index_dimension_table(countries_table),
        'national_societies': _index_dimension_table(national_societies_table),
        'indicator_bank': _index_dimension_table(indicator_bank_table),
    }
    enriched = []
    for cell in matrix_cells or []:
        if not isinstance(cell, dict):
            continue
        form_item_id = cell.get('form_item_id')
        form_item = form_items_index.get(form_item_id) or {}
        matrix_config = form_item.get('matrix_config') or {}
        join_dimension = cell.get('join_dimension') or matrix_config.get('join_dimension')
        row_entity_id = cell.get('row_entity_id')
        row_entity_type = cell.get('row_entity_type')
        if not join_dimension and matrix_config.get('row_mode') == 'hybrid':
            # Hybrid matrices mix typed rows (HNS, IFRC Secretariat) with rows picked from a
            # lookup list; the picked rows are saved by id (e.g. a National Society id).
            known = _MATRIX_LOOKUP_DIMENSIONS.get(matrix_config.get('lookup_list_id') or '')
            if known and isinstance(row_entity_id, int) and not isinstance(row_entity_id, bool):
                join_dimension = known['join_dimension']
                row_entity_type = known['row_entity_type']
        column_key = cell.get('column_key')
        column_label = _lookup_matrix_column_label(matrix_config, column_key)

        entity_snapshot = _resolve_matrix_entity_snapshot(
            join_dimension, row_entity_id, dim_indexes
        )
        if cell.get('row_entity_type') == MATRIX_USER_ROW_ENTITY_TYPE:
            # Row added in the entry form: its label was typed with the data.
            row_entity_label = cell.get('row_entity_label') or ''
        elif entity_snapshot.get('entity_name'):
            row_entity_label = entity_snapshot['entity_name']
        elif matrix_config.get('row_mode') == 'manual' or not join_dimension:
            row_entity_label = _lookup_manual_matrix_row_label(
                matrix_config, row_entity_id
            )
        else:
            row_entity_label = (
                str(row_entity_id) if row_entity_id is not None else None
            )

        out = {
            key: value
            for key, value in cell.items()
            if key not in _MATRIX_CELL_NESTED_KEYS
        }
        out['matrix'] = build_matrix_context(
            row_entity_id=row_entity_id,
            row_entity_type=row_entity_type,
            row_entity_label=row_entity_label,
            join_dimension=join_dimension,
            column_key=column_key,
            column_label=column_label,
            column_type=_lookup_matrix_column_type(matrix_config, column_key),
            column_header=cell.get('column_header'),
            column_header_code=cell.get('column_header_code'),
            source=cell.get('source') or 'reported',
            entity_id=entity_snapshot.get('entity_id'),
            entity_name=entity_snapshot.get('entity_name'),
            entity_iso2=entity_snapshot.get('entity_iso2'),
            entity_iso3=entity_snapshot.get('entity_iso3'),
            entity_code=entity_snapshot.get('entity_code'),
            entity_country_id=entity_snapshot.get('entity_country_id'),
            entity_country_name=entity_snapshot.get('entity_country_name'),
        )
        enriched.append(out)
    return enriched


def _coerce_matrix_entity_id(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return raw


MATRIX_ROW_TOTAL_COLUMN = 'Total'
MATRIX_HEADER_KEY_PREFIX = 'col_header|'
# Label of a row added in the entry form ("Add row"): ``row_label|<rowId>``.
# The row id is generated (never the label), so renaming a row keeps its cells.
MATRIX_ROW_LABEL_PREFIX = 'row_label|'
MATRIX_USER_ROW_ENTITY_TYPE = 'user'
_MATRIX_GO_UNMATCHED_PREFIXES = ('col_header_go_unmatched|', 'row_go_unmatched|')


def _is_matrix_metadata_key(key: str) -> bool:
    """True for keys that store selectable column-header choices, GO-unmatched flags
    or the labels of rows added in the entry form.

    These keys are not cell data and must be preserved through pruning/serialisation.
    """
    if not isinstance(key, str):
        return False
    return (
        key.startswith(MATRIX_HEADER_KEY_PREFIX)
        or key.startswith(MATRIX_ROW_LABEL_PREFIX)
        or any(key.startswith(p) for p in _MATRIX_GO_UNMATCHED_PREFIXES)
    )


def matrix_user_row_labels(values) -> dict:
    """``{rowId: label}`` for rows added in the entry form (``row_label|<rowId>`` keys).

    The label may be an empty string when the row only holds cell values. Only ids the
    entry form generates (``MATRIX_USER_ROW_ID_RE``) count, so a stray ``row_label|``
    key can never rename a fixed row or a list (e.g. National Society) row.
    """
    labels = {}
    if not isinstance(values, dict):
        return labels
    for key, raw in values.items():
        if not isinstance(key, str) or not key.startswith(MATRIX_ROW_LABEL_PREFIX):
            continue
        row_id = key[len(MATRIX_ROW_LABEL_PREFIX):]
        if not row_id or not MATRIX_USER_ROW_ID_RE.match(row_id):
            continue
        labels[row_id] = '' if raw is None else str(raw).strip()
    return labels


# Ids the entry form generates for added rows: "u" + creation time in base 36
# (zero-padded, so ids sort by creation) + a random suffix. Keep in sync with
# generateUserRowId in static/js/forms/modules/matrix/user-rows.js.
MATRIX_USER_ROW_ID_RE = re.compile(r'^u[0-9a-z]{9,}$')


_MATRIX_TRUTHY_FLAG_STRINGS = frozenset({'true', '1', 'yes', 'y', 'on'})


def matrix_flag_on(value) -> bool:
    """Matrix config flag truthiness, the same in Python, Jinja and JS.

    ``True``, the number ``1`` and the strings true/1/yes/y/on (any case) are on;
    anything else (missing, other numbers, other strings, objects) is off. Keep in sync
    with ``__strictConfigFlag`` in static/js/forms/modules/matrix/formatting.js.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in _MATRIX_TRUTHY_FLAG_STRINGS
    return False


def matrix_allows_user_rows(matrix_config) -> bool:
    """True for a manual matrix whose builder setting lets people add their own rows.

    The single rule for "Add row": used by the save path, exports, the API and (as a
    Jinja global) matrix_table.html. JS: ``__matrixAllowsUserRows`` in formatting.js.
    """
    if not isinstance(matrix_config, dict):
        return False
    row_mode = str(matrix_config.get('row_mode') or 'manual').strip().lower()
    if row_mode != 'manual':
        return False
    return matrix_flag_on(matrix_config.get('allow_user_rows'))


def matrix_user_row_ids(matrix_data, column_names, fixed_row_ids=()) -> list:
    """Rows added in the entry form as ``[(row_id, label), ...]`` in creation order.

    A row is known by its ``row_label|<rowId>`` key, or (if that key is gone) by cells
    under a generated row id. ``column_names`` are the configured column codes used to
    split ``rowId_columnName`` keys (longest match first); fixed rows are excluded.
    """
    if not isinstance(matrix_data, dict):
        return []
    labels = matrix_user_row_labels(matrix_data)
    fixed = {str(r) for r in (fixed_row_ids or ()) if r not in (None, '')}
    names = sorted({str(n) for n in (column_names or ()) if n}, key=len, reverse=True)
    row_ids = set(labels)
    for key in matrix_data:
        if not isinstance(key, str) or key.startswith('_') or _is_matrix_metadata_key(key):
            continue
        for name in names:
            suffix = '_' + name
            if key.endswith(suffix) and len(key) > len(suffix):
                candidate = key[:-len(suffix)]
                if MATRIX_USER_ROW_ID_RE.match(candidate):
                    row_ids.add(candidate)
                break
    return [(rid, labels.get(rid, '')) for rid in sorted(row_ids - fixed)]


def _is_matrix_header_data_key(key):
    """True for disagg_data keys that store a selectable column-header choice."""
    return isinstance(key, str) and key.startswith(MATRIX_HEADER_KEY_PREFIX)


def _matrix_config_flag(matrix_config, key, default=True):
    if not matrix_config:
        return default
    value = matrix_config.get(key)
    if value is None:
        return default
    return bool(value)


def _matrix_column_defs(matrix_config):
    from app.utils.forms.matrix_calculation import column_counts_toward_row_total, is_matrix_text_column

    columns = (matrix_config or {}).get('columns') or []
    defs = []
    for col in columns:
        if isinstance(col, dict):
            name = col.get('name')
            if not name:
                continue
            defs.append({
                'name': str(name),
                'type': col.get('type') or 'number',
                'label': col.get('label') or str(name),
                'counts_toward_row_total': column_counts_toward_row_total(col),
                'is_text': is_matrix_text_column(col),
            })
        elif col:
            name = str(col)
            defs.append({
                'name': name,
                'type': 'number',
                'label': name,
                'counts_toward_row_total': True,
                'is_text': False,
            })
    return defs


def _matrix_row_total_cell_key(row_id):
    return f'{row_id}_{MATRIX_ROW_TOTAL_COLUMN}'


def _is_matrix_row_total_key(key):
    return isinstance(key, str) and key.endswith(f'_{MATRIX_ROW_TOTAL_COLUMN}')


def _matrix_cell_value_to_number(value):
    resolved = _resolve_matrix_cell(value)
    if resolved is None or resolved == '':
        return 0
    if isinstance(resolved, bool):
        return 1 if resolved else 0
    if isinstance(resolved, (int, float)):
        return float(resolved)
    try:
        return float(str(resolved).replace(',', '').strip())
    except (TypeError, ValueError):
        return 0


def _stored_matrix_row_total_manual_scalar(stored):
    if stored is None or stored == '':
        return None
    if isinstance(stored, dict):
        if stored.get('isModified') and stored.get('modified') not in (None, ''):
            return _matrix_cell_value_to_number(stored.get('modified'))
        return None
    num = _matrix_cell_value_to_number(stored)
    return num if num else None


def _parse_matrix_cell_key(key, matrix_config=None):
    """Split ``rowId_columnName`` using matrix column names (longest suffix match)."""
    if not isinstance(key, str) or key.startswith('_') or _is_matrix_metadata_key(key):
        return None, None
    column_defs = _matrix_column_defs(matrix_config)
    if column_defs:
        for col in sorted(column_defs, key=lambda c: len(c['name']), reverse=True):
            suffix = f"_{col['name']}"
            if key.endswith(suffix) and len(key) > len(suffix):
                return key[:-len(suffix)], col['name']
        if _matrix_config_flag(matrix_config, 'show_row_totals', True):
            total_suffix = f'_{MATRIX_ROW_TOTAL_COLUMN}'
            if key.endswith(total_suffix) and len(key) > len(total_suffix):
                return key[:-len(total_suffix)], MATRIX_ROW_TOTAL_COLUMN
        if any('[' in col['name'] for col in column_defs):
            # Unresolved [variable] column codes cannot be matched by suffix. Split on
            # the first underscore instead of dropping the cell.
            return parse_matrix_disagg_key(key)
        return None, None
    return parse_matrix_disagg_key(key)


def prune_stale_matrix_cell_keys(matrix_data, matrix_config):
    """Drop matrix cell keys whose column suffix no longer matches a configured column.

    Column ``name`` values are occasionally renamed in the form builder after
    data has already been saved (e.g. item 1403's funding column went from
    ``NS 2025 Total Funding`` to ``ns_fun``). Old cell keys like
    ``HNS other sources_NS 2025 Total Funding`` then linger in ``disagg_data``
    forever: they don't match any current row/column pairing, so they're
    invisible in the UI and excluded from totals, but they stay in the JSON.

    Only prunes when the matrix has explicit ``columns`` defined — matrices
    without column definitions fall back to a naive last-underscore split in
    ``_parse_matrix_cell_key`` that would treat every key as "valid", so we
    leave those untouched rather than risk deleting legitimate data.
    """
    if not isinstance(matrix_data, dict) or not matrix_data:
        return matrix_data
    column_defs = _matrix_column_defs(matrix_config)
    if not column_defs:
        return matrix_data
    # A column name that still carries a [variable] placeholder is a template, not the
    # name its cells were saved under. Callers should pass the config resolved for the
    # assignment; if they could not, keep everything rather than drop valid cells.
    if any('[' in col['name'] for col in column_defs):
        return matrix_data

    pruned = {}
    for key, value in matrix_data.items():
        if not isinstance(key, str) or key.startswith('_'):
            pruned[key] = value
            continue
        if _is_matrix_metadata_key(key):
            pruned[key] = value
            continue
        _, column_key = _parse_matrix_cell_key(key, matrix_config)
        if column_key is None:
            continue
        pruned[key] = value
    return pruned


def _iter_matrix_data_cells(values, matrix_config, *, row_total_only=False):
    """Numeric cells as ``(row_id, column_key, number)``. Text/dropdown columns are skipped."""
    column_defs = _matrix_column_defs(matrix_config)
    column_names = {col['name'] for col in column_defs}
    text_names = {col['name'] for col in column_defs if col.get('is_text')}
    included = {
        col['name'] for col in column_defs
        if col.get('counts_toward_row_total') and col.get('type') != 'calculated'
    }
    for key, raw in (values or {}).items():
        if _is_matrix_metadata_key(key):
            continue
        row_id, column_key = _parse_matrix_cell_key(key, matrix_config)
        if row_id is None or not column_key:
            continue
        if column_key == MATRIX_ROW_TOTAL_COLUMN:
            continue
        if column_names and column_key not in column_names:
            continue
        if column_key in text_names:
            continue
        if row_total_only and included and column_key not in included:
            continue
        yield row_id, column_key, _matrix_cell_value_to_number(raw)


def _matrix_cell_has_number(raw):
    value = _resolve_matrix_cell(raw)
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        try:
            float(value.replace(',', '').strip())
            return True
        except ValueError:
            return False
    return False


def matrix_config_can_split_keys(matrix_config):
    """True when the config has columns whose names match saved keys (no ``[variable]`` left)."""
    defs = _matrix_column_defs(matrix_config)
    return bool(defs) and not any('[' in col['name'] for col in defs)


def sum_numeric_matrix_cells(values, matrix_config, *, row_filter=None):
    """Grand total of a matrix: numeric cells of the columns that count toward the row total.

    Text and dropdown columns, ``row_label|`` / ``col_header|`` metadata and stored
    ``{row}_Total`` keys never count (a dropdown "2024" is not a number of people).
    ``row_filter`` keeps keys containing that text. Returns None when no cell holds a
    number. ``matrix_config`` must match the saved keys (see
    ``matrix_config_can_split_keys``).
    """
    if not isinstance(values, dict):
        return None
    candidates = {
        key: raw for key, raw in values.items()
        if isinstance(key, str) and not key.startswith('_')
        and (not row_filter or row_filter in key)
        and _matrix_cell_has_number(raw)
    }
    total = 0.0
    found = False
    for _row, _column, number in _iter_matrix_data_cells(candidates, matrix_config, row_total_only=True):
        total += float(number)
        found = True
    return total if found else None


def _matrix_formula_by_row(values, matrix_config):
    """Per-row calculated-column numbers. Blank and error results are None."""
    from app.utils.forms.matrix_calculation import evaluate_matrix_row

    columns = (matrix_config or {}).get('columns') or []
    if not any(isinstance(col, dict) and col.get('type') == 'calculated' for col in columns):
        return {}
    row_ids = []
    seen = set()
    for key in values or {}:
        row_id, column_key = _parse_matrix_cell_key(key, matrix_config)
        if not row_id or column_key == MATRIX_ROW_TOTAL_COLUMN or row_id in seen:
            continue
        seen.add(row_id)
        row_ids.append(row_id)
    by_row = {}
    for row_id in row_ids:
        inputs = {}
        for col in columns:
            if isinstance(col, dict) and col.get('name') and col.get('type') != 'calculated':
                inputs[col['name']] = (values or {}).get(f"{row_id}_{col['name']}")
        results = evaluate_matrix_row(columns, inputs)
        by_row[row_id] = {
            name: (result.value if result.error is None else None)
            for name, result in results.items()
        }
    return by_row


def _matrix_formula_long_rows(values, matrix_config):
    from app.utils.forms.matrix_calculation import column_counts_toward_row_total, stored_calculation_value

    formula_by_row = _matrix_formula_by_row(values, matrix_config)
    columns = (matrix_config or {}).get('columns') or []
    rows = []
    for row_id, by_name in formula_by_row.items():
        for col in columns:
            if not isinstance(col, dict) or col.get('type') != 'calculated' or not col.get('name'):
                continue
            if stored_calculation_value(col, values, row_id) is not None:
                continue
            value = by_name.get(col['name'])
            if value is None:
                continue
            cell = {
                'row_entity_id': _coerce_matrix_entity_id(row_id),
                'column_key': col['name'],
                'value': value,
                'is_formula': True,
            }
            if column_counts_toward_row_total(col):
                cell['include_in_row_total'] = True
            label = _lookup_matrix_column_label(matrix_config, col['name'])
            if label:
                cell['column_label'] = label
            rows.append(cell)
    return rows, formula_by_row


def _effective_matrix_row_total(values, row_id, matrix_config, formula_by_row=None):
    from app.utils.forms.matrix_calculation import column_counts_toward_row_total, stored_calculation_value

    row_sum = sum(
        value for rid, _, value in _iter_matrix_data_cells(values, matrix_config, row_total_only=True)
        if rid == row_id
    )
    if formula_by_row is None:
        formula_by_row = _matrix_formula_by_row(values, matrix_config)
    for col in (matrix_config or {}).get('columns') or []:
        if not isinstance(col, dict) or col.get('type') != 'calculated':
            continue
        if not column_counts_toward_row_total(col):
            continue
        stored = stored_calculation_value(col, values, row_id)
        if stored is not None:
            row_sum += stored
            continue
        value = (formula_by_row.get(row_id) or {}).get(col.get('name'))
        if value is not None:
            row_sum += value
    if not _matrix_config_flag(matrix_config, 'row_total_manual_enabled', False):
        return row_sum
    manual = _stored_matrix_row_total_manual_scalar(
        (values or {}).get(_matrix_row_total_cell_key(row_id))
    )
    return manual if manual is not None else row_sum


def _compute_matrix_calculated_total_rows(values, matrix_config, formula_by_row=None):
    if not isinstance(values, dict) or not values:
        return []
    matrix_config = matrix_config or {}
    # Decoupled from show_row_totals/show_column_totals: a form author may want
    # totals visible to people filling in the form but excluded from API/export
    # output (e.g. to avoid integrators double-counting aggregates). Defaults to
    # True so existing matrices keep exposing totals via the API unchanged.
    if not _matrix_config_flag(matrix_config, 'include_calculated_totals_in_api', True):
        return []
    show_row_totals = _matrix_config_flag(matrix_config, 'show_row_totals', True)
    show_column_totals = _matrix_config_flag(matrix_config, 'show_column_totals', True)
    if not show_row_totals and not show_column_totals:
        return []
    from app.utils.forms.matrix_calculation import matrix_has_numeric_columns
    if not matrix_has_numeric_columns(matrix_config):
        # Only text/dropdown columns: there is nothing to add up.
        return []

    if formula_by_row is None:
        formula_by_row = _matrix_formula_by_row(values, matrix_config)
    data_cells = list(_iter_matrix_data_cells(values, matrix_config))
    row_ids = sorted(
        {row_id for row_id, _, _ in data_cells},
        key=lambda x: (0, int(x)) if str(x).lstrip('-').isdigit() else (1, str(x)),
    )
    column_defs = _matrix_column_defs(matrix_config)
    adjusts_row_total = any(
        isinstance(col, dict) and (
            col.get('type') == 'calculated' or col.get('include_in_row_total') is False
        )
        for col in (matrix_config.get('columns') or [])
    )
    totals = []

    if show_row_totals:
        for row_id in row_ids:
            totals.append({
                'row_entity_id': _coerce_matrix_entity_id(row_id),
                'column_key': MATRIX_ROW_TOTAL_COLUMN,
                'column_label': MATRIX_ROW_TOTAL_COLUMN,
                'value': _effective_matrix_row_total(values, row_id, matrix_config, formula_by_row),
                'is_calculated_total': True,
                'total_kind': 'row',
            })

    if show_column_totals and column_defs:
        for col in column_defs:
            if col.get('is_text'):
                continue
            if col.get('type') == 'calculated':
                from app.utils.forms.matrix_calculation import stored_calculation_value

                source = next(
                    (
                        item for item in (matrix_config.get('columns') or [])
                        if isinstance(item, dict) and item.get('name') == col['name']
                    ),
                    None,
                )
                col_sum = 0
                for row_id in formula_by_row:
                    stored = stored_calculation_value(source, values, row_id) if source else None
                    if stored is not None:
                        col_sum += stored
                    else:
                        col_sum += (formula_by_row.get(row_id) or {}).get(col['name']) or 0
            else:
                col_sum = sum(
                    value for _, column_key, value in data_cells
                    if column_key == col['name']
                )
            column_total = {
                'row_entity_id': None,
                'column_key': col['name'],
                'column_label': col['label'],
                'value': col_sum,
                'is_calculated_total': True,
                'total_kind': 'column',
            }
            header = _matrix_column_header_text(values, col['name'])
            if header:
                column_total['column_header'] = header
                code = _MATRIX_HEADER_CODE_RE.search(header)
                if code:
                    column_total['column_header_code'] = code.group(1).upper()
            totals.append(column_total)

    if show_row_totals and show_column_totals:
        if _matrix_config_flag(matrix_config, 'row_total_manual_enabled', False) or adjusts_row_total:
            grand_total = sum(
                _effective_matrix_row_total(values, row_id, matrix_config, formula_by_row)
                for row_id in row_ids
            )
        else:
            grand_total = sum(value for _, _, value in data_cells)
        totals.append({
            'row_entity_id': None,
            'column_key': MATRIX_ROW_TOTAL_COLUMN,
            'column_label': MATRIX_ROW_TOTAL_COLUMN,
            'value': grand_total,
            'is_calculated_total': True,
            'total_kind': 'grand',
        })

    return totals


_MATRIX_HEADER_CODE_RE = re.compile(r'\b(MDR[A-Z0-9]{2,})\b', re.IGNORECASE)


def _matrix_column_header_text(values, column_key):
    """Selected text of a selectable column header (``col_header|{column}``), if any."""
    raw = (values or {}).get(f'{MATRIX_HEADER_KEY_PREFIX}{column_key}')
    if isinstance(raw, dict):
        raw = raw.get('label') or raw.get('value')
    text = str(raw).strip() if raw is not None else ''
    return text or None


def _build_matrix_long_rows_from_values(values, matrix_config):
    from app.utils.forms.matrix_calculation import calculation_saves_value

    calculated_names = {
        col.get('name')
        for col in ((matrix_config or {}).get('columns') or [])
        if isinstance(col, dict) and col.get('type') == 'calculated' and col.get('name')
        and not calculation_saves_value(col)
    }
    user_row_labels = matrix_user_row_labels(values)
    rows = []
    for key, val in (values or {}).items():
        if _is_matrix_metadata_key(key):
            continue
        if _is_matrix_row_total_key(key) and _matrix_config_flag(matrix_config, 'show_row_totals', True):
            continue
        row_entity_raw, column_key = _parse_matrix_cell_key(key, matrix_config)
        if row_entity_raw is None or not column_key:
            continue
        if column_key == MATRIX_ROW_TOTAL_COLUMN or column_key in calculated_names:
            continue
        cell = {
            'row_entity_id': _coerce_matrix_entity_id(row_entity_raw),
            'column_key': column_key,
            'value': _resolve_matrix_cell(val),
        }
        column_label = _lookup_matrix_column_label(matrix_config, column_key)
        if column_label:
            cell['column_label'] = column_label
        header = _matrix_column_header_text(values, column_key)
        if header:
            cell['column_header'] = header
            code = _MATRIX_HEADER_CODE_RE.search(header)
            if code:
                cell['column_header_code'] = code.group(1).upper()
        _apply_matrix_user_row(cell, row_entity_raw, user_row_labels)
        rows.append(cell)
    formula_rows, formula_by_row = _matrix_formula_long_rows(values, matrix_config)
    for cell in formula_rows:
        _apply_matrix_user_row(cell, cell.get('row_entity_id'), user_row_labels)
    rows.extend(formula_rows)
    rows.extend(_compute_matrix_calculated_total_rows(values, matrix_config, formula_by_row))
    return rows


def _apply_matrix_user_row(cell, row_id, user_row_labels):
    """Mark a cell of a row added in the entry form: its typed label, entity type ``user``."""
    if not user_row_labels or row_id is None:
        return
    label = user_row_labels.get(str(row_id))
    if label is None:
        return
    cell['row_entity_type'] = MATRIX_USER_ROW_ENTITY_TYPE
    cell['row_entity_label'] = label


def parse_matrix_disagg_key(key):
    """Split a matrix cell key ``rowId_columnName`` into entity id and column key."""
    if not isinstance(key, str) or key.startswith('_'):
        return None, None
    idx = key.find('_')
    if idx < 0:
        return key, None
    return key[:idx], key[idx + 1:]


def _resolve_matrix_config_for_submission(matrix_config, submission_type, submission_id):
    """Resolve ``[variable]`` placeholders in matrix column codes for one assigned submission.

    Cell keys are saved under the resolved column code (``"2026 Planned"`` for
    ``"[assignment_period] Planned"``), so each submission has to be read with its own
    resolved config. Best effort: returns the config unchanged when nothing needs
    resolving or the submission cannot be resolved.
    """
    if submission_id is None or submission_type not in (None, 'assigned'):
        return matrix_config
    from app.services.forms.variable_resolution_service import VariableResolutionService
    if not VariableResolutionService.matrix_config_has_placeholders(matrix_config):
        return matrix_config
    try:
        from app.models import AssignmentEntityStatus
        aes = AssignmentEntityStatus.query.get(int(submission_id))
        return VariableResolutionService.resolve_matrix_config_for_assignment(matrix_config, aes) or matrix_config
    except Exception:
        return matrix_config


def build_matrix_cells_from_data_rows(data_rows, form_items_table=None, *, strip=False):
    """
    Flatten matrix disaggregation payloads into join-friendly rows.

    Each cell: form_data_id, form_item_id, row_entity_id, row_entity_type,
    join_dimension, column_key, value, source (+ submission context).

    When ``strip=True``, each row's matrix disaggregation fields are cleared
    in the same pass (equivalent to a separate ``strip_matrix_values_from_data_rows``
    call) so callers don't need to scan ``data_rows`` a second time just to
    remove the values that were just extracted into ``cells``.
    """
    form_items_index = {}
    for item in form_items_table or []:
        if isinstance(item, dict) and item.get('id') is not None:
            form_items_index[item['id']] = item

    cells = []
    for row in data_rows or []:
        if not isinstance(row, dict):
            continue
        form_item_id = row.get('form_item_id')
        join_meta = {}
        if form_item_id in form_items_index:
            join_meta = form_items_index[form_item_id].get('matrix_config') or {}

        base = {
            'form_data_id': row.get('id'),
            'form_item_id': form_item_id,
            'submission_type': row.get('submission_type'),
            'submission_id': row.get('submission_id'),
            'assigned_form_id': row.get('assigned_form_id'),
            'template_id': row.get('template_id'),
            'period_name': row.get('period_name'),
            'country_id': row.get('country_id'),
            'row_entity_type': join_meta.get('row_entity_type'),
            'join_dimension': join_meta.get('join_dimension'),
        }

        for source, field in (
            ('reported', 'disaggregation_data'),
            ('prefilled', 'prefilled_disaggregation_data'),
            ('imputed', 'imputed_disaggregation_data'),
        ):
            disagg = row.get(field)
            if not disagg or disagg.get('mode') != 'matrix':
                continue
            values = disagg.get('values') or {}
            if not isinstance(values, dict):
                continue
            cell_config = _resolve_matrix_config_for_submission(
                join_meta, row.get('submission_type'), row.get('submission_id')
            )
            for cell in _build_matrix_long_rows_from_values(values, cell_config):
                cells.append({
                    **base,
                    'row_entity_id': cell.get('row_entity_id'),
                    'column_key': cell.get('column_key'),
                    'value': cell.get('value'),
                    'source': source,
                    **({
                        k: cell[k]
                        for k in (
                            'is_calculated_total', 'total_kind', 'is_formula',
                            'column_header', 'column_header_code',
                            'row_entity_type', 'row_entity_label',
                        )
                        if k in cell
                    }),
                })
            if strip and values:
                row[field] = {
                    'mode': 'matrix',
                    'values': {},
                    'matrix_cells': True,
                }
    return cells


_MATRIX_DISAGG_FIELDS = (
    'disaggregation_data',
    'prefilled_disaggregation_data',
    'imputed_disaggregation_data',
)


def strip_matrix_values_from_data_rows(data_rows):
    """
    Remove duplicated matrix cell payloads from data[] after matrix_cells[] is built.

    Leaves a lightweight marker so consumers know values live in matrix_cells.
    """
    for row in data_rows or []:
        if not isinstance(row, dict):
            continue
        for field in _MATRIX_DISAGG_FIELDS:
            disagg = row.get(field)
            if not disagg or disagg.get('mode') != 'matrix':
                continue
            values = disagg.get('values')
            if not values:
                continue
            row[field] = {
                'mode': 'matrix',
                'values': {},
                'matrix_cells': True,
            }


def batch_countries_for_aes_list(aes_list):
    """Batch-resolve related Country objects for AssignmentEntityStatus rows.

    Returns a map keyed by ``(entity_type, entity_id)`` to avoid per-row
    ``AssignmentEntityStatus.country`` property lookups (EntityService N+1).
    """
    if not aes_list:
        return {}

    from app.models.core import Country
    from app.models.organization import NSBranch, NSSubBranch, NSLocalUnit
    from sqlalchemy.orm import joinedload

    result = {}

    country_ids = {
        aes.entity_id for aes in aes_list
        if aes.entity_type == 'country' and aes.entity_id
    }
    if country_ids:
        for country in Country.query.filter(Country.id.in_(country_ids)).all():
            result[('country', country.id)] = country

    branch_ids = {
        aes.entity_id for aes in aes_list
        if aes.entity_type == 'ns_branch' and aes.entity_id
    }
    if branch_ids:
        for branch in (
            NSBranch.query.options(joinedload(NSBranch.country))
            .filter(NSBranch.id.in_(branch_ids))
            .all()
        ):
            if branch.country:
                result[('ns_branch', branch.id)] = branch.country

    subbranch_ids = {
        aes.entity_id for aes in aes_list
        if aes.entity_type == 'ns_subbranch' and aes.entity_id
    }
    if subbranch_ids:
        for subbranch in (
            NSSubBranch.query.options(joinedload(NSSubBranch.branch).joinedload(NSBranch.country))
            .filter(NSSubBranch.id.in_(subbranch_ids))
            .all()
        ):
            parent_country = subbranch.branch.country if subbranch.branch else None
            if parent_country:
                result[('ns_subbranch', subbranch.id)] = parent_country

    localunit_ids = {
        aes.entity_id for aes in aes_list
        if aes.entity_type == 'ns_localunit' and aes.entity_id
    }
    if localunit_ids:
        for local_unit in (
            NSLocalUnit.query.options(joinedload(NSLocalUnit.branch).joinedload(NSBranch.country))
            .filter(NSLocalUnit.id.in_(localunit_ids))
            .all()
        ):
            parent_country = local_unit.branch.country if local_unit.branch else None
            if parent_country:
                result[('ns_localunit', local_unit.id)] = parent_country

    return result


def _country_for_aes(aes, aes_countries=None):
    """Resolve Country for an AES row without hitting the ``.country`` property when possible."""
    if not aes:
        return None
    if aes_countries is not None:
        return aes_countries.get((aes.entity_type, aes.entity_id))
    if aes.entity_type == 'country':
        from app.models.core import Country
        return Country.query.get(aes.entity_id)
    if hasattr(aes, 'country'):
        return aes.country
    return None


_ASSIGNMENT_YEAR_TOKEN = '[assignment_year]'


def form_items_need_assignment_year_resolution(form_items_table) -> bool:
    """Cheap in-memory check for whether any label / matrix column carries ``[assignment_year]``.

    Used to skip the extra DB lookup (see ``_resolve_single_assignment_year`` in
    ``app.routes.api.data``) on the overwhelmingly common case where no field uses
    the placeholder at all.
    """
    for item in form_items_table or []:
        if not isinstance(item, dict):
            continue
        if _ASSIGNMENT_YEAR_TOKEN in (item.get('label') or ''):
            return True
        matrix_config = item.get('matrix_config')
        if not isinstance(matrix_config, dict):
            continue
        for col in matrix_config.get('columns') or []:
            if not isinstance(col, dict):
                continue
            if _ASSIGNMENT_YEAR_TOKEN in (col.get('label') or ''):
                return True
            translations = col.get('name_translations')
            if isinstance(translations, dict) and any(
                _ASSIGNMENT_YEAR_TOKEN in (v or '') for v in translations.values()
            ):
                return True
    return False


def _substitute_assignment_year(text, assignment_year):
    if not isinstance(text, str) or _ASSIGNMENT_YEAR_TOKEN not in text:
        return text
    return text.replace(_ASSIGNMENT_YEAR_TOKEN, str(assignment_year))


def resolve_assignment_year_placeholders(form_items_table, assignment_year):
    """
    Substitute ``[assignment_year]`` in form item labels and matrix column display text.

    Best-effort and in place: only called once the caller (``get_all_data``) has
    determined the request is scoped to a single assignment, so the year is
    unambiguous. Deliberately leaves the ``name``/join-key fields untouched — those
    are matched against persisted disagg_data keys and substituting them could break
    that matching for legacy rows saved under the raw (un-substituted) key.
    """
    if not assignment_year or not form_items_table:
        return form_items_table
    for item in form_items_table:
        if not isinstance(item, dict):
            continue
        if item.get('label'):
            item['label'] = _substitute_assignment_year(item['label'], assignment_year)
        matrix_config = item.get('matrix_config')
        if not isinstance(matrix_config, dict):
            continue
        for col in matrix_config.get('columns') or []:
            if not isinstance(col, dict):
                continue
            if col.get('label'):
                col['label'] = _substitute_assignment_year(col['label'], assignment_year)
            translations = col.get('name_translations')
            if isinstance(translations, dict):
                for lang, val in list(translations.items()):
                    translations[lang] = _substitute_assignment_year(val, assignment_year)
    return form_items_table


def format_form_item_info(form_item, section=None, template=None, assignment=None, public_assignment=None):
    """Helper function to format comprehensive form item information, including section, template, and assignment info."""
    if not form_item:
        return None

    # Section info
    section_info = None
    if section:
        section_info = {
            'id': section.id,
            'name': getattr(section, 'name', None),
            'order': getattr(section, 'order', None),
            'section_type': getattr(section, 'section_type', None)
        }
    # Template info
    template_info = None
    if template:
        template_info = {
            'id': template.id,
            'name': getattr(template, 'name', None),
            'description': getattr(template, 'description', None)
        }
    # Assignment info
    assignment_info = None
    if assignment:
        assignment_info = {
            'id': assignment.id,
            'period_name': getattr(assignment, 'period_name', None),
            'assigned_at': assignment.assigned_at.isoformat() if hasattr(assignment, 'assigned_at') and assignment.assigned_at else None
        }
    elif public_assignment:
        assignment_info = {
            'id': public_assignment.id,
            'period_name': getattr(public_assignment, 'period_name', None),
            'created_at': public_assignment.created_at.isoformat() if hasattr(public_assignment, 'created_at') and public_assignment.created_at else None
        }
    # Base form item information
    # NOTE on duplicate fields (canonical vs. deprecated alias — kept for backward
    # compatibility, do not remove without a major version bump):
    #   - 'type' is canonical; 'form_item_type' is a deprecated alias with the same value.
    #   - See serialize_*_data_item() below: '*_disaggregation_data' (normalized: {mode, values})
    #     is canonical; raw '*_disagg_data' (on-disk shape) is a deprecated alias.
    form_item_info = {
        'id': form_item.id,
        'stable_key': form_item.stable_key,
        'version_id': getattr(form_item, 'version_id', None),
        'archived': bool(getattr(form_item, 'archived', False)),
        'type': form_item.item_type,
        'label': form_item.label,
        'order': form_item.order,
        'display_order': form_item.display_order,
        'is_required': form_item.is_required,
        'form_item_type': form_item.item_type,  # deprecated alias of 'type', see NOTE above
        'layout_column_width': form_item.layout_column_width,
        'layout_break_after': form_item.layout_break_after,
        'section': section_info,
        'template': template_info,
        'assignment': assignment_info
    }
    # Add type-specific information
    if form_item.is_indicator:
        indicator_bank = form_item.indicator_bank
        form_item_info.update({
            'unit': form_item.unit,
            'is_sub_indicator': form_item.is_sub_item,
            'allowed_disaggregation_options': form_item.allowed_disaggregation_options,
            'validation_condition': form_item.validation_condition,
            'validation_message': get_localized_validation_message(form_item) or form_item.validation_message,
            'allow_data_not_available': form_item.allow_data_not_available,
            'allow_not_applicable': form_item.allow_not_applicable,
            'allow_disability_questions': form_item.allow_disability_questions,
            'bank_details': {
                'id': indicator_bank.id if indicator_bank else None,
                'name': get_localized_indicator_name(indicator_bank) if indicator_bank else None,
                'type': indicator_bank.type if indicator_bank else None,
                'unit': indicator_bank.unit if indicator_bank else None,
                'definition': indicator_bank.definition if indicator_bank else None,
                'sector': indicator_bank.sector if indicator_bank else None,
                'sub_sector': indicator_bank.sub_sector if indicator_bank else None,
                'emergency': indicator_bank.emergency if indicator_bank else None,
                'related_programs': indicator_bank.related_programs_list if indicator_bank else None,
                'archived': indicator_bank.archived if indicator_bank else None
            } if indicator_bank else None
        })
    elif form_item.is_question:
        form_item_info.update({
            'question_type': form_item.type,
            'definition': form_item.definition,
            'options': form_item.options,
            'lookup_list_id': form_item.lookup_list_id,
            'list_display_column': form_item.list_display_column,
            'list_filters': form_item.list_filters_json
        })
    elif form_item.is_document_field:
        form_item_info.update({
            'description': form_item.description
        })
    elif getattr(form_item, 'item_type', None) == 'matrix':
        raw_config = getattr(form_item, 'config', None) or {}
        matrix_config = raw_config.get('matrix_config') if isinstance(raw_config, dict) else {}
        join_meta = resolve_matrix_join_metadata(matrix_config if isinstance(matrix_config, dict) else {})
        if join_meta:
            form_item_info['matrix_config'] = join_meta
    return form_item_info


def format_indicator_details(form_item):
    """Helper function to format indicator details including bank information."""
    if not form_item or not form_item.is_indicator:
        return None

    indicator_bank = form_item.indicator_bank
    return {
        'id': form_item.id,
        'label': form_item.label,
        'type': form_item.type,
        'unit': form_item.unit,
        'order': form_item.order,
        'display_order': form_item.display_order,
        'is_sub_indicator': form_item.is_sub_item,
        'allowed_disaggregation_options': form_item.allowed_disaggregation_options,
        'bank_details': {
            'id': indicator_bank.id if indicator_bank else None,
            'name': get_localized_indicator_name(indicator_bank) if indicator_bank else None,
            'type': indicator_bank.type if indicator_bank else None,
            'unit': indicator_bank.unit if indicator_bank else None,
            'definition': indicator_bank.definition if indicator_bank else None,
            'sector': indicator_bank.sector if indicator_bank else None,
            'sub_sector': indicator_bank.sub_sector if indicator_bank else None,
            'emergency': indicator_bank.emergency if indicator_bank else None,
            'related_programs': indicator_bank.related_programs_list if indicator_bank else None,
            'archived': indicator_bank.archived if indicator_bank else None
        }
    }


def _resolve_matrix_cell(v: Any) -> Any:
    """
    Resolve a single matrix cell value to its effective scalar.

    Variable-column (lookup-enabled) cells are stored as scalars (submitted value).
    Legacy payloads may still use {"original": ..., "modified": ..., "isModified": bool};
    the effective submitted value is modified when present, else original.

    Because variable-column values are always submitted as strings from form
    inputs, the resolved value is coerced to int/float when it represents a
    valid number — consistent with how plain numeric matrix cells are stored.
    Thousands-separator commas are stripped before coercion.

    Plain scalars (int, float, bool, None) are returned unchanged.
    """
    if isinstance(v, dict) and ('modified' in v or 'original' in v):
        modified = v.get('modified')
        effective = modified if modified is not None else v.get('original')
    else:
        return v

    if not isinstance(effective, str):
        return effective

    stripped = effective.strip().replace(',', '')
    if not stripped:
        return effective  # preserve empty string as-is
    try:
        as_int = int(stripped)
        # Only return int if the string round-trips cleanly (avoids "1e3" → 1000)
        if str(as_int) == stripped:
            return as_int
    except ValueError:
        pass
    try:
        return float(stripped)
    except ValueError:
        pass
    return effective


_DISAGG_MODES_WITH_BREAKDOWN = frozenset({'sex', 'age', 'sex_age'})
_DISAGG_STRUCTURE_KEYS = frozenset({'total', 'total_direct', 'total_indirect', 'indirect', 'direct'})
_DISAGG_SUM_SKIP_KEYS = _DISAGG_STRUCTURE_KEYS | frozenset({'disability'})


def _coerce_disagg_numeric(value):
    """Return a numeric for disagg totals, or None when not summable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        stripped = value.strip().replace(',', '')
        if not stripped:
            return None
        try:
            return float(stripped)
        except ValueError:
            return None
    return None


def _sum_disagg_breakdown_cells(breakdown: dict) -> Optional[float]:
    """Sum numeric leaf cells in a sex/age/sex_age breakdown dict."""
    if not isinstance(breakdown, dict):
        return None
    total = 0.0
    found = False
    for key, val in breakdown.items():
        if key in _DISAGG_SUM_SKIP_KEYS or isinstance(val, dict):
            continue
        numeric = _coerce_disagg_numeric(val)
        if numeric is None:
            continue
        total += numeric
        found = True
    return total if found else None


def _format_disagg_total(total: float):
    if total == int(total):
        return int(total)
    return total


def _finalize_disagg_values(
    *,
    breakdown: dict,
    passthrough: dict,
    direct_total: Optional[float],
    indirect_total: float,
) -> dict:
    """Attach total / total_direct / total_indirect to a flat values map."""
    out = {}
    direct_numeric = direct_total if direct_total is not None else 0.0
    indirect_numeric = indirect_total or 0.0
    out['total'] = _format_disagg_total(direct_numeric + indirect_numeric)
    out['total_direct'] = _format_disagg_total(direct_numeric)
    out['total_indirect'] = _format_disagg_total(indirect_numeric)
    out.update(breakdown)
    out.update(passthrough)
    return out


def _flatten_disagg_values_for_api(mode, values: dict) -> dict:
    """
    Flatten stored disaggregation payloads for API output.

    On disk, indirect-reach indicators nest breakdown cells under ``values.direct``
    with ``values.indirect`` alongside. API consumers get one flat ``values`` map with
    ``total`` (direct + indirect), ``total_direct``, ``total_indirect``, and any
    breakdown cells.
    """
    if not isinstance(values, dict) or not values:
        return values

    mode_norm = str(mode or '').strip().lower()
    direct = values.get('direct')
    indirect_total = _coerce_disagg_numeric(values.get('indirect')) or 0.0
    passthrough = {
        k: v for k, v in values.items()
        if k not in _DISAGG_STRUCTURE_KEYS
    }

    if isinstance(direct, dict):
        breakdown = {k: v for k, v in direct.items() if k not in _DISAGG_SUM_SKIP_KEYS}
        direct_total = _sum_disagg_breakdown_cells(direct)
        return _finalize_disagg_values(
            breakdown=breakdown,
            passthrough=passthrough,
            direct_total=direct_total,
            indirect_total=indirect_total,
        )

    if 'direct' in values and not isinstance(direct, dict):
        direct_total = _coerce_disagg_numeric(direct)
        return _finalize_disagg_values(
            breakdown={},
            passthrough=passthrough,
            direct_total=direct_total,
            indirect_total=indirect_total,
        )

    if mode_norm in _DISAGG_MODES_WITH_BREAKDOWN:
        breakdown = {
            k: v for k, v in values.items()
            if k not in _DISAGG_STRUCTURE_KEYS and _coerce_disagg_numeric(v) is not None
        }
        passthrough = {
            k: v for k, v in values.items()
            if k not in breakdown and k not in _DISAGG_STRUCTURE_KEYS
        }
        direct_total = _sum_disagg_breakdown_cells(breakdown)
        return _finalize_disagg_values(
            breakdown=breakdown,
            passthrough=passthrough,
            direct_total=direct_total,
            indirect_total=indirect_total,
        )

    if mode_norm == 'total' or 'total' in values:
        direct_total = _coerce_disagg_numeric(values.get('total'))
        return _finalize_disagg_values(
            breakdown={},
            passthrough=passthrough,
            direct_total=direct_total,
            indirect_total=indirect_total,
        )

    return values


def _wrap_disagg_dict(dd):
    """
    Normalize a raw disagg_data dict for API output, returning None when empty.

    Handles three on-disk formats:
    - Standard disaggregation: {"mode": "sex|age|sex_age|total", "values": {...}}
      Nested ``values.direct`` / scalar ``values.direct`` buckets are flattened so
      breakdown cells share one ``values`` map with ``total``, ``total_direct``, and
      ``total_indirect``.
    - Matrix (flat): {"_table": "ns", "10_SP2": 4107000, ...}
      No "values" key present; wrapped as {"mode": "matrix", "values": {non-_ keys}}.
      Variable-column cells stored as {"original": ..., "modified": ..., "isModified": bool}
      are resolved to their effective scalar value (modified ?? original).
    - Plugin / arbitrary JSON: any other dict that lacks a "values" key.
      Wrapped as {"mode": null, "values": <whole dict>} so callers always get
      a consistent shape without silently dropping data.
    """
    if not dd or not isinstance(dd, dict):
        return None
    if 'values' in dd:
        values = dd['values']
        if not isinstance(values, dict):
            values = {}
        mode = dd.get('mode')
        values = _flatten_disagg_values_for_api(mode, values)
        return {
            'mode': mode,
            'values': values,
        }
    # Flat matrix or plugin format — no nested "values" key.
    # Strip internal reserved keys (prefixed with "_") and resolve variable-column cells.
    values = {
        k: _resolve_matrix_cell(v)
        for k, v in dd.items()
        if not (isinstance(k, str) and k.startswith('_'))
    }
    mode = 'matrix' if values else None
    return {'mode': mode, 'values': values}


def serialize_dynamic_section_context(context_row, assigned_form_ids=None):
    """Serialize a DynamicSectionContext row for API output."""
    if not context_row:
        return None
    if getattr(context_row, 'assignment_entity_status_id', None):
        submission_type = 'assigned'
        submission_id = context_row.assignment_entity_status_id
        parent_attr = 'assignment_entity_status'
    else:
        submission_type = 'public'
        submission_id = context_row.public_submission_id
        parent_attr = 'public_submission'
    lookup_key = None
    if submission_id is not None:
        try:
            lookup_key = (submission_type, int(submission_id))
        except (TypeError, ValueError):
            lookup_key = None
    if assigned_form_ids is not None and lookup_key in assigned_form_ids:
        assigned_form_id = assigned_form_ids[lookup_key]
    else:
        parent = getattr(context_row, parent_attr, None)
        assigned_form_id = (
            getattr(parent, 'assigned_form_id', None) if parent is not None else None
        )
    resolved_at = getattr(context_row, 'resolved_at', None)
    return {
        'id': context_row.id,
        'submission_type': submission_type,
        'submission_id': submission_id,
        'assigned_form_id': assigned_form_id,
        'section_id': context_row.section_id,
        'provider_id': context_row.provider_id,
        'slot': context_row.slot,
        'context_key': context_row.context_key,
        'label_snapshot': context_row.label_snapshot,
        'status': context_row.status,
        'resolved_at': resolved_at.isoformat() if resolved_at else None,
    }


def _section_stable_key(section):
    """Return stable_key for a FormSection ORM row or None."""
    if not section:
        return None
    return getattr(section, 'stable_key', None)


def build_dynamic_serialization_context(dynamic_orm_rows):
    """
    Batch-load section metadata and repeat-instance IDs for dynamic indicator rows.

    Returns a dict with ``section_by_id`` and ``repeat_instance_id_by_key`` where keys are
    ``(submission_type, submission_id, parent_section_id, instance_number)``.
    """
    from app.models.forms import FormSection, RepeatGroupInstance

    section_ids = {
        int(row.section_id)
        for row in (dynamic_orm_rows or [])
        if getattr(row, 'section_id', None) is not None
    }
    section_by_id = {}
    if section_ids:
        sections = FormSection.query.filter(FormSection.id.in_(section_ids)).all()
        section_by_id = {int(s.id): s for s in sections if s and s.id is not None}

    assigned_keys = set()
    public_keys = set()
    for row in dynamic_orm_rows or []:
        repeat_num = getattr(row, 'repeat_instance_number', None)
        if repeat_num is None:
            continue
        section = section_by_id.get(int(row.section_id)) if row.section_id else None
        parent_section_id = getattr(section, 'parent_section_id', None) if section else None
        if not parent_section_id:
            continue
        aes = getattr(row, 'assignment_entity_status', None)
        pub = getattr(row, 'public_submission', None)
        if aes and aes.id:
            assigned_keys.add((int(aes.id), int(parent_section_id), int(repeat_num)))
        elif pub and pub.id:
            public_keys.add((int(pub.id), int(parent_section_id), int(repeat_num)))

    repeat_instance_id_by_key = {}
    if assigned_keys:
        aes_ids = {k[0] for k in assigned_keys}
        parent_ids = {k[1] for k in assigned_keys}
        instance_numbers = {k[2] for k in assigned_keys}
        instances = RepeatGroupInstance.query.filter(
            RepeatGroupInstance.assignment_entity_status_id.in_(aes_ids),
            RepeatGroupInstance.section_id.in_(parent_ids),
            RepeatGroupInstance.instance_number.in_(instance_numbers),
        ).all()
        for inst in instances:
            if not inst or inst.id is None:
                continue
            key = (
                'assigned',
                int(inst.assignment_entity_status_id),
                int(inst.section_id),
                int(inst.instance_number),
            )
            repeat_instance_id_by_key[key] = int(inst.id)

    if public_keys:
        pub_ids = {k[0] for k in public_keys}
        parent_ids = {k[1] for k in public_keys}
        instance_numbers = {k[2] for k in public_keys}
        instances = RepeatGroupInstance.query.filter(
            RepeatGroupInstance.public_submission_id.in_(pub_ids),
            RepeatGroupInstance.section_id.in_(parent_ids),
            RepeatGroupInstance.instance_number.in_(instance_numbers),
        ).all()
        for inst in instances:
            if not inst or inst.id is None:
                continue
            key = (
                'public',
                int(inst.public_submission_id),
                int(inst.section_id),
                int(inst.instance_number),
            )
            repeat_instance_id_by_key[key] = int(inst.id)

    return {
        'section_by_id': section_by_id,
        'repeat_instance_id_by_key': repeat_instance_id_by_key,
    }


def resolve_dynamic_repeat_instance_id(row, dynamic_context=None):
    """Resolve repeat_instance_id for a DynamicIndicatorData row when repeat-scoped."""
    dynamic_context = dynamic_context or {}
    repeat_num = getattr(row, 'repeat_instance_number', None)
    if repeat_num is None:
        return None

    section = None
    if getattr(row, 'section', None) is not None:
        section = row.section
    else:
        section_by_id = dynamic_context.get('section_by_id') or {}
        section = section_by_id.get(int(row.section_id)) if row.section_id else None

    parent_section_id = getattr(section, 'parent_section_id', None) if section else None
    if not parent_section_id:
        return None

    aes = getattr(row, 'assignment_entity_status', None)
    pub = getattr(row, 'public_submission', None)
    key = None
    if aes and aes.id:
        key = ('assigned', int(aes.id), int(parent_section_id), int(repeat_num))
    elif pub and pub.id:
        key = ('public', int(pub.id), int(parent_section_id), int(repeat_num))
    if not key:
        return None
    return (dynamic_context.get('repeat_instance_id_by_key') or {}).get(key)


def fetch_dynamic_section_contexts(dynamic_orm_rows):
    """Load DynamicSectionContext rows for the submissions present in dynamic_orm_rows."""
    from app.models.forms import DynamicSectionContext

    aes_ids = set()
    pub_ids = set()
    section_ids = set()
    for row in dynamic_orm_rows or []:
        if getattr(row, 'section_id', None) is not None:
            section_ids.add(int(row.section_id))
        aes = getattr(row, 'assignment_entity_status', None)
        if aes and aes.id:
            aes_ids.add(int(aes.id))
        pub = getattr(row, 'public_submission', None)
        if pub and pub.id:
            pub_ids.add(int(pub.id))

    if not section_ids or (not aes_ids and not pub_ids):
        return []

    assigned_form_ids = {}
    if aes_ids:
        for aes_id, form_id in (
            db.session.query(
                AssignmentEntityStatus.id,
                AssignmentEntityStatus.assigned_form_id,
            )
            .filter(AssignmentEntityStatus.id.in_(list(aes_ids)))
            .all()
        ):
            if aes_id is not None:
                assigned_form_ids[('assigned', int(aes_id))] = form_id
    if pub_ids:
        for pub_id, form_id in (
            db.session.query(
                PublicSubmission.id,
                PublicSubmission.assigned_form_id,
            )
            .filter(PublicSubmission.id.in_(list(pub_ids)))
            .all()
        ):
            if pub_id is not None:
                assigned_form_ids[('public', int(pub_id))] = form_id

    contexts = []
    if aes_ids:
        rows = DynamicSectionContext.query.filter(
            DynamicSectionContext.assignment_entity_status_id.in_(aes_ids),
            DynamicSectionContext.section_id.in_(section_ids),
        ).all()
        contexts.extend(
            serialize_dynamic_section_context(r, assigned_form_ids) for r in rows if r
        )
    if pub_ids:
        rows = DynamicSectionContext.query.filter(
            DynamicSectionContext.public_submission_id.in_(pub_ids),
            DynamicSectionContext.section_id.in_(section_ids),
        ).all()
        contexts.extend(
            serialize_dynamic_section_context(r, assigned_form_ids) for r in rows if r
        )
    return contexts


def serialize_assigned_data_item(
    data_item,
    include_full_info=True,
    minimal_country_info=False,
    aes_countries=None,
):
    """Serialize an assigned FormData item."""
    status_info = data_item.assignment_entity_status
    assigned_form = status_info.assigned_form if status_info else None
    country = _country_for_aes(status_info, aes_countries)

    # Use inline formatting to avoid function call overhead
    data_not_avail = data_item.data_not_available
    not_applic = data_item.not_applicable

    if data_not_avail:
        value = None
        data_status = "data_not_available"
    elif not_applic:
        value = None
        data_status = "not_applicable"
    else:
        value = format_answer_value(data_item.value)
        data_status = "available"

    num_value = extract_numeric_value(value)
    _raw_imputed = getattr(data_item, 'imputed_value', None)
    imputed_val = format_answer_value(_raw_imputed) if _raw_imputed is not None else None
    _raw_prefilled = getattr(data_item, 'prefilled_value', None)
    prefilled_val = format_answer_value(_raw_prefilled) if _raw_prefilled is not None else None
    prefilled_disagg = getattr(data_item, 'prefilled_disagg_data', None)
    imputed_disagg = getattr(data_item, 'imputed_disagg_data', None)

    # Get template name efficiently (already eager loaded)
    template_name = None
    if assigned_form and assigned_form.template:
        template_name = assigned_form.template.name

    submitted_at_str = data_item.submitted_at.isoformat() if data_item.submitted_at is not None else None

    item_payload = {
        'id': data_item.id,
        'field_type': 'static',
        'data_type': 'static',
        'submission_type': 'assigned',
        'submission_id': status_info.id if status_info else None,
        'assigned_form_id': status_info.assigned_form_id if status_info else None,
        'template_id': assigned_form.template_id if assigned_form else None,
        'template_name': template_name,
        'form_item_id': data_item.form_item_id,
        'period_name': assigned_form.period_name if assigned_form else None,
        'iso2': country.iso2 if country else None,
        'iso3': country.iso3 if country else None,
        'value': value,
        'num_value': num_value,
        'prefilled_value': prefilled_val,
        'prefilled_disagg_data': prefilled_disagg,
        'imputed_value': imputed_val,
        'imputed_disagg_data': imputed_disagg,
        'disaggregation_data': _wrap_disagg_dict(getattr(data_item, 'disagg_data', None)),
        'prefilled_disaggregation_data': _wrap_disagg_dict(prefilled_disagg) if prefilled_disagg else None,
        'imputed_disaggregation_data': _wrap_disagg_dict(imputed_disagg) if imputed_disagg else None,
        'data_status': data_status,
        'data_not_available': data_not_avail,
        'not_applicable': not_applic,
        'date_collected': submitted_at_str,
        'submitted_at': submitted_at_str,
        'created_at': submitted_at_str,
        'updated_at': None,
        'start_date': None,
        'end_date': None
    }

    # Use minimal country info to avoid N+1 queries
    if minimal_country_info:
        item_payload['country_info'] = format_country_info_minimal(country)
    else:
        item_payload['country_info'] = format_country_info(country)

    if include_full_info:
        item_payload['form_item_info'] = format_form_item_info(
            data_item.form_item,
            section=data_item.form_item.form_section if data_item.form_item else None,
            template=assigned_form.template if assigned_form and assigned_form.template else None,
            assignment=assigned_form
        ) if data_item.form_item else None

    return apply_api_percentage_scale(
        item_payload,
        form_item=data_item.form_item,
    )


def serialize_public_data_item(data_item, include_full_info=True, minimal_country_info=False):
    """Serialize a public FormData item."""
    submission = data_item.public_submission
    public_assignment = submission.assigned_form if submission else None
    country = submission.country if submission else None

    # Use inline formatting to avoid function call overhead
    data_not_avail = data_item.data_not_available
    not_applic = data_item.not_applicable

    if data_not_avail:
        value = None
        data_status = "data_not_available"
    elif not_applic:
        value = None
        data_status = "not_applicable"
    else:
        value = format_answer_value(data_item.value)
        data_status = "available"

    num_value = extract_numeric_value(value)
    _raw_imputed = getattr(data_item, 'imputed_value', None)
    imputed_val = format_answer_value(_raw_imputed) if _raw_imputed is not None else None
    _raw_prefilled = getattr(data_item, 'prefilled_value', None)
    prefilled_val = format_answer_value(_raw_prefilled) if _raw_prefilled is not None else None
    prefilled_disagg = getattr(data_item, 'prefilled_disagg_data', None)
    imputed_disagg = getattr(data_item, 'imputed_disagg_data', None)

    # Get template name efficiently (already eager loaded)
    template_name = None
    if public_assignment and public_assignment.template:
        template_name = public_assignment.template.name

    submitted_at_str = (
        submission.submitted_at.isoformat()
        if submission and submission.submitted_at is not None else None
    )

    item_payload = {
        'id': data_item.id,
        'field_type': 'static',
        'data_type': 'static',
        'submission_type': 'public',
        'submission_id': submission.id if submission else None,
        'assigned_form_id': submission.assigned_form_id if submission else None,
        'assignment_id': public_assignment.id if public_assignment else None,
        'template_id': public_assignment.template_id if public_assignment else None,
        'template_name': template_name,
        'form_item_id': data_item.form_item_id,
        'period_name': public_assignment.period_name if public_assignment else None,
        'assignment_name': public_assignment.period_name if public_assignment else None,
        'iso2': country.iso2 if country else None,
        'iso3': country.iso3 if country else None,
        'value': value,
        'num_value': num_value,
        'prefilled_value': prefilled_val,
        'prefilled_disagg_data': prefilled_disagg,
        'imputed_value': imputed_val,
        'imputed_disagg_data': imputed_disagg,
        'disaggregation_data': _wrap_disagg_dict(getattr(data_item, 'disagg_data', None)),
        'prefilled_disaggregation_data': _wrap_disagg_dict(prefilled_disagg) if prefilled_disagg else None,
        'imputed_disaggregation_data': _wrap_disagg_dict(imputed_disagg) if imputed_disagg else None,
        'data_status': data_status,
        'data_not_available': data_not_avail,
        'not_applicable': not_applic,
        'date_collected': submitted_at_str,
        'submitted_at': submitted_at_str,
        'created_at': submitted_at_str,
        'updated_at': None,
        'start_date': None,
        'end_date': None
    }

    # Use minimal country info to avoid N+1 queries
    if minimal_country_info:
        item_payload['country_info'] = format_country_info_minimal(country)
    else:
        item_payload['country_info'] = format_country_info(country)

    if include_full_info:
        item_payload['form_item_info'] = format_form_item_info(
            data_item.form_item,
            section=data_item.form_item.form_section if data_item.form_item else None,
            template=public_assignment.template if public_assignment and public_assignment.template else None,
            public_assignment=public_assignment
        ) if data_item.form_item else None

    return apply_api_percentage_scale(
        item_payload,
        form_item=data_item.form_item,
    )


def serialize_dynamic_data_item(
    data_item,
    minimal_country_info=False,
    aes_countries=None,
    dynamic_context=None,
):
    """
    Serialize a DynamicIndicatorData row for API output.

    Shape differences from regular FormData rows:
    - ``field_type`` is ``dynamic`` or ``repeat_dynamic`` (when repeat-scoped)
    - ``form_item_id`` is always ``None`` (no FormItem; indicator referenced via ``indicator_bank_id``)
    - Adds ``section_id``, ``section_stable_key``, ``indicator_bank_id``, ``custom_label``
    - Repeat-scoped rows add ``repeat_instance_number`` and ``repeat_instance_id``
    """
    aes = data_item.assignment_entity_status
    pub = data_item.public_submission

    if aes is not None:
        submission_type = 'assigned'
        submission_id = aes.id
        assigned_form = aes.assigned_form
        assigned_form_id = aes.assigned_form_id
        template_id = assigned_form.template_id if assigned_form else None
        period_name = assigned_form.period_name if assigned_form else None
        country_id = aes.entity_id if aes.entity_type == 'country' else None
        country = _country_for_aes(aes, aes_countries)
    else:
        submission_type = 'public'
        submission_id = pub.id if pub else None
        assigned_form = pub.assigned_form if pub else None
        assigned_form_id = pub.assigned_form_id if pub else None
        template_id = assigned_form.template_id if assigned_form else None
        period_name = assigned_form.period_name if assigned_form else None
        country_id = pub.country_id if pub else None
        country = pub.country if pub and hasattr(pub, 'country') else None

    data_not_avail = data_item.data_not_available
    not_applic = data_item.not_applicable

    if data_not_avail:
        value = None
        data_status = "data_not_available"
    elif not_applic:
        value = None
        data_status = "not_applicable"
    else:
        value = format_answer_value(data_item.value)
        data_status = "available"

    num_value = extract_numeric_value(value)
    submitted_at = data_item.submitted_at.isoformat() if data_item.submitted_at else None
    repeat_instance_number = getattr(data_item, 'repeat_instance_number', None)
    section = getattr(data_item, 'section', None)
    if section is None and dynamic_context:
        section = (dynamic_context.get('section_by_id') or {}).get(
            int(data_item.section_id)
        ) if data_item.section_id else None
    section_stable_key = _section_stable_key(section)
    repeat_instance_id = resolve_dynamic_repeat_instance_id(data_item, dynamic_context)
    field_type = 'repeat_dynamic' if repeat_instance_number is not None else 'dynamic'
    prefilled_disagg = getattr(data_item, 'prefilled_disagg_data', None)
    imputed_disagg = getattr(data_item, 'imputed_disagg_data', None)

    payload = {
        'id': data_item.id,
        'field_type': field_type,
        'data_type': 'dynamic',
        'submission_type': submission_type,
        'submission_id': submission_id,
        'assigned_form_id': assigned_form_id,
        'template_id': template_id,
        'period_name': period_name,
        'country_id': country_id,
        'iso2': country.iso2 if country else None,
        'iso3': country.iso3 if country else None,
        'section_id': data_item.section_id,
        'section_stable_key': section_stable_key,
        'indicator_bank_id': data_item.indicator_bank_id,
        'custom_label': data_item.custom_label,
        'form_item_id': None,
        'form_item_stable_key': None,
        'repeat_instance_number': repeat_instance_number,
        'repeat_instance_id': repeat_instance_id,
        'value': value,
        'num_value': num_value,
        'data_status': data_status,
        'data_not_available': data_not_avail,
        'not_applicable': not_applic,
        'prefilled_value': getattr(data_item, 'prefilled_value', None),
        'imputed_value': getattr(data_item, 'imputed_value', None),
        'prefilled_disagg_data': prefilled_disagg,
        'imputed_disagg_data': imputed_disagg,
        'disaggregation_data': _wrap_disagg_dict(getattr(data_item, 'disagg_data', None)),
        'prefilled_disaggregation_data': _wrap_disagg_dict(prefilled_disagg) if prefilled_disagg else None,
        'imputed_disaggregation_data': _wrap_disagg_dict(imputed_disagg) if imputed_disagg else None,
        'date_collected': submitted_at,
        'submitted_at': submitted_at,
        'created_at': submitted_at,
    }

    if minimal_country_info:
        payload['country_info'] = format_country_info_minimal(country)
    else:
        payload['country_info'] = format_country_info(country)

    return apply_api_percentage_scale(
        payload,
        indicator_bank=getattr(data_item, 'indicator_bank', None),
    )


def serialize_repeat_data_item(
    data_item,
    minimal_country_info=False,
    aes_countries=None,
):
    """
    Serialize a RepeatGroupData row for API output.

    Shape differences from regular FormData rows:
    - ``data_type`` is always ``"repeat"``
    - Adds ``repeat_instance_id``, ``section_id``, ``instance_number``, ``instance_label``
    - ``form_item_id`` is present (same semantics as regular FormData)
    """
    instance = data_item.repeat_instance
    aes = instance.assignment_entity_status if instance else None
    pub = instance.public_submission if instance else None

    if aes is not None:
        submission_type = 'assigned'
        submission_id = aes.id
        assigned_form = aes.assigned_form
        assigned_form_id = aes.assigned_form_id
        template_id = assigned_form.template_id if assigned_form else None
        period_name = assigned_form.period_name if assigned_form else None
        country_id = aes.entity_id if aes.entity_type == 'country' else None
        country = _country_for_aes(aes, aes_countries)
    else:
        submission_type = 'public'
        submission_id = pub.id if pub else None
        assigned_form = pub.assigned_form if pub else None
        assigned_form_id = pub.assigned_form_id if pub else None
        template_id = assigned_form.template_id if assigned_form else None
        period_name = assigned_form.period_name if assigned_form else None
        country_id = pub.country_id if pub else None
        country = pub.country if pub and hasattr(pub, 'country') else None

    data_not_avail = data_item.data_not_available
    not_applic = data_item.not_applicable

    if data_not_avail:
        value = None
        data_status = "data_not_available"
    elif not_applic:
        value = None
        data_status = "not_applicable"
    else:
        value = format_answer_value(data_item.value)
        data_status = "available"

    num_value = extract_numeric_value(value)
    submitted_at = data_item.submitted_at.isoformat() if data_item.submitted_at else None
    section = getattr(instance, 'section', None) if instance else None
    form_item = getattr(data_item, 'form_item', None)
    prefilled_disagg = getattr(data_item, 'prefilled_disagg_data', None)
    imputed_disagg = getattr(data_item, 'imputed_disagg_data', None)

    payload = {
        'id': data_item.id,
        'field_type': 'repeat_static',
        'data_type': 'repeat',
        'submission_type': submission_type,
        'submission_id': submission_id,
        'assigned_form_id': assigned_form_id,
        'template_id': template_id,
        'period_name': period_name,
        'country_id': country_id,
        'iso2': country.iso2 if country else None,
        'iso3': country.iso3 if country else None,
        'section_id': instance.section_id if instance else None,
        'section_stable_key': _section_stable_key(section),
        'form_item_id': data_item.form_item_id,
        'form_item_stable_key': getattr(form_item, 'stable_key', None) if form_item else None,
        'repeat_instance_id': data_item.repeat_instance_id,
        'instance_number': instance.instance_number if instance else None,
        'instance_label': instance.instance_label if instance else None,
        'value': value,
        'num_value': num_value,
        'data_status': data_status,
        'data_not_available': data_not_avail,
        'not_applicable': not_applic,
        'prefilled_value': getattr(data_item, 'prefilled_value', None),
        'imputed_value': getattr(data_item, 'imputed_value', None),
        'prefilled_disagg_data': prefilled_disagg,
        'imputed_disagg_data': imputed_disagg,
        'disaggregation_data': _wrap_disagg_dict(getattr(data_item, 'disagg_data', None)),
        'prefilled_disaggregation_data': _wrap_disagg_dict(prefilled_disagg) if prefilled_disagg else None,
        'imputed_disaggregation_data': _wrap_disagg_dict(imputed_disagg) if imputed_disagg else None,
        'date_collected': submitted_at,
        'submitted_at': submitted_at,
        'created_at': submitted_at,
    }

    if minimal_country_info:
        payload['country_info'] = format_country_info_minimal(country)
    else:
        payload['country_info'] = format_country_info(country)

    return apply_api_percentage_scale(
        payload,
        form_item=form_item,
    )


# ---------------------------------------------------------------------------
# Star-schema dimensional tables (GET /api/v1/data/tables?layout=star)
# ---------------------------------------------------------------------------

STAR_SCHEMA_VERSION = '1.2'
STAR_SCHEMA_GRAIN = (
    'one row per submission field value (static, dynamic, repeat); matrix cells are a long '
    'array on disaggregation_data (raw values plus calculated row/column/grand totals, '
    'flagged via is_calculated_total/total_kind) and mirrored in bridge_disagg_values'
)


def format_dim_template(template):
    """Dimension row for form templates referenced by fact rows."""
    if not template:
        return None
    description = None
    if getattr(template, 'published_version', None):
        description = template.published_version.description
    else:
        first_version = template.versions.order_by('created_at').first() if hasattr(template, 'versions') else None
        if first_version:
            description = first_version.description
    return {
        'id': template.id,
        'name': template.name,
        'description': description,
        'published_version_id': getattr(template, 'published_version_id', None),
    }


def format_dim_period(assigned_form):
    """Dimension row for reporting periods (natural key: period_name + template_id)."""
    if not assigned_form:
        return None
    period_type = None
    reporting_period = getattr(assigned_form, 'reporting_period', None)
    if reporting_period is not None:
        period_type = getattr(reporting_period, 'period_type', None)
    return {
        'period_name': assigned_form.period_name,
        'period_id': assigned_form.period_id,
        'period_type': period_type,
        'period_start': (
            assigned_form.period_start.isoformat()
            if getattr(assigned_form, 'period_start', None) else None
        ),
        'period_end': (
            assigned_form.period_end.isoformat()
            if getattr(assigned_form, 'period_end', None) else None
        ),
        'template_id': assigned_form.template_id,
    }


def _later_timestamp(current, candidate):
    """Return the later of two timestamps, ignoring values that are not datetimes.

    Naive values are stored UTC. Aware values are converted to UTC before the
    comparison, so a Zurich wall clock is not treated as later than the same
    instant stored without a timezone.
    """
    if not isinstance(candidate, datetime):
        return current
    if current is None:
        return candidate
    from app.utils.common.datetime_helpers import ensure_utc

    candidate_utc = ensure_utc(candidate)
    current_utc = ensure_utc(current)
    if candidate_utc is None:
        return current
    if current_utc is None or candidate_utc > current_utc:
        return candidate
    return current


def _workflow_last_modified(aes):
    """Latest workflow timestamp stored on the assignment itself."""
    latest = None
    for attr in ('status_timestamp', 'submitted_at', 'sent_for_review_at', 'published_at'):
        latest = _later_timestamp(latest, getattr(aes, attr, None))
    return latest


def assignment_data_last_modified_map(aes_ids) -> dict:
    """
    Latest saved-answer or page-workflow timestamp per AssignmentEntityStatus id.

    Covers static form data, dynamic indicators, repeat-group fields, and
    per-page status changes that do not rewrite the assignment row.
    """
    ids = []
    for aes_id in aes_ids or []:
        try:
            ids.append(int(aes_id))
        except (TypeError, ValueError):
            continue
    if not ids:
        return {}

    latest = {}

    def _absorb(rows, *ts_indexes):
        for row in rows:
            aes_id = row[0]
            if aes_id is None:
                continue
            key = int(aes_id)
            stamp = latest.get(key)
            for index in ts_indexes:
                stamp = _later_timestamp(stamp, row[index])
            if stamp is not None:
                latest[key] = stamp

    for offset in range(0, len(ids), SQL_IN_BATCH_SIZE):
        batch = ids[offset:offset + SQL_IN_BATCH_SIZE]
        _absorb(
            db.session.query(
                FormData.assignment_entity_status_id,
                func.max(FormData.submitted_at),
            )
            .filter(FormData.assignment_entity_status_id.in_(batch))
            .group_by(FormData.assignment_entity_status_id)
            .all(),
            1,
        )
        _absorb(
            db.session.query(
                DynamicIndicatorData.assignment_entity_status_id,
                func.max(DynamicIndicatorData.submitted_at),
            )
            .filter(DynamicIndicatorData.assignment_entity_status_id.in_(batch))
            .group_by(DynamicIndicatorData.assignment_entity_status_id)
            .all(),
            1,
        )
        _absorb(
            db.session.query(
                RepeatGroupInstance.assignment_entity_status_id,
                func.max(RepeatGroupData.submitted_at),
            )
            .join(
                RepeatGroupData,
                RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id,
            )
            .filter(RepeatGroupInstance.assignment_entity_status_id.in_(batch))
            .group_by(RepeatGroupInstance.assignment_entity_status_id)
            .all(),
            1,
        )
        _absorb(
            db.session.query(
                AssignmentPageStatus.assignment_entity_status_id,
                func.max(AssignmentPageStatus.status_timestamp),
                func.max(AssignmentPageStatus.submitted_at),
            )
            .filter(AssignmentPageStatus.assignment_entity_status_id.in_(batch))
            .group_by(AssignmentPageStatus.assignment_entity_status_id)
            .all(),
            1,
            2,
        )
    return latest


def format_dim_submission_assigned(aes, last_modified_at=None):
    """Dimension row for assigned submissions (AssignmentEntityStatus)."""
    if not aes:
        return None
    from app.services.projects.service import assignment_display_status

    status_val = assignment_display_status(aes)
    modified = (
        last_modified_at
        if isinstance(last_modified_at, datetime)
        else _workflow_last_modified(aes)
    )
    return {
        'id': aes.id,
        'type': 'assigned',
        'status': status_val,
        'entity_type': aes.entity_type,
        'entity_id': aes.entity_id,
        'submitted_at': aes.submitted_at.isoformat() if aes.submitted_at else None,
        'due_date': aes.due_date.isoformat() if aes.due_date else None,
        'assigned_form_id': aes.assigned_form_id,
        'last_modified_at': modified.isoformat() if isinstance(modified, datetime) else None,
    }


def format_assignment_statuses(aes_rows):
    """Serialize assignment rows, including the latest data or workflow change."""
    rows = [aes for aes in (aes_rows or []) if aes]
    if not rows:
        return []
    data_latest = assignment_data_last_modified_map(aes.id for aes in rows)
    formatted = []
    for aes in rows:
        try:
            aes_key = int(aes.id)
        except (TypeError, ValueError):
            aes_key = None
        latest = _later_timestamp(
            _workflow_last_modified(aes),
            data_latest.get(aes_key) if aes_key is not None else None,
        )
        row = format_dim_submission_assigned(aes, last_modified_at=latest)
        if row:
            formatted.append(row)
    return formatted


def format_dim_submission_public(public_submission):
    """Dimension row for public submissions."""
    if not public_submission:
        return None
    status_val = (
        public_submission.status.value
        if hasattr(public_submission.status, 'value') else public_submission.status
    )
    return {
        'id': public_submission.id,
        'type': 'public',
        'status': status_val,
        'country_id': public_submission.country_id,
        'submitted_at': (
            public_submission.submitted_at.isoformat()
            if public_submission.submitted_at else None
        ),
        'submitter_name': public_submission.submitter_name,
        'assigned_form_id': public_submission.assigned_form_id,
    }


def format_fact_submission_value_row(flat_row):
    """Map a flat fact row (static, dynamic, or repeat) to a star-schema fact row.

    ``matrix`` is always ``None`` here by design: matrix cell values are not
    broken out into separate fact rows in the star layout. Instead they are
    carried as a long array directly on this row's ``disaggregation_data``
    (see ``format_matrix_disagg_as_long_rows`` / ``_apply_star_schema_disagg_format``)
    and mirrored in ``bridge_disagg_values`` for BI tools that prefer a
    dedicated bridge table. The field is kept (rather than omitted) purely for
    a stable, predictable row shape across ``field_type`` values.
    """
    if not flat_row:
        return None
    return {
        'id': flat_row.get('id'),
        'field_type': flat_row.get('field_type'),
        'data_type': flat_row.get('data_type'),
        'form_item_id': flat_row.get('form_item_id'),
        'form_item_label': None,
        'indicator_bank_id': flat_row.get('indicator_bank_id'),
        'country_id': flat_row.get('country_id'),
        'template_id': flat_row.get('template_id'),
        'period_name': flat_row.get('period_name'),
        'submission_id': flat_row.get('submission_id'),
        'submission_type': flat_row.get('submission_type'),
        'assigned_form_id': flat_row.get('assigned_form_id'),
        'section_id': flat_row.get('section_id'),
        'section_stable_key': flat_row.get('section_stable_key'),
        'repeat_instance_id': flat_row.get('repeat_instance_id'),
        'repeat_instance_number': flat_row.get('repeat_instance_number'),
        'matrix': None,
        'value': flat_row.get('value'),
        'num_value': flat_row.get('num_value'),
        'disaggregation_data': flat_row.get('disaggregation_data'),
        'prefilled_disaggregation_data': flat_row.get('prefilled_disaggregation_data'),
        'imputed_disaggregation_data': flat_row.get('imputed_disaggregation_data'),
        'data_status': flat_row.get('data_status'),
        'submitted_at': flat_row.get('submitted_at'),
        'is_missing': flat_row.get('is_missing', False),
    }


format_fact_form_value_row = format_fact_submission_value_row


def format_matrix_disagg_as_long_rows(
    disagg, *, form_item_id=None, form_items_index=None,
    submission_type=None, submission_id=None,
):
    """
    Convert wide matrix disaggregation payloads to a Power Query-friendly long array.

    Input: ``{"mode": "matrix", "values": {"42_SP2": 1000, ...}}`` (or empty marker).
    Output: ``[{"row_entity_id": 42, "column_key": "SP2", "value": 1000, ...}, ...]``.

    Non-matrix payloads (sex/age/total/plugin JSON) are returned unchanged.
    """
    if disagg is None:
        return None
    if not isinstance(disagg, dict):
        return disagg
    if disagg.get('matrix_cells'):
        return []
    if disagg.get('mode') != 'matrix':
        return disagg
    values = disagg.get('values')
    if not isinstance(values, dict) or not values:
        return []
    form_item = (form_items_index or {}).get(form_item_id) or {}
    matrix_config = _resolve_matrix_config_for_submission(
        form_item.get('matrix_config') or {}, submission_type, submission_id
    )
    return _build_matrix_long_rows_from_values(values, matrix_config)


def _apply_star_schema_disagg_format(fact_row, *, form_items_index=None):
    """Normalize disaggregation payloads on a star-schema fact row."""
    if not fact_row:
        return fact_row
    form_item_id = fact_row.get('form_item_id')
    for field in _MATRIX_DISAGG_FIELDS:
        fact_row[field] = format_matrix_disagg_as_long_rows(
            fact_row.get(field),
            form_item_id=form_item_id,
            form_items_index=form_items_index,
            submission_type=fact_row.get('submission_type'),
            submission_id=fact_row.get('submission_id'),
        )
    return fact_row


def format_bridge_disagg_rows(
    form_data_id,
    disagg_payload,
    source='reported',
    *,
    form_item_id=None,
    form_items_index=None,
    assigned_form_id=None,
    submission_type=None,
    submission_id=None,
):
    """
    Flatten a normalized disaggregation payload into bridge rows.

    Matrix-mode payloads (``mode: "matrix"``) are expanded the same way as
    ``fact_form_values[].disaggregation_data`` in the star layout and
    ``matrix_cells[]`` in the flat layout: parsed ``row_entity_id`` /
    ``column_key`` / resolved ``column_label``, including calculated
    row/column/grand totals flagged via ``is_calculated_total`` / ``total_kind``.
    This keeps ``bridge_disagg_values`` a complete, consistent mirror of
    ``disaggregation_data`` instead of a partial view keyed by an unparsed
    composite string (e.g. ``"IFRC Secretariat_ns_fun"``).

    Other modes (sex/age/total/plugin) keep the original generic
    ``form_data_id, source, mode, key, value`` shape.
    """
    if not disagg_payload or not isinstance(disagg_payload, dict):
        return []
    mode = disagg_payload.get('mode')
    values = disagg_payload.get('values')
    if not isinstance(values, dict) or not values:
        return []

    if mode == 'matrix':
        form_item = (form_items_index or {}).get(form_item_id) or {}
        matrix_config = _resolve_matrix_config_for_submission(
            form_item.get('matrix_config') or {}, submission_type, submission_id
        )
        rows = []
        for cell in _build_matrix_long_rows_from_values(values, matrix_config):
            rows.append({
                'form_data_id': form_data_id,
                'assigned_form_id': assigned_form_id,
                'source': source,
                'mode': mode,
                'row_entity_id': cell.get('row_entity_id'),
                'column_key': cell.get('column_key'),
                'column_label': cell.get('column_label'),
                'value': cell.get('value'),
                **({
                    k: cell[k]
                    for k in ('is_calculated_total', 'total_kind', 'is_formula', 'column_header', 'column_header_code')
                    if k in cell
                }),
            })
        return rows

    rows = []
    for key, val in values.items():
        if key is None or (isinstance(key, str) and key.startswith('_')):
            continue
        rows.append({
            'form_data_id': form_data_id,
            'assigned_form_id': assigned_form_id,
            'source': source,
            'mode': mode,
            'key': str(key),
            'value': val,
        })
    return rows


def build_bridge_disagg_from_flat_rows(data_rows, *, form_items_index=None):
    """Build bridge_disagg_values from flat /data/tables rows."""
    bridge = []
    for row in data_rows or []:
        if not isinstance(row, dict):
            continue
        form_data_id = row.get('id')
        if form_data_id is None:
            continue
        form_item_id = row.get('form_item_id')
        for source, field in (
            ('reported', 'disaggregation_data'),
            ('prefilled', 'prefilled_disaggregation_data'),
            ('imputed', 'imputed_disaggregation_data'),
        ):
            bridge.extend(
                format_bridge_disagg_rows(
                    form_data_id, row.get(field), source=source,
                    form_item_id=form_item_id, form_items_index=form_items_index,
                    assigned_form_id=row.get('assigned_form_id'),
                    submission_type=row.get('submission_type'),
                    submission_id=row.get('submission_id'),
                )
            )
    return bridge


def filter_calculated_totals(rows):
    """
    Drop matrix rows/cells flagged ``is_calculated_total`` (row/column/grand totals),
    keeping only raw reported/prefilled/imputed cells.

    Used for ``matrix_cells[]`` (flat layout) and ``bridge_disagg_values[]`` (star
    layout) when a caller passes ``include_calculated_totals=false`` — e.g. because
    they sum ``value`` themselves and want to avoid double- (or quadruple-) counting
    totals that are already computable from the raw cells. Rows without an
    ``is_calculated_total`` key (non-matrix rows) always pass through unchanged.
    """
    return [
        row for row in (rows or [])
        if not (isinstance(row, dict) and row.get('is_calculated_total'))
    ]


def strip_calculated_totals_from_fact_rows(fact_rows):
    """
    In-place drop calculated-total entries from fact_form_values[]'s long-array
    disaggregation_data / prefilled_disaggregation_data / imputed_disaggregation_data
    (star-layout matrix rows), mirroring ``filter_calculated_totals`` so
    ``include_calculated_totals=false`` behaves consistently everywhere calculated
    totals appear.
    """
    for row in fact_rows or []:
        if not isinstance(row, dict):
            continue
        for field in _MATRIX_DISAGG_FIELDS:
            value = row.get(field)
            if isinstance(value, list):
                row[field] = filter_calculated_totals(value)
    return fact_rows


def build_star_schema_tables(
    data_rows,
    form_items_table,
    countries_table,
    *,
    dynamic_data=None,
    repeat_data=None,
    national_societies_table=None,
    indicator_bank_table=None,
    dynamic_context=None,
    assignment_statuses=None,
):
    """
    Assemble star-schema table dicts from unified flat fact sources.

    ``fact_form_values`` includes static, dynamic, and repeat rows. Matrix cell
    values are returned as a long array on ``disaggregation_data`` (no mode wrapper),
    and mirrored (with the same parsed row/column fields and calculated totals)
    in ``bridge_disagg_values`` — see ``format_bridge_disagg_rows``.

    When ``assignment_statuses`` is provided (pre-scoped AES rows, including pending
    with no FormData), it replaces fact-derived assigned ``dim_submission`` rows.
    """
    value_rows = list(data_rows or []) + list(dynamic_data or []) + list(repeat_data or [])
    form_items_index = _index_dimension_table(form_items_table)
    fact_rows = []
    for row in value_rows:
        fact = format_fact_submission_value_row(row)
        if fact is None:
            continue
        _apply_star_schema_disagg_format(fact, form_items_index=form_items_index)
        fact_rows.append(fact)

    template_ids = {
        int(r['template_id'])
        for r in fact_rows
        if r.get('template_id') is not None
    }
    dim_template = []
    if template_ids:
        templates = (
            FormTemplate.query
            .options(_joinedload_impl(FormTemplate.published_version))
            .filter(FormTemplate.id.in_(template_ids))
            .all()
        )
        dim_template = sorted(
            [format_dim_template(t) for t in templates if t],
            key=lambda x: x['id'],
        )

    period_keys = {
        (int(r['template_id']), r['period_name'])
        for r in fact_rows
        if r.get('template_id') is not None and r.get('period_name')
    }
    dim_period = []
    if period_keys:
        template_ids_for_periods = {k[0] for k in period_keys}
        period_names = {k[1] for k in period_keys}
        assigned_forms = (
            AssignedForm.query
            .filter(
                AssignedForm.template_id.in_(template_ids_for_periods),
                AssignedForm.period_name.in_(period_names),
            )
            .all()
        )
        seen_periods = set()
        for af in assigned_forms:
            key = (af.template_id, af.period_name)
            if key in period_keys and key not in seen_periods:
                dim_period.append(format_dim_period(af))
                seen_periods.add(key)
        dim_period.sort(
            key=lambda row: (
                row.get("template_id") or 0,
                period_chronology_sort_key(
                    row.get("period_name"),
                    period_start=_iso_to_date(row.get("period_start")),
                    period_end=_iso_to_date(row.get("period_end")),
                ),
            )
        )

    public_submission_ids = {
        int(r['submission_id'])
        for r in fact_rows
        if r.get('submission_type') == 'public' and r.get('submission_id') is not None
    }

    dim_submission = []
    if assignment_statuses is not None:
        dim_submission.extend(
            row for row in assignment_statuses
            if isinstance(row, dict)
        )
    else:
        assigned_submission_ids = {
            int(r['submission_id'])
            for r in fact_rows
            if r.get('submission_type') == 'assigned' and r.get('submission_id') is not None
        }
        if assigned_submission_ids:
            aes_rows = AssignmentEntityStatus.query.filter(
                AssignmentEntityStatus.id.in_(assigned_submission_ids)
            ).all()
            dim_submission.extend(format_assignment_statuses(aes_rows))
    if public_submission_ids:
        ps_rows = PublicSubmission.query.filter(
            PublicSubmission.id.in_(public_submission_ids)
        ).all()
        dim_submission.extend(
            format_dim_submission_public(ps) for ps in ps_rows if ps
        )
    dim_submission.sort(key=lambda x: (x.get('type') or '', x.get('id') or 0))

    return {
        'fact_form_values': fact_rows,
        'dim_country': countries_table or [],
        'dim_national_society': national_societies_table or [],
        'dim_indicator_bank': indicator_bank_table or [],
        'dim_form_item': form_items_table or [],
        'dim_dynamic_context': list(dynamic_context or []),
        'dim_template': dim_template,
        'dim_period': dim_period,
        'dim_submission': dim_submission,
        'bridge_disagg_values': build_bridge_disagg_from_flat_rows(
            value_rows, form_items_index=form_items_index,
        ),
    }
