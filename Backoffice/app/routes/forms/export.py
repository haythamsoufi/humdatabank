"""PDF / Excel export and import routes for forms.

.. deprecated::
   The Excel export/import endpoints in this module
   (``export_excel`` / ``import_excel``) are superseded by the dedicated
   ``excel_bp`` blueprint in ``app/routes/excel.py``
   (``/excel/assignment/<aes_id>/export`` and ``/excel/assignment/<aes_id>/import``).
   New callers should use the ``excel`` blueprint routes.  These legacy endpoints
   are kept for backward compatibility only and will be removed in a future release.
"""
from __future__ import annotations

from contextlib import suppress
import io
import json
import os
import re

from flask import current_app, flash, redirect, render_template, request, send_file, url_for
from flask_babel import _
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from app import get_locale
from app.models import (
    db, AssignedForm, AssignmentEntityStatus, Country, DynamicIndicatorData,
    FormData, FormItem, FormPage, FormSection, QuestionType,
    SubmittedDocument,
)
from app.services.imports.excel_service import ExcelService
from app.services.forms.processing_service import slugify_age_group
from app.utils.common.datetime_helpers import utcnow
from app.utils.forms.form_localization import (
    get_localized_country_name,
    get_localized_indicator_name,
    get_localized_page_name,
    get_localized_section_name,
    get_localized_template_name,
    get_translation_key,
)
from app.utils.forms.repeat_export import expand_export_fields, load_repeat_export_data, repeat_value_key
from app.utils.database.transactions import request_transaction_rollback
from app.utils.files.file_scanning import check_upload_safe
from config import Config

from datetime import datetime
import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment


def _first_localized_translation(translations_map, translation_key):
    """Return the first non-empty translation for preferred language keys."""
    if not isinstance(translations_map, dict):
        return None
    for key in (translation_key, 'en', 'EN'):
        if not key:
            continue
        for candidate_key in (key, str(key).lower(), str(key).upper()):
            value = translations_map.get(candidate_key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _normalize_note_html_for_pdf(html):
    """Tighten note/blank HTML for PDF so spacing matches the entry form."""
    if not html or not isinstance(html, str):
        return html or ''
    cleaned = re.sub(
        r'<p>\s*(?:<br\s*/?>|&nbsp;|\u00a0|\s)*\s*</p>',
        '',
        html,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r'(\s*<br\s*/?>\s*){2,}', '<br>', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _resolve_note_body(form_item, translation_key, resolved_variables, variable_configs):
    """Resolve localized note/blank body HTML (definition), with variable substitution."""
    from app.services.forms.variable_resolution_service import VariableResolutionService

    body = _first_localized_translation(
        getattr(form_item, 'definition_translations', None),
        translation_key,
    )
    if not body:
        raw_definition = getattr(form_item, 'definition', None)
        body = raw_definition.strip() if isinstance(raw_definition, str) else ''
    if body and resolved_variables:
        with suppress(Exception):
            body = VariableResolutionService.replace_variables_in_text(
                body,
                resolved_variables,
                variable_configs,
            )
    return _normalize_note_html_for_pdf(body or '')


def _wrap_export_value_with_flags(value, *, data_not_available=False, not_applicable=False):
    """Attach availability flags to exported field values when set on FormData."""
    if not data_not_available and not not_applicable:
        return value
    if isinstance(value, dict):
        wrapped = dict(value)
        wrapped['data_not_available'] = bool(data_not_available)
        wrapped['not_applicable'] = bool(not_applicable)
        return wrapped
    return {
        'value': value,
        'data_not_available': bool(data_not_available),
        'not_applicable': bool(not_applicable),
    }


_FIELD_VALUE_KEY_RE = re.compile(r'^field_value\[(\d+)\](.*)$')
_DYNAMIC_VALUE_KEY_RE = re.compile(r'^field_value\[dynamic_(\d+)\](.*)$')
_AVAILABILITY_KEY_RES = (
    (re.compile(r'^matrix_(\d+)_data_not_available$'), 'data_not_available'),
    (re.compile(r'^indicator_(\d+)_data_not_available$'), 'data_not_available'),
    (re.compile(r'^question_(\d+)_data_not_available$'), 'data_not_available'),
    (re.compile(r'^matrix_(\d+)_not_applicable$'), 'not_applicable'),
    (re.compile(r'^indicator_(\d+)_not_applicable$'), 'not_applicable'),
    (re.compile(r'^question_(\d+)_not_applicable$'), 'not_applicable'),
    (re.compile(r'^dynamic_(\d+)_data_not_available$'), 'data_not_available'),
    (re.compile(r'^dynamic_(\d+)_not_applicable$'), 'not_applicable'),
)


def _normalize_matrix_cell_value(value):
    """Normalize a matrix cell value for prefilled/carry-forward comparison."""
    if value is None or value == '':
        return ''
    if isinstance(value, dict):
        if value.get('modified') not in (None, ''):
            return _normalize_matrix_cell_value(value.get('modified'))
        if value.get('original') not in (None, ''):
            return _normalize_matrix_cell_value(value.get('original'))
        return ''
    if isinstance(value, bool):
        return '1' if value else '0'
    text = str(value).strip()
    if text == 'true':
        return '1'
    if text == 'false':
        return '0'
    return text


#: A portrait matrix with fewer than 8 columns still fills the page when a
#: heading wraps for several lines at full size. Past this length it uses the
#: compact portrait style instead.
_PORTRAIT_COMPACT_HEADER_CHARS = 48


def matrix_pdf_longest_header_chars(columns):
    """Longest column label, including translations, used to pick a PDF layout."""
    longest = 0
    for column in columns or []:
        texts = []
        if isinstance(column, dict):
            texts.append(str(column.get('name') or ''))
            translations = column.get('name_translations')
            if isinstance(translations, dict):
                texts.extend(str(value) for value in translations.values() if value)
        else:
            texts.append(str(column or ''))
        for text in texts:
            longest = max(longest, len(text.strip()))
    return longest


def matrix_pdf_layout_strategy(col_count, longest_header_chars=0):
    """Choose PDF layout for wide matrices: portrait squeeze vs landscape page.

    Returns an empty string for a small matrix. A matrix under 8 columns whose
    headings are long enough to wrap into a tall block uses ``portrait-compact``
    so it stays the same density as the other fitted tables.
    """
    try:
        count = int(col_count or 0)
    except (TypeError, ValueError):
        count = 0
    try:
        longest = int(longest_header_chars or 0)
    except (TypeError, ValueError):
        longest = 0
    if count <= 7:
        if count >= 4 and longest >= _PORTRAIT_COMPACT_HEADER_CHARS:
            return 'portrait-compact'
        return ''
    if count <= 13:
        return 'portrait-compact'
    if count <= 16:
        return 'landscape'
    return 'landscape-scale'


def matrix_pdf_landscape_flow(strategy, previous_strategy, next_strategy):
    """Classes controlling what may follow a landscape matrix on the same page.

    Another landscape matrix may stay on this page. Any other field starts
    the next portrait page. A landscape matrix that follows one does not
    force a fresh page of its own.
    """
    def _is_landscape(value):
        return value in ('landscape', 'landscape-scale')

    classes = []
    if _is_landscape(strategy) and not _is_landscape(next_strategy):
        classes.append('wide-matrix-break-after')
    if _is_landscape(strategy) and _is_landscape(previous_strategy):
        classes.append('wide-matrix-continue')
    if not classes:
        return ''
    return ' ' + ' '.join(classes)


#: Longest single line of an upright header, in mm, before it wraps. At 6pt
#: this is about a dozen glyphs, so a long heading wraps onto a third line
#: instead of one very tall column. ``+ _VHEAD_PADDING_MM`` is the breathing
#: room above and below the centered label.
_VHEAD_LINE_CAP_MM = 15.0
_VHEAD_LINE_MIN_MM = 14.0
_VHEAD_PADDING_MM = 4


def matrix_pdf_vertical_header_mm(char_count):
    """Height, in mm, of the upright column-label row on a landscape matrix.

    The label is rotated to read bottom-to-top and wraps when it would run
    past the per-line measure, so a long name uses a third line rather than
    one tall column. The returned height is that measure plus padding; the
    measure itself is ``height - _VHEAD_PADDING_MM``.
    """
    try:
        count = int(char_count or 0)
    except (TypeError, ValueError):
        count = 0
    if count < 0:
        count = 0
    # ~1.35mm per glyph at this font size.
    label_mm = count * 1.35
    measure = min(label_mm, _VHEAD_LINE_CAP_MM)
    measure = max(measure, _VHEAD_LINE_MIN_MM)
    return int(round(measure + _VHEAD_PADDING_MM))


def matrix_row_total_insert_index(column_count, row_total_position=None):
    """Index among data columns where the row-total column is shown.

    ``None`` and invalid values keep the historical placement: after every
    data column. The result is clamped to ``0 .. column_count``.
    """
    try:
        count = int(column_count or 0)
    except (TypeError, ValueError):
        count = 0
    if count < 0:
        count = 0
    if isinstance(row_total_position, bool) or row_total_position is None:
        return count
    try:
        position = int(row_total_position)
    except (TypeError, ValueError):
        return count
    if position < 0:
        return 0
    if position > count:
        return count
    return position


def matrix_portrait_column_widths_mm(
    col_count,
    columns,
    *,
    show_row_totals=True,
    row_total_position=None,
    table_width_mm=192,
):
    """Return ``(name, width_mm)`` pairs for a portrait-compact matrix ``colgroup``."""
    try:
        count = int(col_count or 0)
    except (TypeError, ValueError):
        count = 0

    row_label_mm = 26
    if count >= 12:
        row_label_mm = 20
    elif count >= 10:
        row_label_mm = 22

    tick_mm = 7.0
    min_number_mm = 8.5

    specs = []
    for col in columns or []:
        if isinstance(col, dict):
            col_type = (col.get('type') or 'number').strip().lower()
            name = col.get('name') or ''
        else:
            col_type = 'number'
            name = str(col)
        specs.append({'name': name, 'is_tick': col_type == 'tick'})

    if show_row_totals:
        specs.insert(
            matrix_row_total_insert_index(len(specs), row_total_position),
            {'name': '__total__', 'is_tick': False},
        )

    tick_total_mm = tick_mm * sum(1 for spec in specs if spec['is_tick'])
    number_count = sum(1 for spec in specs if not spec['is_tick'])
    remaining_mm = max(table_width_mm - row_label_mm - tick_total_mm, min_number_mm * max(number_count, 1))
    number_mm = remaining_mm / number_count if number_count else min_number_mm
    number_mm = max(min_number_mm, number_mm)

    widths = [('__row__', row_label_mm)]
    for spec in specs:
        if spec['is_tick']:
            widths.append((spec['name'], tick_mm))
        else:
            widths.append((spec['name'], round(number_mm, 1)))
    # Rounding can drift a tenth of a mm over the budget; shrink the last
    # numeric column so the colgroup never exceeds the page width.
    total = sum(w for _, w in widths)
    if total > table_width_mm and widths:
        overflow = total - table_width_mm
        for idx in range(len(widths) - 1, -1, -1):
            name, width = widths[idx]
            if name == '__row__':
                continue
            adjusted = max(min_number_mm if name != '__total__' else min_number_mm, round(width - overflow, 1))
            widths[idx] = (name, adjusted)
            break
    return widths


def matrix_cell_is_prefilled_highlight(
    cell_key,
    display_cell,
    *,
    is_prefilled=False,
    is_imputed=False,
    carry_forward_ref=None,
    is_variable_readonly=False,
):
    """Return True when a matrix cell should be highlighted as prefilled in PDF export."""
    if is_imputed or is_variable_readonly:
        return False
    if not is_prefilled and not (isinstance(carry_forward_ref, dict) and carry_forward_ref):
        return False

    normalized = _normalize_matrix_cell_value(display_cell)
    if not normalized:
        return False

    if isinstance(carry_forward_ref, dict) and carry_forward_ref:
        if cell_key not in carry_forward_ref:
            return False
        return normalized == _normalize_matrix_cell_value(carry_forward_ref.get(cell_key))

    return True


def _apply_availability_flag(export_data, export_key, flag_name):
    """Merge data-not-available / not-applicable flags into an export field payload."""
    current = export_data.get(export_key)
    if current is None:
        export_data[export_key] = {flag_name: True}
    elif isinstance(current, dict):
        merged = dict(current)
        merged[flag_name] = True
        export_data[export_key] = merged
    else:
        export_data[export_key] = {
            'value': current,
            flag_name: True,
        }


def _convert_entry_data_to_export_format(entry_data):
    """Map entry-form existing_data keys to PDF export template keys."""
    export_data = {}

    for key, value in (entry_data or {}).items():
        dynamic_match = _DYNAMIC_VALUE_KEY_RE.match(key)
        if dynamic_match:
            export_data[f"form_item_dynamic_{dynamic_match.group(1)}{dynamic_match.group(2)}"] = value
            continue

        field_match = _FIELD_VALUE_KEY_RE.match(key)
        if field_match:
            export_data[f"form_item_{field_match.group(1)}{field_match.group(2)}"] = value
            continue

        matched = False
        for pattern, flag_name in _AVAILABILITY_KEY_RES:
            avail_match = pattern.match(key)
            if not avail_match:
                continue
            item_id = avail_match.group(1)
            export_key = (
                f"form_item_dynamic_{item_id}"
                if key.startswith('dynamic_')
                else f"form_item_{item_id}"
            )
            _apply_availability_flag(export_data, export_key, flag_name)
            matched = True
            break
        if matched:
            continue

    return export_data


def _load_existing_data_for_pdf_export(assignment_entity_status, form_template):
    """Load assignment data with prefilled/imputed/carry-forward metadata for PDF export."""
    from app.routes.forms.helpers import (
        _load_existing_data_for_assignment,
        apply_carry_forward_suggestions,
    )

    entry_data = _load_existing_data_for_assignment(assignment_entity_status, form_template)

    cf_items = []
    for section_model in form_template.sections.order_by(FormSection.order).all():
        for form_item in FormItem.query.filter_by(section_id=section_model.id, archived=False).all():
            config = form_item.config if isinstance(form_item.config, dict) else {}
            if config.get('carry_forward'):
                cf_items.append(form_item)

    if cf_items:
        try:
            apply_carry_forward_suggestions(
                entry_data, assignment_entity_status, cf_items
            )
        except Exception as e:
            current_app.logger.warning(
                "Carry-forward resolution failed for PDF export (AES %s): %s",
                assignment_entity_status.id,
                e,
            )

    return _convert_entry_data_to_export_format(entry_data)


def _repeat_pdf_values(repeat_data, assignment_entity_status):
    """Apply the same value and availability formatting as ordinary PDF answers."""
    if not repeat_data:
        return {}
    from app.routes.forms.helpers import _process_form_data_entry, assignment_shows_suggested_values

    include_prefilled = assignment_shows_suggested_values(assignment_entity_status)
    values = {}
    for entries in repeat_data.values():
        for instance in entries:
            for item_id, answer in instance.answers.items():
                base_key = f"form_item_{item_id}"
                target_key = repeat_value_key(item_id, instance.number)
                answer_data = _process_form_data_entry(
                    answer, answer.form_item, include_prefilled=include_prefilled
                )
                for key, value in _convert_entry_data_to_export_format(answer_data).items():
                    if key == base_key or key.startswith(base_key + "_"):
                        values[target_key + key[len(base_key):]] = value
    return values


def _plugin_export_hidden_ids(assignment_entity_status) -> set:
    """Form item ids active plugins keep out of this assignment's exports."""
    manager = getattr(current_app, "plugin_manager", None)
    return manager.export_hidden_item_ids(assignment_entity_status) if manager is not None else set()


def _plugin_export_blocks(assignment_entity_status) -> list:
    """Tables active plugins add at the end of this assignment's exports."""
    manager = getattr(current_app, "plugin_manager", None)
    return manager.export_blocks(assignment_entity_status) if manager is not None else []


def _unique_sheet_name(workbook, wanted: str) -> str:
    """An Excel sheet name from ``wanted`` that no sheet in ``workbook`` uses yet."""
    base = re.sub(r"[\[\]:*?/\\]", "-", wanted).strip() or "Sheet"
    base = base[:31]
    name, counter = base, 2
    while name in workbook.sheetnames:
        suffix = f" ({counter})"
        name = base[: 31 - len(suffix)] + suffix
        counter += 1
    return name


def _make_assignment_pdf_download_name(entity_name, assignment_name):
    """Build `{entity} - {assignment}.pdf`, keeping names intact aside from unsafe path chars."""
    entity = (entity_name or '').strip()
    assignment = (assignment_name or '').strip() or 'Assignment'
    base = f"{entity} - {assignment}" if entity else assignment
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '', base)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().rstrip('.')
    cleaned = cleaned[:200] or 'Assignment'
    return f"{cleaned}.pdf"


def _matrix_export_column_names(columns, matrix_config):
    """Column names used to parse ``rowId_columnName`` keys, longest match first.

    The row-total column is stored as ``{rowId}_Total`` and is not listed in
    ``columns``. Include it when row totals are shown so a row that only has a
    total still appears in the PDF.
    """
    names = []
    for column in columns or []:
        if isinstance(column, dict):
            name = column.get('name') if column.get('name') else column
        else:
            name = column
        name = str(name or '').strip()
        if name and name != 'None':
            names.append(name)
    show_row_totals = True
    if isinstance(matrix_config, dict) and matrix_config.get('show_row_totals') is False:
        show_row_totals = False
    if show_row_totals and 'Total' not in names:
        names.append('Total')
    return sorted(set(names), key=len, reverse=True)


def _static_matrix_row_id(row):
    """Stable id for a configured matrix row (the value stored in cell keys)."""
    if isinstance(row, dict):
        text = row.get('text')
        return '' if text is None else str(text)
    if row is None:
        return ''
    return str(row)


def _saved_matrix_row_ids(matrix_data, column_names):
    """Row ids present in saved matrix JSON, ignoring header and metadata keys."""
    from app.utils.api.api_serialization import _is_matrix_metadata_key

    row_ids = []
    seen = set()
    if not isinstance(matrix_data, dict):
        return row_ids
    for key in matrix_data.keys():
        if not isinstance(key, str) or key.startswith('_') or _is_matrix_metadata_key(key):
            continue
        matched = None
        for column_name in column_names:
            suffix = '_' + column_name
            if key.endswith(suffix) and len(key) > len(suffix):
                matched = key[: -len(suffix)]
                break
        if matched and matched not in seen:
            seen.add(matched)
            row_ids.append(matched)
    return row_ids


def _label_from_lookup_option_row(row, display_column):
    if not isinstance(row, dict):
        return None
    raw_id = row.get('_id', row.get('id'))
    if raw_id is None:
        return None
    label = row.get(display_column)
    if label is None or str(label).strip() == '':
        label = row.get('name')
    if label is None or str(label).strip() == '':
        return None
    return str(raw_id), str(label)


def _rows_from_lookup_options_response(response):
    if response is None:
        return []
    payload = None
    get_json = getattr(response, 'get_json', None)
    if callable(get_json):
        payload = get_json(silent=True)
    elif isinstance(response, dict):
        payload = response
    if not isinstance(payload, dict):
        return []
    rows = payload.get('rows')
    return rows if isinstance(rows, list) else []


def _resolve_saved_matrix_row_labels(row_ids, matrix_config, country_iso=None):
    """Map saved list-library row ids to display labels. Unknown ids stay as ids."""
    labels = {rid: rid for rid in row_ids}
    if not row_ids:
        return labels

    lookup_list_id = ''
    display_column = 'name'
    plugin_config = None
    if isinstance(matrix_config, dict):
        lookup_list_id = str(matrix_config.get('lookup_list_id') or '').strip()
        display_column = (
            matrix_config.get('display_column')
            or matrix_config.get('list_display_column')
            or 'name'
        )
        display_column = str(display_column).strip() or 'name'
        plugin_config = matrix_config.get('plugin_config') if isinstance(matrix_config.get('plugin_config'), dict) else None

    if lookup_list_id and lookup_list_id.isdigit():
        from app.models import LookupListRow
        for rid in row_ids:
            try:
                rid_int = int(rid)
            except (ValueError, TypeError):
                continue
            row_obj = LookupListRow.query.get(rid_int)
            if row_obj and isinstance(row_obj.data, dict):
                label = row_obj.data.get(display_column) or row_obj.data.get('name') or rid
                labels[rid] = str(label)
        return labels

    if lookup_list_id in ('country_map', 'national_society', 'indicator_bank'):
        from flask import session
        current_locale = session.get('language', 'en') or (str(get_locale()) if get_locale() else 'en')
        if isinstance(current_locale, str) and '_' in current_locale:
            current_locale = current_locale.split('_', 1)[0]

        if lookup_list_id == 'country_map':
            for rid in row_ids:
                try:
                    rid_int = int(rid)
                except (ValueError, TypeError):
                    continue
                obj = Country.query.get(rid_int)
                if obj:
                    labels[rid] = get_localized_country_name(obj)
        elif lookup_list_id == 'national_society':
            from app.models.organization import NationalSociety
            for rid in row_ids:
                try:
                    rid_int = int(rid)
                except (ValueError, TypeError):
                    continue
                obj = NationalSociety.query.get(rid_int)
                if obj:
                    localized_name = obj.get_name_translation(current_locale) if hasattr(obj, 'get_name_translation') else None
                    labels[rid] = (
                        localized_name.strip()
                        if isinstance(localized_name, str) and localized_name.strip()
                        else obj.name
                    )
        else:
            from app.models.indicator_bank import IndicatorBank
            for rid in row_ids:
                try:
                    rid_int = int(rid)
                except (ValueError, TypeError):
                    continue
                obj = IndicatorBank.query.get(rid_int)
                if obj and obj.name:
                    labels[rid] = obj.name
        return labels

    if not lookup_list_id:
        return labels

    try:
        from app.routes.forms_api import get_plugin_lookup_list_options
        response = get_plugin_lookup_list_options(
            lookup_list_id,
            country_iso=country_iso,
            config=plugin_config,
        )
        for row in _rows_from_lookup_options_response(response):
            parsed = _label_from_lookup_option_row(row, display_column)
            if parsed and parsed[0] in labels:
                labels[parsed[0]] = parsed[1]
    except Exception as exc:
        current_app.logger.debug(
            "Plugin lookup labels unavailable for PDF matrix rows (%s): %s",
            lookup_list_id,
            exc,
        )
    return labels


def _resolve_hybrid_fixed_row_displays(matrix_rows, resolved_variables, variable_configs):
    """Resolve [variable] placeholders in hybrid fixed-row labels without changing row ids.

    Saved cells are keyed by the original ``text``. The entry form does the same
    for hybrid rows, so only the printed label may change.
    """
    from app.services.forms.variable_resolution_service import VariableResolutionService

    if not matrix_rows or not resolved_variables:
        return matrix_rows

    resolved_rows = []
    for row in matrix_rows:
        if isinstance(row, str):
            if '[' in row:
                resolved = VariableResolutionService.replace_variables_in_text(
                    row, resolved_variables, variable_configs
                )
                if resolved != row:
                    resolved_rows.append({'text': row, 'display_text': resolved})
                    continue
            resolved_rows.append(row)
            continue
        if not isinstance(row, dict):
            resolved_rows.append(row)
            continue

        new_row = dict(row)
        text = new_row.get('text') or ''
        if isinstance(text, str) and '[' in text:
            resolved_text = VariableResolutionService.replace_variables_in_text(
                text, resolved_variables, variable_configs
            )
            if resolved_text != text:
                new_row['display_text'] = resolved_text
        name_translations = new_row.get('name_translations')
        if isinstance(name_translations, dict) and name_translations:
            resolved_map = VariableResolutionService.resolve_translation_map(
                name_translations,
                resolved_variables,
                variable_configs,
            )
            if resolved_map is not None:
                new_row['name_translations'] = resolved_map
        resolved_rows.append(new_row)
    return resolved_rows


def _own_matrix_row_ids(assignment_entity_status, matrix_config):
    """Row ids this entity reported on the ``include_own_matrix_rows`` source matrix.

    These rows may have no saved cells in the current submission (their values come
    from column lookups/variables), so they are unioned in alongside the saved rows
    rather than inferred from cell keys. Returns a list of string ids.
    """
    if assignment_entity_status is None:
        return []
    try:
        from app.routes.api.assignments import _resolve_own_matrix_row_entities
        result = _resolve_own_matrix_row_entities(assignment_entity_status, matrix_config)
    except Exception as exc:  # pragma: no cover - defensive, feature is additive
        current_app.logger.debug("Own matrix rows unavailable for PDF export: %s", exc)
        return []

    ids = []
    seen = set()
    for ent in (result.get('entities') or []):
        if not isinstance(ent, dict):
            continue
        eid = ent.get('entity_id', ent.get('id'))
        if eid is None:
            continue
        key = str(eid)
        if key not in seen:
            seen.add(key)
            ids.append(key)
    return ids


def _resolve_matrix_row_groups(row_ids, matrix_config, group_by_column, country_iso=None):
    """Map row ids to their ``group_by_column`` value, mirroring the entry form.

    The entry form sets each row's group from ``rowData[group_by_column]`` where
    ``rowData`` is the lookup option row (e.g. a country's ``region``). This reads
    the same source rows so the PDF groups match the on-screen matrix.
    """
    groups = {}
    group_by_column = str(group_by_column or '').strip()
    if not row_ids or not group_by_column:
        return groups

    lookup_list_id = ''
    plugin_config = None
    if isinstance(matrix_config, dict):
        lookup_list_id = str(matrix_config.get('lookup_list_id') or '').strip()
        plugin_config = matrix_config.get('plugin_config') if isinstance(matrix_config.get('plugin_config'), dict) else None

    want = {str(r) for r in row_ids}

    def _store(raw_id, value):
        key = str(raw_id)
        if key in want and value is not None and str(value).strip():
            groups[key] = str(value).strip()

    if lookup_list_id and lookup_list_id.isdigit():
        from app.models import LookupListRow
        for rid in row_ids:
            try:
                rid_int = int(rid)
            except (ValueError, TypeError):
                continue
            row_obj = LookupListRow.query.get(rid_int)
            if row_obj and isinstance(row_obj.data, dict):
                _store(rid, row_obj.data.get(group_by_column))
        return groups

    try:
        rows = []
        if lookup_list_id == 'country_map':
            from app.routes.forms_api import get_country_map_options
            rows = _rows_from_lookup_options_response(get_country_map_options())
        elif lookup_list_id == 'national_society':
            from app.routes.forms_api import get_national_society_options
            rows = _rows_from_lookup_options_response(get_national_society_options())
        elif lookup_list_id == 'indicator_bank':
            from app.routes.forms_api import get_indicator_bank_options
            rows = _rows_from_lookup_options_response(get_indicator_bank_options())
        elif lookup_list_id:
            from app.routes.forms_api import get_plugin_lookup_list_options
            rows = _rows_from_lookup_options_response(
                get_plugin_lookup_list_options(
                    lookup_list_id, country_iso=country_iso, config=plugin_config
                )
            )
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_id = row.get('_id', row.get('id'))
            if raw_id is None:
                continue
            _store(raw_id, row.get(group_by_column))
    except Exception as exc:
        current_app.logger.debug(
            "Matrix row groups unavailable for PDF export (%s): %s", lookup_list_id, exc
        )
    return groups


def _apply_matrix_row_grouping(field_dict, matrix_config, row_ids, country_iso=None):
    """Attach row-grouping metadata so the PDF groups rows like the entry form.

    Grouping is active only when a ``group_by_column`` is configured and
    ``group_table_enabled`` is not explicitly off (matching ``effectiveGroupByColumn``
    in dynamic-rows.js). Stores ``matrix_group_by``, ``matrix_group_enabled``,
    ``matrix_group_totals`` and a ``matrix_row_groups`` map on the field dict.
    """
    if not isinstance(matrix_config, dict):
        return
    group_by_column = str(matrix_config.get('group_by_column') or '').strip()
    if not group_by_column or matrix_config.get('group_table_enabled') is False:
        return
    groups = _resolve_matrix_row_groups(
        row_ids, matrix_config, group_by_column, country_iso=country_iso
    )
    if not groups:
        return
    field_dict['matrix_group_by'] = group_by_column
    field_dict['matrix_group_enabled'] = True
    field_dict['matrix_group_totals'] = matrix_config.get('group_totals_enabled') is True
    field_dict['matrix_row_groups'] = groups


def apply_matrix_rows_for_pdf_export(field_dict, matrix_data, country_iso=None, assignment_entity_status=None):
    """Fill PDF matrix rows for list-library and hybrid (fixed + list library) items.

    List-library replaces configured rows with the saved entity ids, unioned with
    any ``include_own_matrix_rows`` ("From your own form") rows the entity reported.
    Hybrid keeps configured rows in config order, then appends saved/own list-library
    rows sorted by display label. Selectable header keys are not treated as rows.
    """
    if not isinstance(field_dict, dict) or field_dict.get('kind') != 'matrix':
        return

    matrix_config = field_dict.get('matrix_config') if isinstance(field_dict.get('matrix_config'), dict) else {}
    row_mode = str(matrix_config.get('row_mode') or '').strip().lower()
    if row_mode not in ('list_library', 'hybrid'):
        return

    if row_mode == 'hybrid':
        field_dict['matrix_skip_row_sort'] = True

    column_names = _matrix_export_column_names(field_dict.get('matrix_columns') or [], matrix_config)
    if not column_names:
        return

    saved_ids = _saved_matrix_row_ids(matrix_data, column_names) if isinstance(matrix_data, dict) else []
    own_ids = _own_matrix_row_ids(assignment_entity_status, matrix_config)

    if row_mode == 'list_library':
        all_ids = list(saved_ids)
        seen = set(all_ids)
        for oid in own_ids:
            if oid not in seen:
                seen.add(oid)
                all_ids.append(oid)
        if not all_ids:
            return
        field_dict['matrix_rows'] = all_ids
        field_dict['matrix_row_labels'] = _resolve_saved_matrix_row_labels(
            all_ids, matrix_config, country_iso=country_iso
        )
        _apply_matrix_row_grouping(field_dict, matrix_config, all_ids, country_iso=country_iso)
        return

    fixed_rows = list(field_dict.get('matrix_rows') or [])
    fixed_ids = {_static_matrix_row_id(row) for row in fixed_rows}
    fixed_ids.discard('')
    dynamic_ids = []
    seen = set()
    for rid in list(saved_ids) + list(own_ids):
        if rid in fixed_ids or rid in seen:
            continue
        seen.add(rid)
        dynamic_ids.append(rid)
    labels = dict(field_dict.get('matrix_row_labels') or {})
    if dynamic_ids:
        labels.update(_resolve_saved_matrix_row_labels(
            dynamic_ids, matrix_config, country_iso=country_iso
        ))
        dynamic_ids.sort(key=lambda rid: str(labels.get(rid, rid)).casefold())
        fixed_rows.extend(dynamic_ids)
    field_dict['matrix_rows'] = fixed_rows
    field_dict['matrix_row_labels'] = labels


def _matrix_row_entity_ids(field_dict):
    """Collect numeric row entity IDs from a matrix field export dict."""
    row_ids = []
    seen = set()
    for r in field_dict.get('matrix_rows') or []:
        rid = r.get('text') if isinstance(r, dict) else r
        if rid is None:
            continue
        try:
            rid_int = int(rid)
        except (ValueError, TypeError):
            continue
        if rid_int not in seen:
            seen.add(rid_int)
            row_ids.append(rid_int)
    if not row_ids:
        for rid in (field_dict.get('matrix_row_labels') or {}).keys():
            try:
                rid_int = int(rid)
            except (ValueError, TypeError):
                continue
            if rid_int not in seen:
                seen.add(rid_int)
                row_ids.append(rid_int)
    return row_ids


def _variable_column_persists_value(column):
    """Read-only variable columns always use the live lookup and are not stored."""
    if not isinstance(column, dict):
        return True
    if not (column.get('is_variable') or column.get('type') == 'variable'):
        return True
    if column.get('variable_readonly', True) is not False:
        return False
    return column.get('variable_save_value', True) is not False


def _matrix_has_variable_columns(columns):
    for col in columns or []:
        if isinstance(col, dict) and (col.get('is_variable') or col.get('type') == 'variable'):
            return True
    return False


def _merge_matrix_variable_values(field_dict, matrix_data, template_version, assignment_entity_status):
    """Fill variable matrix cells from template variable resolution (not stored in disagg_data)."""
    from app.services.forms.variable_resolution_service import VariableResolutionService

    columns = field_dict.get('matrix_columns') or []
    if not _matrix_has_variable_columns(columns) or not template_version:
        return matrix_data

    from app.utils.forms.form_authorization import assignment_allows_live_matrix_lookups
    live_lookups = assignment_allows_live_matrix_lookups(assignment_entity_status)

    row_ids = _matrix_row_entity_ids(field_dict)
    if not row_ids:
        return matrix_data

    try:
        batch = VariableResolutionService.resolve_variables_batch(
            template_version,
            assignment_entity_status,
            row_ids,
        ) or {}
    except Exception as e:
        current_app.logger.warning(
            "Failed to resolve matrix variable columns for PDF export (field %s): %s",
            field_dict.get('id'),
            e,
            exc_info=True,
        )
        return matrix_data

    enriched = dict(matrix_data) if isinstance(matrix_data, dict) else {}
    for row_id, var_map in batch.items():
        if not isinstance(var_map, dict):
            continue
        row_key = str(row_id)
        for col in columns:
            if not isinstance(col, dict):
                continue
            if not (col.get('is_variable') or col.get('type') == 'variable'):
                continue
            col_name = col.get('name')
            var_name = col.get('variable') or col.get('variable_name')
            if not col_name or not var_name:
                continue
            cell_key = f"{row_key}_{col_name}"
            persists = _variable_column_persists_value(col)
            existing = enriched.get(cell_key)
            if persists and not live_lookups:
                # Locked assignments export the saved snapshot only.
                continue
            if persists and existing is not None and existing != '':
                if isinstance(existing, dict):
                    if existing.get('modified') not in (None, ''):
                        continue
                    if existing.get('original') not in (None, ''):
                        continue
                else:
                    continue
            val = var_map.get(var_name)
            if val is not None and val != '':
                enriched[cell_key] = val
            elif not persists:
                enriched.pop(cell_key, None)
    return enriched


def _enrich_matrix_export_data(section_node, existing_data, template_version, assignment_entity_status):
    """Walk section tree and merge resolved variable values into matrix export data."""
    if not isinstance(section_node, dict):
        return
    for field_dict in section_node.get('fields_ordered') or []:
        if not isinstance(field_dict, dict) or field_dict.get('kind') != 'matrix':
            continue
        item_key = field_dict.get("export_value_key") or f"form_item_{field_dict.get('id')}"
        raw = existing_data.get(item_key)
        if raw is None:
            raw = {}
        elif not isinstance(raw, dict):
            raw = {'value': raw}
        existing_data[item_key] = _merge_matrix_variable_values(
            field_dict,
            raw,
            template_version,
            assignment_entity_status,
        )
    for child in section_node.get('subsections') or []:
        _enrich_matrix_export_data(child, existing_data, template_version, assignment_entity_status)


def register_export_routes(bp):
    """Register export/import routes onto the forms blueprint."""

    @bp.route("/assignment_status/<int:aes_id>/export_pdf", methods=["GET"])
    @login_required
    def export_assignment_pdf(aes_id):
        """Generate a high-quality PDF for an assignment using a print-optimized HTML template."""
        return _export_pdf_impl(aes_id)

    @bp.route("/assignment_status/<int:aes_id>/export_excel", methods=["GET"])
    @login_required
    def export_focal_data_excel(aes_id):
        return _export_excel_impl(aes_id)

    @bp.route("/assignment_status/<int:aes_id>/import_excel", methods=["POST"])
    @login_required
    def handle_excel_import(aes_id):
        """Legacy Excel import endpoint (delegates to shared ExcelService)."""
        return _import_excel_impl(aes_id)


class AssignmentPdfUnavailable(Exception):
    """WeasyPrint is missing or cannot produce a PDF on this deployment."""


def build_assignment_pdf_bytes(assignment_entity_status):
    """Return ``(pdf_bytes, filename)`` using the entry-form PDF export."""
    assignment = assignment_entity_status.assigned_form
    if not assignment:
        raise ValueError("Assignment is missing for PDF export.")
    from app.utils.api.api_serialization import _country_for_aes
    country = _country_for_aes(assignment_entity_status)
    form_template_for_export = assignment.template

    from app.services.forms.variable_resolution_service import VariableResolutionService
    from app.models import FormTemplateVersion

    template_version = None
    resolved_variables = {}
    variable_configs = {}
    if form_template_for_export.published_version_id:
        template_version = FormTemplateVersion.query.get(form_template_for_export.published_version_id)
        if template_version:
            variable_configs = template_version.variables or {}
            resolved_variables = VariableResolutionService.resolve_variables(
                template_version,
                assignment_entity_status
            )

    if country:
        try:
            # Binding-aware resolution: keeps EO1/EO2/EO3 in the export aligned with the appeal
            # codes the data was actually entered against (see plugins/emergency_operations/section_binding).
            from app.services.forms.section_binding import resolve_section_variables
            eo_vars = resolve_section_variables(assignment_entity_status)
            for key, value in eo_vars.items():
                resolved_variables[key] = value or ''
        except Exception as e:
            current_app.logger.debug(
                f"Could not resolve EO1/EO2/EO3 for PDF export (plugin or API): {e}"
            )

    translation_key = get_translation_key()

    assignment_display_name = None
    with suppress(Exception):
        assignment_display_name = get_localized_template_name(
            form_template_for_export,
            locale=translation_key,
            version=template_version,
        )
    country_display_name = None
    with suppress(Exception):
        country_display_name = get_localized_country_name(country) if country else None

    from app.services.organization.entity_service import EntityService
    entity_display_name = None
    with suppress(Exception):
        entity_display_name = EntityService.get_localized_entity_name(
            assignment_entity_status.entity_type,
            assignment_entity_status.entity_id,
        )

    sections_by_page = {}
    default_page_id = 0

    section_nodes_by_id = {}
    ordered_section_ids = []
    repeat_data = None
    hidden_item_ids = _plugin_export_hidden_ids(assignment_entity_status)

    for section_model in form_template_for_export.sections.order_by(FormSection.order).all():
        if getattr(section_model, 'archived', False) is True:
            continue
        section_display_name = None
        with suppress(Exception):
            section_display_name = get_localized_section_name(section_model)
        if not section_display_name:
            section_display_name = getattr(section_model, 'display_name', None) or section_model.name
        if resolved_variables and section_display_name:
            try:
                section_display_name = VariableResolutionService.replace_variables_in_text(
                    section_display_name,
                    resolved_variables,
                    variable_configs
                )
            except Exception as e:
                current_app.logger.warning(
                    f"Error resolving variables in section name for section {section_model.id}: {e}",
                    exc_info=True
                )

        section_data_for_export = {
            'name': section_model.name,
            'display_name': section_display_name,
            'id': section_model.id,
            'order': section_model.order,
            'page_id': section_model.page_id,
            'parent_section_id': section_model.parent_section_id,
            'relevance_condition': getattr(section_model, 'relevance_condition', None),
            'subsections': [],
            'fields_ordered': []
        }

        temp_fields = []
        form_items = FormItem.query.filter_by(section_id=section_model.id, archived=False).order_by(FormItem.order).all()
        form_items = [item for item in form_items if item.id not in hidden_item_ids]
        if form_items:
            for form_item in form_items:
                display_label = None
                with suppress(Exception):
                    lt = getattr(form_item, 'label_translations', None)
                    if isinstance(lt, dict) and lt:
                        candidate = lt.get(translation_key) or lt.get('en')
                        if isinstance(candidate, str) and candidate.strip():
                            display_label = candidate.strip()
                if not display_label:
                    display_label = getattr(form_item, 'display_label', None) or form_item.label
                if resolved_variables and display_label:
                    try:
                        display_label = VariableResolutionService.replace_variables_in_text(
                            display_label,
                            resolved_variables,
                            variable_configs
                        )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Error resolving variables in display_label for form_item {form_item.id}: {e}",
                            exc_info=True
                        )

                base = {
                    'id': form_item.id,
                    'order': form_item.order,
                    'label': form_item.label,
                    'display_label': display_label,
                    'unit': getattr(form_item, 'unit', None),
                    'type': getattr(form_item, 'type', None),
                    'conditions': getattr(form_item, 'conditions', None),
                }
                if form_item.is_indicator:
                    base.update({'kind': 'indicator', 'model': form_item})
                    temp_fields.append(base)
                elif form_item.is_question:
                    is_blank_note = (
                        getattr(form_item, 'type', None) == 'blank'
                        or (getattr(form_item, 'question_type', None) and getattr(form_item.question_type, 'value', None) == 'blank')
                    )
                    if is_blank_note:
                        note_body = _resolve_note_body(
                            form_item,
                            translation_key,
                            resolved_variables,
                            variable_configs,
                        )
                        base.update({
                            'kind': 'note',
                            'model': form_item,
                            'note_label': display_label or '',
                            'note_body': note_body,
                        })
                    else:
                        base.update({'kind': 'question', 'model': form_item})
                    temp_fields.append(base)
                elif getattr(form_item, 'item_type', None) == 'matrix' or getattr(form_item, 'is_matrix', False):
                    matrix_config = {}
                    try:
                        if isinstance(getattr(form_item, 'config', None), dict):
                            matrix_config = form_item.config.get('matrix_config') or form_item.config or {}
                    except Exception as e:
                        current_app.logger.debug("matrix_config parse failed: %s", e)
                        matrix_config = {}

                    matrix_rows = getattr(form_item, '_display_matrix_rows', None)
                    if not matrix_rows and isinstance(matrix_config, dict):
                        matrix_rows = matrix_config.get('rows', []) or []

                    try:
                        if isinstance(matrix_config, dict):
                            row_mode = str(matrix_config.get('row_mode') or 'manual').strip().lower()
                            if resolved_variables and matrix_rows and isinstance(matrix_rows, list):
                                if row_mode in ('', 'manual'):
                                    resolved_rows = []
                                    for r in matrix_rows:
                                        if isinstance(r, str):
                                            resolved_rows.append(
                                                VariableResolutionService.replace_variables_in_text(
                                                    r, resolved_variables, variable_configs
                                                )
                                            )
                                        elif isinstance(r, dict):
                                            row_text = r.get('text', '')
                                            resolved_text = VariableResolutionService.replace_variables_in_text(
                                                row_text, resolved_variables, variable_configs
                                            ) if row_text else row_text
                                            resolved_rows.append({**r, 'text': resolved_text})
                                        else:
                                            resolved_rows.append(r)
                                    matrix_rows = resolved_rows
                                elif row_mode == 'hybrid':
                                    matrix_rows = _resolve_hybrid_fixed_row_displays(
                                        matrix_rows, resolved_variables, variable_configs
                                    )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Error resolving variables in matrix row labels for form_item {form_item.id}: {e}",
                            exc_info=True
                        )
                    matrix_columns = matrix_config.get('columns', []) if isinstance(matrix_config, dict) else []
                    matrix_column_groups = (
                        matrix_config.get('column_groups', {})
                        if isinstance(matrix_config, dict) else {}
                    )
                    try:
                        resolved_columns, resolved_groups = VariableResolutionService.resolve_matrix_display_headers(
                            matrix_config,
                            resolved_variables,
                            variable_configs,
                            replace_fn=lambda text: VariableResolutionService.replace_variables_in_text(
                                text,
                                resolved_variables,
                                variable_configs,
                            ),
                        )
                        if resolved_columns:
                            matrix_columns = resolved_columns
                        if resolved_groups:
                            matrix_column_groups = resolved_groups
                    except Exception as e:
                        current_app.logger.debug(
                            "resolve_matrix_display_headers failed for form_item %s: %s",
                            form_item.id,
                            e,
                        )

                    base.update({
                        'kind': 'matrix',
                        'model': form_item,
                        'matrix_config': matrix_config,
                        'matrix_rows': matrix_rows,
                        'matrix_columns': matrix_columns,
                        'matrix_column_groups': matrix_column_groups,
                    })
                    temp_fields.append(base)
                elif form_item.is_document_field:
                    base.update({'kind': 'document', 'model': form_item})
                    temp_fields.append(base)

        section_type = getattr(section_model, 'section_type', None) or 'standard'
        if section_type == 'dynamic_indicators':
            dynamic_assignments = DynamicIndicatorData.query.filter_by(
                assignment_entity_status_id=assignment_entity_status.id,
                section_id=section_model.id,
            ).order_by(DynamicIndicatorData.order).all()
            visible_entries = None
            for dyn in dynamic_assignments:
                entry = None
                instance_number = getattr(dyn, "repeat_instance_number", None)
                if isinstance(instance_number, int) and section_model.parent_section_id is not None:
                    if visible_entries is None:
                        if repeat_data is None:
                            repeat_data = load_repeat_export_data(assignment_entity_status.id)
                        visible_entries = {
                            entry.number: entry for entry in repeat_data.get(section_model.parent_section_id, ())
                        }
                    entry = visible_entries.get(instance_number)
                    if entry is None:
                        continue
                display_label = dyn.custom_label
                if not (display_label and str(display_label).strip()):
                    with suppress(Exception):
                        display_label = get_localized_indicator_name(dyn.indicator_bank)
                if not display_label:
                    display_label = getattr(dyn.indicator_bank, 'name', '') or ''
                if resolved_variables and display_label:
                    try:
                        display_label = VariableResolutionService.replace_variables_in_text(
                            display_label, resolved_variables, variable_configs
                        )
                    except Exception as e:
                        current_app.logger.debug("replace_variables for display_label failed: %s", e)
                if entry is not None:
                    display_label = f"{display_label} — {entry.label}"
                temp_fields.append({
                    'id': f'dynamic_{dyn.id}',
                    'order': dyn.order,
                    'label': display_label,
                    'display_label': display_label,
                    'unit': getattr(dyn.indicator_bank, 'unit', None),
                    'type': getattr(dyn.indicator_bank, 'type', None),
                    'conditions': None,
                    'kind': 'indicator',
                    'model': None,
                })

        temp_fields.sort(key=lambda x: (x.get('order') is None, x.get('order')))
        if section_type == 'repeat':
            if repeat_data is None:
                repeat_data = load_repeat_export_data(assignment_entity_status.id)
            temp_fields = expand_export_fields(temp_fields, repeat_data.get(section_model.id, []))
        section_data_for_export['fields_ordered'] = temp_fields

        section_nodes_by_id[section_model.id] = section_data_for_export
        ordered_section_ids.append(section_model.id)

    for section_id in ordered_section_ids:
        node = section_nodes_by_id.get(section_id)
        if not node:
            continue
        parent_id = node.get('parent_section_id')
        if parent_id and parent_id in section_nodes_by_id:
            section_nodes_by_id[parent_id]['subsections'].append(node)

    for section_id in ordered_section_ids:
        node = section_nodes_by_id.get(section_id)
        if not node or node.get('parent_section_id') is not None:
            continue
        page_id = node.get('page_id') if node.get('page_id') is not None else default_page_id
        if page_id not in sections_by_page:
            sections_by_page[page_id] = []
        sections_by_page[page_id].append(node)

    existing_data_processed_for_export = _load_existing_data_for_pdf_export(
        assignment_entity_status,
        form_template_for_export,
    )
    existing_data_processed_for_export.update(_repeat_pdf_values(repeat_data, assignment_entity_status))

    def _parse_hidden_ids_arg(arg_name):
        raw = (request.args.get(arg_name) or '').strip()
        if not raw:
            return set()
        out = set()
        for part in raw.split(','):
            part = (part or '').strip()
            if not part:
                continue
            if part.isdigit():
                try:
                    out.add(int(part))
                except (ValueError, TypeError):
                    continue
        return out

    hidden_section_ids_from_client = _parse_hidden_ids_arg('hidden_sections')
    hidden_field_ids_from_client = _parse_hidden_ids_arg('hidden_fields')

    def _filter_section_node(section_node):
        if not isinstance(section_node, dict):
            return None

        try:
            if section_node.get('id') in hidden_section_ids_from_client:
                return None
        except Exception as e:
            current_app.logger.debug("hidden section filter failed: %s", e)

        kept_fields = []
        for f in (section_node.get('fields_ordered') or []):
            if not isinstance(f, dict):
                continue
            try:
                if f.get('id') in hidden_field_ids_from_client:
                    continue
            except Exception as e:
                current_app.logger.debug("hidden field filter failed: %s", e)
            kept_fields.append(f)
        section_node['fields_ordered'] = kept_fields

        kept_children = []
        for child in (section_node.get('subsections') or []):
            kept = _filter_section_node(child)
            if kept is not None:
                kept_children.append(kept)
        section_node['subsections'] = kept_children
        return section_node

    filtered_sections_by_page = {}
    for page_id, root_sections in (sections_by_page or {}).items():
        kept_roots = []
        for sec in (root_sections or []):
            kept = _filter_section_node(sec)
            if kept is not None:
                kept_roots.append(kept)
        filtered_sections_by_page[page_id] = kept_roots
    sections_by_page = filtered_sections_by_page

    export_country_iso = None
    if country is not None:
        export_country_iso = getattr(country, 'iso3', None) or getattr(country, 'iso2', None)

    def _walk_sections_for_export(section_node):
        if not isinstance(section_node, dict):
            return
        fields = section_node.get('fields_ordered') or []
        if isinstance(fields, list):
            for f in fields:
                if isinstance(f, dict) and f.get('kind') == 'matrix':
                    item_key = f.get("export_value_key") or f"form_item_{f.get('id')}"
                    try:
                        apply_matrix_rows_for_pdf_export(
                            f,
                            existing_data_processed_for_export.get(item_key),
                            country_iso=export_country_iso,
                            assignment_entity_status=assignment_entity_status,
                        )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Failed to infer matrix rows for PDF: {e}",
                            exc_info=True,
                        )
        for child in section_node.get('subsections', []) or []:
            _walk_sections_for_export(child)

    for page_id, root_sections in (sections_by_page or {}).items():
        for sec in root_sections or []:
            _walk_sections_for_export(sec)

    if template_version:
        for page_id, root_sections in (sections_by_page or {}).items():
            for sec in root_sections or []:
                _enrich_matrix_export_data(
                    sec,
                    existing_data_processed_for_export,
                    template_version,
                    assignment_entity_status,
                )

    pages = list(form_template_for_export.pages) if form_template_for_export.is_paginated else [None]
    plugin_export_blocks = _plugin_export_blocks(assignment_entity_status)

    html_content = render_template(
        'forms/entry_form/export_pdf.html',
        plugin_export_blocks=plugin_export_blocks,
        assignment=assignment,
        assignment_display_name=assignment_display_name,
        country=country,
        country_display_name=country_display_name,
        entity_display_name=entity_display_name,
        aes=assignment_entity_status,
        form_template=form_template_for_export,
        sections_by_page=sections_by_page,
        pages=pages,
        existing_data=existing_data_processed_for_export,
        generated_at=utcnow(),
        get_localized_page_name=get_localized_page_name,
        matrix_cell_is_prefilled_highlight=matrix_cell_is_prefilled_highlight,
        matrix_pdf_layout_strategy=matrix_pdf_layout_strategy,
        matrix_pdf_longest_header_chars=matrix_pdf_longest_header_chars,
        matrix_pdf_landscape_flow=matrix_pdf_landscape_flow,
        matrix_pdf_vertical_header_mm=matrix_pdf_vertical_header_mm,
        matrix_portrait_column_widths_mm=matrix_portrait_column_widths_mm,
    )

    try:
        from weasyprint import HTML, CSS  # type: ignore
    except Exception as e:
        current_app.logger.error(f"WeasyPrint not available: {e}", exc_info=True)
        raise AssignmentPdfUnavailable(
            "PDF generation is not available on this deployment."
        ) from e

    static_dir = os.path.join(current_app.root_path, 'static')

    pdf_css_string = '''
        @page {
            size: A4;
            margin: 16mm 6mm 14mm 6mm;
            @bottom-right { content: "Page " counter(page); font-size: 10pt; color: #6b7280; }
        }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
            color: #111827;
            line-height: 1.5;
        }
        h1, h2, h3, h4 { color: #111827; margin: 0 0 8px 0; }
        h1 { font-size: 20pt; }
        h2 { font-size: 14pt; border-bottom: 2px solid #cc0000; padding-bottom: 4px; margin-top: 16px; margin-bottom: 12px; }
        .form-page-title { page-break-after: avoid; }
        h3 { font-size: 12pt; margin-top: 10px; margin-bottom: 8px; color: #374151; }
        h4 { font-size: 11pt; margin-top: 8px; margin-bottom: 6px; color: #374151; }
        .meta {
            color: #374151;
            font-size: 10pt;
            margin-bottom: 16px;
            padding: 8px;
            background: #f9fafb;
            border-left: 3px solid #cc0000;
        }
        .meta div { margin: 4px 0; }
        .field-flag {
            display: inline-block;
            margin-left: 8px;
            padding: 1px 6px;
            border-radius: 3px;
            font-size: 8pt;
            font-weight: 600;
            vertical-align: middle;
        }
        .field-flag-prefilled {
            background: #fef9c3;
            color: #854d0e;
            border: 1px solid #fde047;
        }
        .field-flag-imputed {
            background: #dbeafe;
            color: #1e40af;
            border: 1px solid #93c5fd;
        }
        .matrix-legend {
            margin: 0 0 8px 0;
            padding: 6px 8px;
            background: #f9fafb;
            border: 1px solid #e5e7eb;
            border-radius: 4px;
            font-size: 9pt;
            color: #374151;
            page-break-inside: avoid;
        }
        .matrix-field-flag {
            text-align: right;
            margin: 0 0 6px 0;
            page-break-inside: avoid;
        }
        .matrix-legend-item {
            display: flex;
            align-items: center;
            gap: 8px;
        }
        .matrix-legend-swatch {
            width: 14px;
            height: 14px;
            border: 1px solid #fef08a;
            background: #fefce8;
            border-radius: 2px;
            flex-shrink: 0;
        }
        .field-box-imputed {
            background: #eff6ff;
            border-color: #93c5fd;
        }
        .cell-prefilled {
            background: #fefce8 !important;
        }
        .cell-imputed {
            background: #eff6ff !important;
        }
        .field-value-prefilled {
            display: inline-block;
            background: #fefce8;
            border: 1px solid #fef08a;
            border-radius: 3px;
            padding: 2px 6px;
        }
        .field-value-imputed {
            display: inline-block;
            background: #eff6ff;
            border: 1px solid #93c5fd;
            border-radius: 3px;
            padding: 2px 6px;
        }
        .section {
            margin-bottom: 16px;
        }
        .section h2, .section h3, .section h4 {
            page-break-after: avoid;
        }
        .subsection {
            margin-left: 12px;
            padding-left: 10px;
            border-left: 2px solid #e5e7eb;
        }
        .section-empty-note {
            color: #6b7280;
            font-size: 10pt;
            font-style: italic;
            margin: 8px 0 0 0;
        }
        .form-note {
            margin: 8px 0;
            padding: 8px 12px;
            background: #f9fafb;
            border-left: 3px solid #9ca3af;
            border-radius: 0 4px 4px 0;
        }
        .form-note-heading {
            color: #111827;
            font-size: 10pt;
            font-weight: 600;
            margin: 0 0 4px 0;
            white-space: pre-wrap;
        }
        .form-note-body {
            color: #374151;
            font-size: 10pt;
            line-height: 1.25;
        }
        .form-note-body p {
            margin: 0;
        }
        .form-note-body ul, .form-note-body ol { margin: 4px 0 6px 1.2em; padding: 0; }
        .form-note-body li { margin: 2px 0; }
        .form-note-body a { color: #2563eb; text-decoration: underline; }
        .form-note-body strong, .form-note-body b { font-weight: 600; }

        .field-box {
            border: 1.5px solid #e5e7eb;
            border-radius: 4px;
            margin: 8px 0;
            page-break-inside: avoid;
            background: #ffffff;
        }
        .field-unlabeled {
            margin: 8px 0;
            border: none;
            background: transparent;
            page-break-inside: auto;
        }
        .field-content-unlabeled {
            padding: 0;
            min-height: 0;
        }
        .field-box-matrix {
            page-break-inside: auto;
        }
        /* Wide matrices (8–13 cols): squeeze into portrait via fixed layout + narrow columns */
        .field-box-matrix-wide.wide-matrix-portrait-compact,
        .field-unlabeled.field-box-matrix-wide.wide-matrix-portrait-compact {
            page-break-inside: auto;
        }
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-table {
            table-layout: fixed;
            width: 100%;
            font-size: 7pt;
        }
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-table th,
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-table td {
            padding: 2px 3px;
            font-size: 7pt;
            line-height: 1.25;
            overflow-wrap: anywhere;
            hyphens: auto;
            vertical-align: top;
        }
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-table th:first-child,
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-table td:first-child {
            min-width: 0;
            max-width: none;
        }
        .wide-matrix-portrait-compact .wide-matrix-compact .matrix-group-header {
            font-size: 6.5pt;
            padding: 2px 2px;
            text-align: center;
        }
        /* Wide matrices sit inside the field box. Drop the inner side padding
           so the grid can use the page width instead of being clipped on the right. */
        .field-box-matrix-wide .field-header {
            padding: 6px 6px;
        }
        .field-box-matrix-wide .field-content {
            padding: 4px 2px 6px 2px;
        }
        /* Wide matrices (14+ cols): landscape page, fitted to the content box.
           Scaling the table and hiding overflow clipped the last columns. */
        .field-box-matrix-wide.wide-matrix-landscape,
        .field-box-matrix-wide.wide-matrix-landscape-scale {
            page: wide;
            page-break-before: always;
            page-break-inside: auto;
        }
        /* Leave the landscape page only when the next field is not another
           landscape matrix. A following landscape matrix drops the forced
           break so it can use the room left on this page. */
        .field-box-matrix-wide.wide-matrix-landscape.wide-matrix-break-after,
        .field-box-matrix-wide.wide-matrix-landscape-scale.wide-matrix-break-after {
            break-after: page;
            page-break-after: always;
        }
        .field-box-matrix-wide.wide-matrix-landscape.wide-matrix-continue,
        .field-box-matrix-wide.wide-matrix-landscape-scale.wide-matrix-continue {
            break-before: auto;
            page-break-before: auto;
        }
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table {
            table-layout: fixed;
            width: 100%;
        }
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table {
            font-size: 6.5pt;
        }
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table th,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td {
            padding: 2px 2px;
            overflow-wrap: anywhere;
        }
        .field-box-matrix .matrix-table {
            page-break-inside: auto;
        }
        .field-box-matrix .matrix-table thead {
            display: table-header-group;
        }
        .field-box-matrix .matrix-table thead tr {
            page-break-inside: avoid;
            page-break-after: avoid;
        }
        .field-box-matrix .matrix-table tbody tr {
            page-break-inside: avoid;
        }
        .field-box-matrix .matrix-table td:first-child,
        .field-box-matrix .matrix-table th:first-child {
            min-width: 22mm;
            max-width: 34mm;
            vertical-align: top;
        }
        .field-box-matrix-wide.field-box-matrix .matrix-table td:first-child,
        .field-box-matrix-wide.field-box-matrix .matrix-table th:first-child {
            min-width: 0;
            max-width: none;
        }
        .matrix-group-header {
            background: #f3f4f6;
            color: #4b5563;
            font-weight: 600;
            text-align: center;
        }

        .field-filled {
            border-left: 4px solid #10b981;
        }

        .field-empty {
            border-left: 4px solid #d1d5db;
            background: #f9fafb;
        }

        .field-empty-required {
            border-left: 4px solid #ef4444;
            background: #fef2f2;
        }

        .field-empty-optional {
            border-left: 4px solid #d1d5db;
            background: #f9fafb;
        }

        .field-header {
            background: #f9fafb;
            padding: 8px 12px;
            border-bottom: 1px solid #e5e7eb;
            font-weight: 600;
        }

        .field-label {
            color: #111827;
            font-size: 11pt;
            display: block;
        }

        .field-unit {
            color: #6b7280;
            font-size: 9pt;
            font-weight: normal;
            font-style: italic;
        }

        .field-content {
            padding: 10px 12px;
            min-height: 20px;
        }

        .field-value {
            color: #111827;
            font-size: 10pt;
            word-wrap: break-word;
            display: block;
        }
        .field-value-multiline {
            line-height: 1.4;
        }

        .disaggregation-caption {
            font-size: 9pt;
            font-weight: 600;
            color: #374151;
            margin: 6px 0 4px 0;
            display: block;
        }

        .not-reported {
            color: #dc2626;
            font-size: 10pt;
            font-weight: 600;
            font-style: italic;
            display: block;
        }

        .not-reported-optional {
            color: #6b7280;
            font-size: 10pt;
            font-weight: 600;
            font-style: italic;
            display: block;
        }

        html[dir="rtl"] body {
            direction: rtl;
            font-family: "Tajawal", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
        }
        html[dir="rtl"] h1,
        html[dir="rtl"] h2,
        html[dir="rtl"] h3,
        html[dir="rtl"] h4,
        html[dir="rtl"] .meta,
        html[dir="rtl"] .field-header,
        html[dir="rtl"] .field-content,
        html[dir="rtl"] .field-value,
        html[dir="rtl"] .disaggregation-caption,
        html[dir="rtl"] .not-reported,
        html[dir="rtl"] .not-reported-optional {
            text-align: right;
            font-family: "Tajawal", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
        }
        html[dir="rtl"] .meta { border-left: none; border-right: 3px solid #cc0000; }
        html[dir="rtl"] .form-note { border-left: none; border-right: 3px solid #9ca3af; border-radius: 4px 0 0 4px; }
        html[dir="rtl"] .form-note-heading,
        html[dir="rtl"] .form-note-body { text-align: right; }
        html[dir="rtl"] .subsection { margin-left: 0; margin-right: 12px; padding-left: 0; padding-right: 10px; border-left: none; border-right: 2px solid #e5e7eb; }
        html[dir="rtl"] table th, html[dir="rtl"] table td {
            text-align: right;
            font-family: "Tajawal", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
        }

        .document-note {
            color: #6b7280;
            font-style: italic;
        }

        .table {
            width: 100%;
            border-collapse: collapse;
            margin: 8px 0;
            font-size: 9pt;
        }
        .table th, .table td {
            border: 1px solid #d1d5db;
            padding: 6px 8px;
        }
        .table th {
            background: #f3f4f6;
            text-align: left;
            font-weight: 600;
            color: #374151;
        }
        .table td {
            background: #ffffff;
        }
        .table tbody tr:nth-child(even) td {
            background: #f9fafb;
        }
        .table td.cell-tick {
            text-align: center;
        }
        /* Wide matrices (8+ columns): tighter cells */
        .wide-matrix-compact table.table,
        .wide-matrix-compact table.matrix-table {
            font-size: 7.5pt;
        }
        .wide-matrix-compact table.table th,
        .wide-matrix-compact table.table td,
        .wide-matrix-compact table.matrix-table th,
        .wide-matrix-compact table.matrix-table td {
            padding: 3px 4px;
            word-wrap: break-word;
            overflow-wrap: anywhere;
            hyphens: auto;
        }
        .wide-matrix-compact table.table th:first-child,
        .wide-matrix-compact table.table td:first-child,
        .wide-matrix-compact table.matrix-table th:first-child,
        .wide-matrix-compact table.matrix-table td:first-child {
            max-width: 28mm;
        }
        .wide-matrix-scale {
            width: 100%;
            overflow: hidden;
        }
        .wide-matrix-scale table.table {
            transform: scale(0.72);
            transform-origin: top left;
        }
        /* Matrix alignment — explicit classes; keep after generic table/RTL rules */
        html[dir="ltr"] .matrix-table thead th.matrix-row-header,
        html[dir="ltr"] .matrix-table thead th.matrix-col-header {
            text-align: left;
            hyphens: none;
        }
        html[dir="ltr"] .matrix-table thead th.matrix-group-header {
            text-align: center;
        }
        html[dir="ltr"] .matrix-table thead th.cell-tick,
        html[dir="ltr"] .matrix-table tbody td.cell-tick {
            text-align: center;
        }
        .matrix-table thead th.cell-calculated,
        .matrix-table tbody td.cell-calculated {
            font-weight: 700;
        }
        /* Region (group_by_column) grouping rows, mirroring the entry form. */
        .matrix-table tbody tr.matrix-group-row td {
            background-color: #f3f4f6;
            font-weight: 700;
            color: #374151;
        }
        html[dir="ltr"] .matrix-table tbody td.matrix-group-label { text-align: left; }
        html[dir="rtl"] .matrix-table tbody td.matrix-group-label { text-align: right; }
        html[dir="ltr"] .matrix-table tbody td.matrix-group-total-cell { text-align: right; }
        html[dir="rtl"] .matrix-table tbody td.matrix-group-total-cell { text-align: left; }
        html[dir="ltr"] .matrix-table tbody td.matrix-col-data,
        html[dir="ltr"] .matrix-table tbody td.matrix-column-total-cell,
        html[dir="ltr"] .matrix-table tbody td.matrix-row-total-cell,
        html[dir="ltr"] .matrix-table tbody td.matrix-grand-total-cell {
            text-align: right;
        }
        html[dir="ltr"] .matrix-table tbody td.matrix-row-label {
            text-align: left;
        }
        /* Member rows sit in from the group label so the two don't share an edge. */
        html[dir="ltr"] .matrix-table.matrix-table-grouped tbody td.matrix-row-label {
            padding-left: 4mm;
        }
        html[dir="rtl"] .matrix-table.matrix-table-grouped tbody td.matrix-row-label {
            padding-right: 4mm;
        }
        /* Tick cells also carry matrix-col-data, which is right-aligned above. */
        html[dir="ltr"] .matrix-table tbody td.matrix-col-data.cell-tick,
        html[dir="rtl"] .matrix-table tbody td.matrix-col-data.cell-tick,
        html[dir="ltr"] .matrix-table thead th.matrix-col-header.cell-tick,
        html[dir="rtl"] .matrix-table thead th.matrix-col-header.cell-tick {
            text-align: center;
            vertical-align: middle;
        }
        .tick-icon {
            display: inline-block;
            width: 12px;
            height: 12px;
            line-height: 0;
            vertical-align: middle;
        }
        .tick-icon svg {
            display: block;
            width: 12px;
            height: 12px;
        }
        html[dir="rtl"] .matrix-table thead th.matrix-row-header,
        html[dir="rtl"] .matrix-table thead th.matrix-col-header {
            text-align: right;
        }
        html[dir="rtl"] .matrix-table thead th.matrix-group-header {
            text-align: center;
        }
        html[dir="rtl"] .matrix-table tbody td.matrix-col-data,
        html[dir="rtl"] .matrix-table tbody td.matrix-column-total-cell,
        html[dir="rtl"] .matrix-table tbody td.matrix-row-total-cell,
        html[dir="rtl"] .matrix-table tbody td.matrix-grand-total-cell {
            text-align: left;
        }
        /* Landscape matrices: stand column labels on end (writing-mode is not
           laid out by WeasyPrint). The label is centered in the cell, then
           rotated about its own middle, so every heading — short or wrapped —
           shares the same centre. The per-line measure (--matrix-vhead) is
           short enough that a long name wraps onto a third line, and that
           block stays inside the row so it never meets the group bar. */
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table thead th.matrix-col-header,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table thead th.matrix-col-header {
            position: relative;
            overflow: hidden;
            vertical-align: middle;
            padding: 0;
            font-size: 6pt;
            text-align: center;
        }
        .field-box-matrix-wide.wide-matrix-landscape .matrix-col-header-label,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-col-header-label {
            position: absolute;
            left: 50%;
            top: 50%;
            width: var(--matrix-vhead, 15mm);
            transform: translate(-50%, -50%) rotate(-90deg);
            transform-origin: center center;
            white-space: normal;
            overflow-wrap: normal;
            hyphens: none;
            text-align: center;
            line-height: 1.15;
        }
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table td.matrix-col-data,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td.matrix-col-data,
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table td.matrix-column-total-cell,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td.matrix-column-total-cell,
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table td.matrix-row-total-cell,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td.matrix-row-total-cell,
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table td.matrix-grand-total-cell,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td.matrix-grand-total-cell {
            white-space: nowrap;
            overflow-wrap: normal;
            font-size: 6pt;
            padding: 1px 1px;
        }
        /* Row names keep a readable width; data columns share what remains.
           Wrap on spaces instead of splitting words to squeeze the column. */
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table th.matrix-row-header,
        .field-box-matrix-wide.wide-matrix-landscape .matrix-table td.matrix-row-label,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table th.matrix-row-header,
        .field-box-matrix-wide.wide-matrix-landscape-scale .matrix-table td.matrix-row-label {
            width: 36mm;
            overflow-wrap: normal;
            hyphens: none;
            white-space: normal;
        }
        @page wide {
            size: A4 landscape;
            margin: 12mm 6mm 12mm 6mm;
            @bottom-right { content: "Page " counter(page); font-size: 10pt; color: #6b7280; }
        }
        .page-break { page-break-before: always; }
    '''
    with suppress(Exception):
        pdf_css_string = pdf_css_string.replace('content: "Page "', f'content: "{_("Page")} "')
    pdf_css = CSS(string=pdf_css_string)

    pdf_buffer = io.BytesIO()
    HTML(string=html_content, base_url=static_dir).write_pdf(
        pdf_buffer,
        stylesheets=[pdf_css],
        optimize_images=True,
    )

    pdf_buffer.seek(0)
    filename = _make_assignment_pdf_download_name(
        entity_display_name or country_display_name,
        assignment_display_name or (assignment.template.name if assignment and assignment.template else None),
    )

    return pdf_buffer.getvalue(), filename


def _export_pdf_impl(aes_id):
    """Generate a high-quality PDF for an assignment using a print-optimized HTML template.

    Uses WeasyPrint (HTML to PDF) for faithful rendering with proper pagination and styles.
    """
    try:
        assignment_entity_status = AssignmentEntityStatus.query.options(
            db.joinedload(AssignmentEntityStatus.assigned_form).joinedload(AssignedForm.template)
        ).get_or_404(aes_id)

        from app.services.organization.authorization_service import AuthorizationService
        if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
            flash("You are not authorized to export data for this assignment and country.", "warning")
            return redirect(url_for("main.dashboard"))

        assignment = assignment_entity_status.assigned_form
        from app.services.imports.assignment_excel_access import assignment_uses_export_pdf
        if not assignment or not assignment_uses_export_pdf(assignment):
            flash("PDF export is not enabled for this assignment.", "warning")
            return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

        pdf_bytes, filename = build_assignment_pdf_bytes(assignment_entity_status)
        return send_file(
            io.BytesIO(pdf_bytes),
            download_name=filename,
            as_attachment=True,
            mimetype='application/pdf'
        )
    except AssignmentPdfUnavailable:
        return current_app.response_class(
            response="PDF generation is not available on this deployment.",
            status=503,
            mimetype='text/plain'
        )
    except Exception as e:
        current_app.logger.error(f"Error generating PDF for ACS {aes_id}: {e}", exc_info=True)
        flash("Failed to generate PDF.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))


def _export_excel_impl(aes_id):
    assignment_entity_status = AssignmentEntityStatus.query.options(
        db.joinedload(AssignmentEntityStatus.assigned_form).joinedload(AssignedForm.template)
    ).get_or_404(aes_id)

    from app.services.organization.authorization_service import AuthorizationService
    if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
         flash("You are not authorized to export data for this assignment and country.", "warning")
         return redirect(url_for("main.dashboard"))

    assignment = assignment_entity_status.assigned_form
    from app.utils.api.api_serialization import _country_for_aes
    country = _country_for_aes(assignment_entity_status)
    form_template_for_export = assignment.template

    from app.services.forms.variable_resolution_service import VariableResolutionService
    from app.models import FormTemplateVersion

    template_version = None
    resolved_variables = {}
    variable_configs = {}
    if form_template_for_export.published_version_id:
        template_version = FormTemplateVersion.query.get(form_template_for_export.published_version_id)
        if template_version:
            variable_configs = template_version.variables or {}
            resolved_variables = VariableResolutionService.resolve_variables(
                template_version,
                assignment_entity_status
            )

    sections_by_page = {}
    default_page_id = 0
    repeat_data = None
    repeat_sections = {}
    hidden_item_ids = _plugin_export_hidden_ids(assignment_entity_status)

    for section_model in form_template_for_export.sections.order_by(FormSection.order).all():
        if getattr(section_model, 'archived', False) is True:
            continue
        if section_model.section_type == 'repeat':
            if repeat_data is None:
                repeat_data = load_repeat_export_data(assignment_entity_status.id)
            if section_model.id in repeat_data:
                repeat_sections[section_model.id] = section_model
                continue
        page_id = section_model.page_id if section_model.page_id is not None else default_page_id
        if page_id not in sections_by_page:
            sections_by_page[page_id] = []

        section_display_name = getattr(section_model, 'display_name', None) or section_model.name
        if resolved_variables and section_display_name:
            try:
                section_display_name = VariableResolutionService.replace_variables_in_text(
                    section_display_name,
                    resolved_variables,
                    variable_configs
                )
            except Exception as e:
                current_app.logger.warning(
                    f"Error resolving variables in section name for section {section_model.id}: {e}",
                    exc_info=True
                )

        section_data_for_export = {'name': section_display_name, 'id': section_model.id, 'fields_ordered': []}
        temp_fields = []

        form_items = FormItem.query.filter_by(section_id=section_model.id, archived=False).order_by(FormItem.order).all()
        form_items = [item for item in form_items if item.id not in hidden_item_ids]
        if form_items:
            for form_item in form_items:
                display_label = getattr(form_item, 'display_label', None) or form_item.label
                if resolved_variables and display_label:
                    try:
                        display_label = VariableResolutionService.replace_variables_in_text(
                            display_label,
                            resolved_variables,
                            variable_configs
                        )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Error resolving variables in display_label for form_item {form_item.id}: {e}",
                            exc_info=True
                        )

                if form_item.is_indicator:
                    temp_fields.append({
                        'id': form_item.id, 'legacy_id': None, 'label': display_label,
                        'type': form_item.type, 'unit': form_item.unit, 'order': form_item.order,
                        'is_indicator': True, 'is_form_item': True, 'item_model': form_item
                    })
                elif form_item.is_question:
                    temp_fields.append({
                        'id': form_item.id, 'legacy_id': None, 'label': display_label,
                        'type': form_item.type, 'order': form_item.order,
                        'is_question': True, 'is_form_item': True, 'item_model': form_item
                    })
                elif form_item.is_document_field:
                    temp_fields.append({
                        'id': form_item.id, 'legacy_id': None, 'label': display_label,
                        'type': 'DOCUMENT', 'order': form_item.order, 'is_required': form_item.is_required,
                        'description': form_item.description, 'is_document': True, 'is_form_item': True, 'item_model': form_item
                    })
                elif getattr(form_item, 'item_type', None) == 'matrix' or getattr(form_item, 'is_matrix', False):
                    temp_fields.append({
                        'id': form_item.id, 'legacy_id': None, 'label': display_label,
                        'type': 'matrix', 'order': form_item.order,
                        'is_matrix': True, 'is_form_item': True, 'item_model': form_item
                    })

        temp_fields.sort(key=lambda x: x['order'])
        section_data_for_export['fields_ordered'] = temp_fields
        sections_by_page[page_id].append(section_data_for_export)

    existing_data_entries_for_export = FormData.query.filter_by(
        assignment_entity_status_id=assignment_entity_status.id
    ).all()
    existing_data_processed_for_export = {}
    for entry in existing_data_entries_for_export:
        if entry.form_item_id:
            item_key_suffix = f"form_item_{entry.form_item_id}"
            if entry.disagg_data:
                existing_data_processed_for_export[item_key_suffix] = entry.disagg_data
            else:
                existing_data_processed_for_export[item_key_suffix] = entry.value
    workbook = openpyxl.Workbook()

    IFRC_RED = "FFED1B2E"
    IFRC_DARK_RED = "FFAF0E1B"
    IFRC_LIGHT_GRAY = "FFF5F5F5"
    IFRC_MEDIUM_GRAY = "FFE0E0E0"
    IFRC_DARK_GRAY = "FF666666"
    IFRC_WHITE = "FFFFFFFF"
    IFRC_YELLOW = "FFFFF9E6"

    title_font = Font(name='Arial', size=16, bold=True, color=IFRC_DARK_RED)
    section_title_font = Font(name='Arial', size=14, bold=True, color=IFRC_DARK_RED)
    item_label_font = Font(name='Arial', size=12, bold=True, color=IFRC_DARK_GRAY)
    header_font = Font(name='Arial', size=11, bold=True, color=IFRC_WHITE)
    normal_font = Font(name='Arial', size=11, color=IFRC_DARK_GRAY)

    header_fill = PatternFill(start_color=IFRC_DARK_GRAY, end_color=IFRC_DARK_GRAY, fill_type='solid')
    section_fill = PatternFill(start_color=IFRC_LIGHT_GRAY, end_color=IFRC_LIGHT_GRAY, fill_type='solid')
    data_entry_fill = PatternFill(start_color=IFRC_YELLOW, end_color=IFRC_YELLOW, fill_type='solid')
    alternate_row_fill = PatternFill(start_color=IFRC_LIGHT_GRAY, end_color=IFRC_LIGHT_GRAY, fill_type='solid')

    no_border = Border(
        left=Side(style=None),
        right=Side(style=None),
        top=Side(style=None),
        bottom=Side(style=None)
    )
    disagg_border = Border(
        left=Side(style='thin', color=IFRC_DARK_GRAY),
        right=Side(style='thin', color=IFRC_DARK_GRAY),
        top=Side(style='thin', color=IFRC_DARK_GRAY),
        bottom=Side(style='thin', color=IFRC_DARK_GRAY)
    )

    center_align = Alignment(horizontal='center', vertical='center')
    left_align = Alignment(horizontal='left', vertical='center')

    pages = list(form_template_for_export.pages) if form_template_for_export.is_paginated else [None]
    first_sheet = True

    for page in pages:
        page_id = page.id if page else default_page_id
        sheet_name_raw = get_localized_page_name(page)

        invalid_chars = ['/', '\\', '?', '*', '[', ']']
        sheet_name = sheet_name_raw
        for char in invalid_chars:
            sheet_name = sheet_name.replace(char, '-')

        if len(sheet_name) > 31:
            sheet_name = sheet_name[:31]

        if first_sheet:
            data_sheet = workbook.active
            data_sheet.title = sheet_name
            first_sheet = False
        else:
            data_sheet = workbook.create_sheet(sheet_name)

            for row in range(1, 1000):
                data_sheet.row_dimensions[row].height = 17

        current_row = 1
        data_sheet.cell(row=current_row, column=1).value = f"Assignment: {form_template_for_export.name} - {assignment.period_name} for {country.name}"
        data_sheet.cell(row=current_row, column=1).font = title_font
        current_row += 2

        for section_data in sections_by_page.get(page_id, []):
            data_sheet.cell(row=current_row, column=1).value = section_data['name']
            data_sheet.cell(row=current_row, column=1).font = section_title_font
            current_row += 1

            for field_data in section_data['fields_ordered']:
                field_model = field_data['item_model']
                data_sheet.cell(row=current_row, column=2).value = f"{field_data['order']}. {field_data['label']}"
                data_sheet.cell(row=current_row, column=2).font = item_label_font
                current_row += 1
                col_offset = 3
                item_key = f"form_item_{field_data['id']}"

                if field_data.get('is_indicator'):
                    indicator = field_model
                    entry_data = existing_data_processed_for_export.get(item_key, {})
                    current_values = entry_data.get('values', {}) if isinstance(entry_data, dict) else {'value': entry_data}

                    allowed_modes = indicator.allowed_disaggregation_options if indicator.supports_disaggregation else ['total']

                    if indicator.type == 'Number':
                        for mode in allowed_modes:
                            mode_display = Config.DISAGGREGATION_MODES.get(mode, mode.title())
                            mode_cell = data_sheet.cell(row=current_row, column=col_offset, value=mode_display)
                            mode_cell.font = header_font
                            mode_cell.fill = header_fill
                            mode_cell.border = disagg_border
                            mode_cell.alignment = center_align
                            current_row += 1

                            if mode == 'total':
                                val_cell = data_sheet.cell(row=current_row, column=col_offset, value=current_values.get('total', current_values.get('value', '')))
                                val_cell.fill = data_entry_fill
                                val_cell.border = disagg_border
                                val_cell.number_format = '0'
                                current_row += 1

                            elif mode == 'sex':
                                headers = indicator.effective_sex_categories
                                for col, header in enumerate(headers, col_offset):
                                    data_sheet.cell(row=current_row, column=col).value = header
                                    data_sheet.cell(row=current_row, column=col).font = header_font
                                current_row += 1

                                for col, category in enumerate(headers, col_offset):
                                    val_key = category.lower().replace(' ', '_')
                                    val_cell = data_sheet.cell(row=current_row, column=col, value=current_values.get(val_key, ''))
                                    val_cell.fill = data_entry_fill
                                    val_cell.border = disagg_border
                                    val_cell.number_format = '0'
                                    data_sheet.row_dimensions[current_row].height = 17
                                current_row += 1

                            elif mode == 'age':
                                headers = indicator.effective_age_groups
                                for col, header in enumerate(headers, col_offset):
                                    data_sheet.cell(row=current_row, column=col).value = header
                                    data_sheet.cell(row=current_row, column=col).font = header_font
                                current_row += 1

                                for col, category in enumerate(headers, col_offset):
                                    val_key = category.lower().replace(' ', '_').replace('+', 'plus')
                                    val_cell = data_sheet.cell(row=current_row, column=col, value=current_values.get(val_key, ''))
                                    val_cell.fill = data_entry_fill
                                    val_cell.border = disagg_border
                                    val_cell.number_format = '0'
                                current_row += 1

                            elif mode == 'sex_age':
                                age_groups = indicator.effective_age_groups
                                sex_categories = indicator.effective_sex_categories

                                category_cell = data_sheet.cell(row=current_row, column=col_offset, value="Category")
                                category_cell.font = header_font
                                category_cell.fill = header_fill
                                category_cell.border = disagg_border
                                category_cell.alignment = center_align

                                for col, age in enumerate(age_groups, col_offset + 1):
                                    header_cell = data_sheet.cell(row=current_row, column=col, value=age)
                                    header_cell.font = header_font
                                    header_cell.fill = header_fill
                                    header_cell.border = disagg_border
                                    header_cell.alignment = center_align
                                current_row += 1

                                for sex in sex_categories:
                                    sex_cell = data_sheet.cell(row=current_row, column=col_offset, value=sex)
                                    sex_cell.font = header_font
                                    sex_cell.fill = header_fill
                                    sex_cell.border = disagg_border
                                    sex_cell.alignment = center_align

                                    for col, age in enumerate(age_groups, col_offset + 1):
                                        val_key = f"{sex.lower().replace(' ', '_')}_{age.lower().replace(' ', '_').replace('+', 'plus')}"
                                        val_cell = data_sheet.cell(row=current_row, column=col, value=current_values.get(val_key, ''))
                                        val_cell.fill = data_entry_fill
                                        val_cell.border = disagg_border
                                        val_cell.number_format = '0'
                                    current_row += 1

                            current_row += 1
                    else:
                                                    # Non-numeric indicators just get a single value cell
                                val_cell = data_sheet.cell(row=current_row, column=col_offset, value=current_values.get('value', ''))
                                val_cell.fill = data_entry_fill
                                val_cell.border = no_border
                                current_row += 2

                elif field_data.get('is_question'):
                    question = field_model
                    q_value = existing_data_processed_for_export.get(item_key, '')
                    if isinstance(q_value, (dict, list)):
                        q_value = json.dumps(q_value, ensure_ascii=False)
                    val_cell = data_sheet.cell(row=current_row, column=col_offset, value=q_value)
                    val_cell.fill = data_entry_fill
                    val_cell.border = no_border

                    if question.type == QuestionType.number:
                        val_cell.number_format = '0'
                    elif question.type == QuestionType.date and q_value:
                        with suppress(Exception):
                            val_cell.value = datetime.strptime(q_value, '%Y-%m-%d').date()
                            val_cell.number_format = 'yyyy-mm-dd'

                    if question.type in [QuestionType.single_choice, QuestionType.multiple_choice] and question.options:
                        options_list = [str(opt.get('value', opt) if isinstance(opt, dict) else opt) for opt in question.options]
                        options_str = ','.join([f'"{opt}"' for opt in options_list])
                        dv = DataValidation(type="list", formula1=f"={options_str}", allow_blank=True)
                        data_sheet.add_data_validation(dv)
                        dv.add(val_cell)

                    current_row += 2

                elif field_data.get('is_document'):
                    data_sheet.cell(row=current_row, column=col_offset, value="(Manage in Web Form)")
                    current_row += 2

                elif field_data.get('is_matrix'):
                    matrix_value = existing_data_processed_for_export.get(item_key, '')
                    if isinstance(matrix_value, (dict, list)):
                        matrix_value = json.dumps(matrix_value, ensure_ascii=False)
                    val_cell = data_sheet.cell(row=current_row, column=col_offset, value=matrix_value or '')
                    val_cell.fill = data_entry_fill
                    val_cell.border = no_border
                    current_row += 2

                current_row += 1

        data_sheet.column_dimensions['C'].width = 20
        for col_idx in range(1, data_sheet.max_column + 1):
            if get_column_letter(col_idx) != 'C':
                data_sheet.column_dimensions[get_column_letter(col_idx)].autosize = True

    ExcelService.add_repeat_worksheet(workbook, repeat_sections, repeat_data or {}, hidden_item_ids)
    plugin_blocks = _plugin_export_blocks(assignment_entity_status)
    if plugin_blocks:
        block_sheet = workbook.create_sheet(_unique_sheet_name(workbook, plugin_blocks[0]["title"] or _("Details")))
        block_row = 1
        for block in plugin_blocks:
            block_sheet.cell(row=block_row, column=1, value=block["title"]).font = section_title_font
            block_row += 1
            for column_index, column in enumerate(block["columns"], start=1):
                header_cell = block_sheet.cell(row=block_row, column=column_index, value=column)
                header_cell.font = header_font
                header_cell.fill = header_fill
            block_row += 1
            for row in block["rows"]:
                for column_index, cell in enumerate(row, start=1):
                    block_sheet.cell(row=block_row, column=column_index, value=cell).font = normal_font
                block_row += 1
            block_row += 1

    output = io.BytesIO()
    from app.utils.files.export_safety import sanitize_workbook
    sanitize_workbook(workbook)
    workbook.save(output)
    output.seek(0)
    filename = f"data_entry_{country.iso3}_{str(assignment.period_name).replace(' ', '_')}.xlsx"
    return send_file(output,
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    download_name=filename,
                    as_attachment=True)


def _import_excel_impl(aes_id):
    """Legacy Excel import endpoint (delegates to shared ExcelService).

    NOTE: This endpoint is maintained for backward compatibility and testing.
    New code should use excel.import_assignment_excel instead.
    """
    MAX_EXCEL_FILE_SIZE = 10 * 1024 * 1024

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)

    from app.services.organization.authorization_service import AuthorizationService
    if not AuthorizationService.can_edit_assignment(assignment_entity_status, current_user):
        flash("You are not authorized to import data for this assignment or it's not in an editable state.", "warning")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    excel_file = request.files.get('excel_file')
    if not excel_file or excel_file.filename == '':
        flash("No Excel file selected for import.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    if not excel_file.filename.lower().endswith('.xlsx'):
        flash("Invalid file type. Please upload a .xlsx file.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    file_size = excel_file.content_length
    if not file_size:  # werkzeug gives 0, not None, when the part has no Content-Length
        excel_file.seek(0, 2)
        file_size = excel_file.tell()
        excel_file.seek(0)

    if file_size > MAX_EXCEL_FILE_SIZE:
        flash(f"File size ({file_size / (1024*1024):.2f}MB) exceeds the maximum allowed size of 10MB.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    try:
        from app.utils.forms.advanced_validation import AdvancedValidator
        file_ext = os.path.splitext(excel_file.filename)[1].lower()
        is_valid_mime, detected_mime = AdvancedValidator.validate_mime_type(excel_file, [file_ext])
        if not is_valid_mime:
            current_app.logger.warning(f"Excel import MIME mismatch: claimed {file_ext}, detected {detected_mime}")
            flash("File content does not match its extension. Please upload a valid Excel file.", "danger")
            return redirect(url_for("assignments.view_assignment", aes_id=aes_id))
    except Exception as e:
        current_app.logger.warning(f"MIME validation error for Excel import: {e}", exc_info=True)
        flash("Unable to validate file type. Please try again.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    # SEC-2: malware scan before the workbook is parsed.
    scan_error = check_upload_safe(excel_file, label=excel_file.filename)
    if scan_error:
        flash(scan_error, "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    try:
        workbook = ExcelService.load_workbook(excel_file)
    except ValueError as exc:
        flash("An error occurred. Please try again.", "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    result = ExcelService.import_assignment_data(assignment_entity_status, workbook)
    if result['success']:
        if result.get('errors'):
            error_msg = f"Excel import completed with {result['updated_count']} values saved. Errors: {', '.join(result['errors'][:5])}"
            if len(result['errors']) > 5:
                error_msg += f" (and {len(result['errors']) - 5} more)"
            flash(error_msg, "warning")
        else:
            flash(f"Excel import completed: {result['updated_count']} values saved.", "success")
    else:
        error_msg = f"Excel import failed: {', '.join(result.get('errors', [])[:5])}"
        if len(result.get('errors', [])) > 5:
            error_msg += f" (and {len(result.get('errors', [])) - 5} more)"
        flash(error_msg, "danger")

    return redirect(url_for("assignments.view_assignment", aes_id=aes_id))
