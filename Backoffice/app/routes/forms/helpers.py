"""Shared helper functions for the forms blueprint.

Extracted from the monolithic forms.py for maintainability.
"""
from __future__ import annotations

from contextlib import suppress
import json
import math

from flask import current_app, render_template
from sqlalchemy.orm import joinedload

from app.models import (
    AssignmentEntityStatus,
    db,
    FormData, FormItem, DynamicIndicatorData,
    SubmittedDocument,
)
from app.models.enums import AssignmentEntityStatusValue
from app.services.assignments.completion_service import (
    AssignmentCompletionService,
    _scalar_value_is_filled,
    disagg_payload_has_reported_value,
)
from app.services.forms.processing_service import (
    _create_dynamic_indicator_object,
    slugify_age_group,
)
from app.utils.forms.form_localization import (
    get_localized_indicator_definition,
    get_localized_indicator_type,
    get_localized_indicator_unit,
    get_translation_key,
)
from config import Config as AppConfig

# After the first save, the entry form shows reported values only — not
# unused prefilled payloads or field-config defaults. Prior-round references
# are still attached so unchanged matrix cells stay highlighted.
_STATUSES_WITH_SAVED_DATA = frozenset({
    AssignmentEntityStatusValue.in_progress.value,
    AssignmentEntityStatusValue.requires_revision.value,
    AssignmentEntityStatusValue.sent_for_review.value,
    AssignmentEntityStatusValue.submitted.value,
    AssignmentEntityStatusValue.approved.value,
    AssignmentEntityStatusValue.cancelled.value,
})


def assignment_shows_suggested_values(assignment_entity_status) -> bool:
    """True when unused prefilled/default values should appear on the entry form.

    Suggestions are for an unsaved assignment (pending). Once the assignment has
    been saved, submitted, or otherwise moved out of pending, only reported
    (saved) values are shown.
    """
    status = getattr(assignment_entity_status, 'status', None)
    value = getattr(status, 'value', status)
    if value is None:
        return True
    return str(value).strip() not in _STATUSES_WITH_SAVED_DATA


def apply_carry_forward_suggestions(existing_data, assignment_entity_status, carry_forward_items):
    """Attach prior-round references, and fill blank fields only before the first save.

    Saved submissions keep their stored values. Prior-round references are still
    resolved so matrix cells that are unchanged from the source stay highlighted.
    The review notice is only for an unsaved assignment, so saved forms do not
    get the ``_is_carry_forward`` flag.
    """
    if existing_data is None:
        existing_data = {}
    if not carry_forward_items:
        return existing_data

    from app.services.forms.carry_forward_service import CarryForwardService

    show_suggestions = assignment_shows_suggested_values(assignment_entity_status)
    if show_suggestions:
        cf_results = CarryForwardService.resolve_for_aes(
            assignment_entity_status, carry_forward_items
        )
        for item_id, result in cf_results.items():
            field_key = f'field_value[{item_id}]'
            if field_key in existing_data:
                continue
            existing_data[field_key] = (
                result['disagg_data'] if result.get('is_matrix') else result.get('value')
            )
            existing_data[f'{field_key}_is_prefilled'] = True
            # Only fields filled from the prior round get the review notice; a
            # field that already had its own data keeps none.
            existing_data[f'{field_key}_is_carry_forward'] = True

    cf_refs = CarryForwardService.resolve_references_for_aes(
        assignment_entity_status, carry_forward_items
    )
    for item_id, result in cf_refs.items():
        ref_data = result['disagg_data'] if result.get('is_matrix') else result.get('value')
        if ref_data is None:
            continue
        existing_data[f'field_value[{item_id}]_carry_forward_ref'] = ref_data

    return existing_data


def debug_numeric_value(logger, context, field_id, field_type, value, processed_value):
    """Helper function to log numeric value processing"""
    logger.debug("[NUMERIC DEBUG] %s", context)
    logger.debug("  Field ID: %s", field_id)
    logger.debug("  Field Type: %s", field_type)
    logger.debug("  Original Value: %s (type: %s)", value, type(value))
    logger.debug("  Processed Value: %s (type: %s)", processed_value, type(processed_value))


def process_numeric_value(value):
    """Process a numeric value, ensuring proper handling of None and invalid values.

    Commas are treated as thousands separators (``"1,000"`` -> ``1000``), not as
    decimal marks. Booleans and non-finite numbers (``nan``/``inf``) are rejected.
    """
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, str):
        value_str = value.strip()
        if value_str.lower() in ('none', 'null', 'undefined', ''):
            return None

        clean_value = value_str.replace(',', '').replace(' ', '').replace('\u00A0', '').replace('\u202F', '')
        if not clean_value:
            return None

        try:
            if '.' in clean_value or 'e' in clean_value.lower():
                parsed = float(clean_value)
                return parsed if math.isfinite(parsed) else None
            return int(clean_value)
        except (ValueError, TypeError):
            return None

    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value

    return None


def _entry_has_reported_scalar(entry) -> bool:
    """True when ``entry.value`` holds a reported scalar (``0`` counts, blank does not)."""
    value = getattr(entry, 'value', None)
    return value is not None and str(value).strip() != ""


def process_existing_data_for_template(data_entry, *, include_prefilled=True):
    """Process existing data entry for template rendering using the new structure.
    Be tolerant to lightweight placeholder objects (e.g., TempEntry) by using getattr with defaults.

    When include_prefilled is False (assignment already saved), skip prefilled_*
    fallbacks so the form shows only reported (saved) values.
    """
    if not data_entry:
        return ""

    data_not_available = getattr(data_entry, 'data_not_available', False)
    not_applicable = getattr(data_entry, 'not_applicable', False)

    if data_not_available:
        return "data_not_available"
    elif not_applicable:
        return "not_applicable"

    def _with_scalar_if_disability_only(disagg_payload, scalar_value):
        """Heal disability-only disagg so a sibling scalar value still shows in the form.

        FDRS import historically wrote ``value=4160`` plus
        ``disagg_data={mode:total, values:{disability:...}}``. The loader prefers
        disagg_data, which hid the scalar. Mirror FormItemProcessor storage by
        injecting ``values.total`` when no headline/breakdown is present.
        """
        if not isinstance(disagg_payload, dict):
            return disagg_payload
        values = disagg_payload.get('values')
        if not isinstance(values, dict) or 'disability' not in values:
            return disagg_payload
        if values.get('total') is not None and str(values.get('total')).strip() != '':
            return disagg_payload
        direct = values.get('direct')
        if isinstance(direct, dict) and len(direct) > 0:
            return disagg_payload
        if direct is not None and not isinstance(direct, (dict, bool)) and str(direct).strip() != '':
            return disagg_payload
        skip = {'disability', 'indirect', 'direct', 'total'}
        for key, val in values.items():
            if key in skip or isinstance(val, bool):
                continue
            if isinstance(val, dict):
                if val:
                    return disagg_payload
                continue
            if val is not None and str(val).strip() != '':
                return disagg_payload
        if scalar_value is None or str(scalar_value).strip() == '':
            return disagg_payload
        merged_values = dict(values)
        merged_values['total'] = str(scalar_value).strip()
        return {**disagg_payload, 'values': merged_values}

    disagg_data = getattr(data_entry, 'disagg_data', None)
    if disagg_data is not None:
        return _with_scalar_if_disability_only(disagg_data, getattr(data_entry, 'value', None))

    # A reported scalar always beats suggested (prefilled / imputed) payloads,
    # matching ``_process_form_data_entry`` which treats it as "reported".
    if _entry_has_reported_scalar(data_entry):
        return getattr(data_entry, 'value', None)

    if include_prefilled:
        prefilled_disagg_data = getattr(data_entry, 'prefilled_disagg_data', None)
        if prefilled_disagg_data is not None:
            return _with_scalar_if_disability_only(
                prefilled_disagg_data, getattr(data_entry, 'prefilled_value', None)
            )
    imputed_disagg_data = getattr(data_entry, 'imputed_disagg_data', None)
    if imputed_disagg_data is not None:
        return _with_scalar_if_disability_only(
            imputed_disagg_data, getattr(data_entry, 'imputed_value', None)
        )

    if include_prefilled:
        prefilled_value = getattr(data_entry, 'prefilled_value', None)
        if prefilled_value is not None:
            return prefilled_value

    imputed_value = getattr(data_entry, 'imputed_value', None)
    if imputed_value is not None:
        if isinstance(imputed_value, str):
            s = imputed_value.strip()
            if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
                try:
                    imputed_value = json.loads(s)
                except (json.JSONDecodeError, ValueError, TypeError):
                    imputed_value = s[1:-1]
            elif len(s) >= 2 and s[0] == "'" and s[-1] == "'":
                imputed_value = s[1:-1]
        return imputed_value

    return ""


def availability_flag_key(
    item_id, suffix: str, *, is_indicator: bool, is_matrix: bool
) -> str:
    """Key for a field's ``not_applicable`` / ``data_not_available`` flag in existing data.

    Single source of truth shared by the loader (``_process_form_data_entry``) and
    ``calculate_section_completion_status`` so the two can never drift apart.
    """
    if is_indicator:
        return f'indicator_{item_id}_{suffix}'
    if is_matrix:
        return f'matrix_{item_id}_{suffix}'
    return f'question_{item_id}_{suffix}'


def _process_form_data_entry(entry, form_item, *, include_prefilled=True):
    """Process a single FormData/PublicFormData entry into existing_data_processed updates.
    Shared logic for _load_existing_data_for_assignment and _load_existing_data_for_public_submission.
    Returns dict of key-value pairs to merge into existing_data_processed.

    include_prefilled: when False, unused prefilled_* payloads are omitted so a
    saved assignment renders only reported values.
    """
    key = f'field_value[{entry.form_item_id}]'
    data_not_available = entry.data_not_available if entry.data_not_available is not None else False
    not_applicable = entry.not_applicable if entry.not_applicable is not None else False

    result = {}

    item_type = form_item.item_type or ''

    def _checkbox_key(suffix):
        return availability_flag_key(
            entry.form_item_id,
            suffix,
            is_indicator=bool(form_item.is_indicator),
            is_matrix=item_type == 'matrix',
        )

    if data_not_available:
        result[_checkbox_key('data_not_available')] = True
    if not_applicable:
        result[_checkbox_key('not_applicable')] = True

    if not data_not_available and not not_applicable:
        has_reported = (
            _entry_has_reported_scalar(entry)
            or (getattr(entry, "disagg_data", None) is not None)
        )
        has_prefilled = include_prefilled and (
            (getattr(entry, "prefilled_value", None) is not None)
            or (getattr(entry, "prefilled_disagg_data", None) is not None)
        )
        has_imputed = (
            (getattr(entry, "imputed_value", None) is not None)
            or (getattr(entry, "imputed_disagg_data", None) is not None)
        )
        if item_type == 'matrix' or item_type.startswith('plugin_'):
            dd = getattr(entry, "disagg_data", None)
            dd_source = "reported"
            if dd is None and include_prefilled:
                dd = getattr(entry, "prefilled_disagg_data", None)
                dd_source = "prefilled"
            if dd is None:
                dd = getattr(entry, "imputed_disagg_data", None)
                if dd is not None:
                    dd_source = "imputed"
            if dd is not None:
                result[key] = dd
                if dd_source == "prefilled":
                    result[f'{key}_is_prefilled'] = True
                elif dd_source == "imputed":
                    result[f'{key}_is_imputed'] = True
            else:
                result[key] = {}
        else:
            if has_reported or has_prefilled or has_imputed:
                result[key] = process_existing_data_for_template(
                    entry, include_prefilled=include_prefilled
                )
                if (not has_reported) and has_prefilled:
                    result[f'{key}_is_prefilled'] = True
                elif (not has_reported) and (not has_prefilled) and has_imputed:
                    result[f'{key}_is_imputed'] = True

    return result


def _load_existing_data_for_assignment(assignment_entity_status, form_template=None):
    """Load and process existing FormData and DynamicIndicatorData for an assignment.
    Returns existing_data_processed dict keyed by field_value[<id>].
    ``form_template`` is unused; it stays optional for call-site compatibility.
    Matrix fields are handled inline during the FormData loop (item_type == 'matrix').
    """
    existing_data_entries = (
        FormData.query
        .filter_by(assignment_entity_status_id=assignment_entity_status.id)
        .options(joinedload(FormData.form_item))
        .all()
    )
    existing_data_processed = {}
    include_prefilled = assignment_shows_suggested_values(assignment_entity_status)
    for entry in existing_data_entries:
        if entry.form_item_id:
            form_item = entry.form_item
            if not form_item:
                current_app.logger.warning(
                    f"[DATA_LOADING] FormItem not found for form_item_id={entry.form_item_id}"
                )
                continue
            existing_data_processed.update(
                _process_form_data_entry(
                    entry, form_item, include_prefilled=include_prefilled
                )
            )

    dynamic_data_entries = (
        DynamicIndicatorData.query
        .filter_by(assignment_entity_status_id=assignment_entity_status.id)
        .options(joinedload(DynamicIndicatorData.indicator_bank))
        .all()
    )
    for dynamic_data_entry in dynamic_data_entries:
        existing_data_processed.update(existing_data_for_dynamic_assignment(dynamic_data_entry))

    return existing_data_processed


def existing_data_for_dynamic_assignment(dynamic_assignment) -> dict:
    """Build existing_data entries for rendering one saved dynamic indicator."""
    existing_data = {}
    dynamic_key = f'field_value[dynamic_{dynamic_assignment.id}]'
    if dynamic_assignment.disagg_data:
        existing_data[dynamic_key] = dynamic_assignment.disagg_data
    else:
        existing_data[dynamic_key] = dynamic_assignment.value
    if dynamic_assignment.data_not_available:
        existing_data[f'dynamic_{dynamic_assignment.id}_data_not_available'] = True
    if dynamic_assignment.not_applicable:
        existing_data[f'dynamic_{dynamic_assignment.id}_not_applicable'] = True
    return existing_data


def render_dynamic_indicator_item_html(
    dynamic_assignment,
    section,
    assignment_entity_status,
    *,
    can_edit: bool = True,
) -> str:
    """Render the HTML partial for one saved dynamic indicator assignment."""
    dynamic_field = _create_dynamic_indicator_object(dynamic_assignment, section)

    template_structure = None
    if assignment_entity_status and getattr(assignment_entity_status, 'assigned_form', None):
        template_structure = assignment_entity_status.assigned_form.template
    if not template_structure and getattr(section, 'template', None):
        template_structure = section.template
    if not template_structure:
        template_structure = type('TemplateStructure', (), {'display_order_visible': True})()

    return render_template(
        'forms/entry_form/partials/dynamic_indicator_item.html',
        field=dynamic_field,
        section=section,
        existing_data=existing_data_for_dynamic_assignment(dynamic_assignment),
        template_structure=template_structure,
        config=AppConfig,
        can_edit=can_edit,
        translation_key=get_translation_key(),
        get_localized_indicator_definition=get_localized_indicator_definition,
        get_localized_indicator_type=get_localized_indicator_type,
        get_localized_indicator_unit=get_localized_indicator_unit,
        isinstance=isinstance,
        json=json,
        hasattr=hasattr,
        slugify_age_group=slugify_age_group,
    )


def _load_existing_data_for_public_submission(submission):
    """Load and process existing form data entries for a public submission.
    Returns existing_data_processed dict.
    """
    existing_data_processed = {}
    entries = [e for e in submission.data_entries.all() if e.form_item_id]
    if not entries:
        return existing_data_processed

    # One query for all referenced items instead of one lookup per entry.
    item_ids = {e.form_item_id for e in entries}
    form_items_by_id = {
        fi.id: fi for fi in FormItem.query.filter(FormItem.id.in_(item_ids)).all()
    }
    for entry in entries:
        form_item = form_items_by_id.get(entry.form_item_id)
        if not form_item:
            current_app.logger.warning(
                f"FormItem {entry.form_item_id} not found for public submission {submission.id}"
            )
            continue
        existing_data_processed.update(_process_form_data_entry(entry, form_item))
    return existing_data_processed


def _group_documents_by_field(docs) -> dict:
    """Map ``field_value[<form_item_id>]`` to one document or a list (input order kept)."""
    grouped = {}
    for doc in docs:
        if not doc.form_item_id:
            continue
        key = f'field_value[{doc.form_item_id}]'
        current = grouped.get(key)
        if current is None:
            grouped[key] = doc
        elif isinstance(current, list):
            current.append(doc)
        else:
            grouped[key] = [current, doc]
    return grouped


def _prepare_submitted_documents_for_template(submission):
    """Prepare submitted documents dict for entry_form.html.
    Returns dict mapping field keys to single doc or list of docs (most recent first).
    """
    docs = submission.submitted_documents.order_by(SubmittedDocument.uploaded_at.desc()).all()
    SubmittedDocument.hydrate_for_entry_stream(docs)
    return _group_documents_by_field(docs)


def map_unified_item_to_original(item_id, item_type):
    """Map a unified item ID to the FormItem.

    Args:
        item_id: The unified item ID from FormItem
        item_type: The FormItemType (indicator, question, document_field)

    Returns:
        tuple: (FormItem instance, item_id) or (None, None) if not found
    """
    if item_id is None:
        return (None, None)

    try:
        if isinstance(item_id, str):
            item_id = int(item_id)
        elif isinstance(item_id, bool) or not isinstance(item_id, int):
            return (None, None)
    except (ValueError, TypeError):
        return (None, None)

    if not item_type:
        return (None, None)

    try:
        form_item = FormItem.query.filter_by(id=item_id, item_type=item_type).first()
        return (form_item, item_id) if form_item else (None, None)
    except Exception as e:  # SQLAlchemy/DB errors - keep broad for DB layer
        current_app.logger.warning("map_unified_item_to_original DB error: %s", e, exc_info=True)
        # A failed statement leaves the session unusable until rolled back.
        with suppress(Exception):
            db.session.rollback()
        return (None, None)


def calculate_assignment_completion_rate(assignment_entity_status_id, template_id, version_id):
    """Return persisted assignment completion rate (refreshes when not yet stored)."""
    del template_id, version_id  # kept for call-site compatibility
    aes = db.session.get(AssignmentEntityStatus, assignment_entity_status_id)
    if not aes:
        return 0.0
    return AssignmentCompletionService.stored_rate_for(aes)


def build_entry_form_features(all_sections, form_template=None, assigned_form=None):
    """Build ``window.__formFeatures`` flags for conditional JS module loading.

    Section-level features (repeat, dynamic indicators) are detected via
    ``section_type``. Field-level features (matrix, documents, calculated lists)
    are detected by scanning ``fields_ordered`` on each section.

    Matrix list-library items carry ``lookup_list_id`` but are handled by
    ``matrix-handler.js``, so they are excluded from ``calculatedLists``.
    """
    section_types = {getattr(s, 'section_type', None) for s in (all_sections or [])}

    def _iter_fields():
        for section in (all_sections or []):
            for field in getattr(section, 'fields_ordered', []) or []:
                if field:
                    yield field

    fields = list(_iter_fields())

    has_matrix_fields = any(getattr(f, 'item_type', None) == 'matrix' for f in fields)
    has_document_fields = any(getattr(f, 'item_type', None) == 'document_field' for f in fields)
    has_calculated_list_fields = any(
        getattr(f, 'lookup_list_id', None) and getattr(f, 'item_type', None) != 'matrix'
        for f in fields
    )

    enable_export_pdf = bool(getattr(assigned_form, 'enable_export_pdf', False)) if assigned_form else False
    has_discussion_section = 'discussion' in section_types
    enable_discussion = bool(getattr(form_template, 'enable_discussion', False)) if form_template else False
    from app.services.imports.assignment_excel_access import resolve_assignment_excel_ui
    excel_ui = resolve_assignment_excel_ui(assigned_form)

    return {
        'matrix': has_matrix_fields,
        'repeat': 'repeat' in section_types,
        'dynamicIndicators': 'dynamic_indicators' in section_types,
        'documents': has_document_fields,
        'calculatedLists': has_calculated_list_fields,
        'pdfExport': enable_export_pdf,
        'excelExport': bool(excel_ui['mode']),
        'excelMode': excel_ui['mode'],
        'excelShowExport': excel_ui['show_export'],
        'excelShowImport': excel_ui['show_import'],
        'discussion': enable_discussion or has_discussion_section,
    }


def _field_availability_keys(field) -> tuple[str, str]:
    """``(not_applicable_key, data_not_available_key)`` for a field in existing data."""
    dynamic_id = getattr(field, 'dynamic_assignment_id', None)
    if dynamic_id is not None:
        return (
            f"dynamic_{dynamic_id}_not_applicable",
            f"dynamic_{dynamic_id}_data_not_available",
        )
    kwargs = {
        'is_indicator': bool(field.is_indicator),
        'is_matrix': getattr(field, 'is_matrix', False) is True
        or getattr(field, 'item_type', None) == 'matrix',
    }
    return (
        availability_flag_key(field.id, 'not_applicable', **kwargs),
        availability_flag_key(field.id, 'data_not_available', **kwargs),
    )


def _iter_section_completion_statuses(
    all_sections,
    existing_data_processed,
    existing_submitted_documents_dict,
    skip_field_ids,
):
    """Yield ``(section, status)`` for every section, in input order."""
    skip_ids = set(skip_field_ids or ())
    for section in all_sections:
        if getattr(section, 'section_type', None) == 'discussion':
            yield section, 'N/A'
            continue
        total_items_in_section = 0
        filled_items_count = 0
        for field in (getattr(section, 'fields_ordered', None) or []):
            if hasattr(field, 'field_type_for_js') and field.field_type_for_js.lower() in ('blank', 'image'):
                continue
            if getattr(field, 'is_image', False):
                continue
            field_config = getattr(field, 'config', None) or {}
            if field_config.get('exclude_from_completion_rate'):
                continue
            if getattr(field, 'id', None) in skip_ids:
                continue

            total_items_in_section += 1

            dynamic_id = getattr(field, 'dynamic_assignment_id', None)
            if dynamic_id is not None:
                item_key = f"field_value[dynamic_{dynamic_id}]"
            else:
                item_key = f"field_value[{field.id}]"
            not_applicable_key, data_not_available_key = _field_availability_keys(field)

            # "Not applicable" and "data not available" both count as answered,
            # mirroring ``form_data_entry_is_filled`` used for the stored rate.
            if (
                existing_data_processed.get(not_applicable_key)
                or existing_data_processed.get(data_not_available_key)
            ):
                filled_items_count += 1
            elif field.is_document_field:
                if item_key in existing_submitted_documents_dict:
                    filled_items_count += 1
            else:
                entry_data = existing_data_processed.get(item_key)
                if entry_data is not None:
                    if field.field_type_for_js == 'CHECKBOX':
                        if entry_data == 'true' or entry_data is True:
                            filled_items_count += 1
                    elif isinstance(entry_data, dict):
                        if disagg_payload_has_reported_value(entry_data):
                            filled_items_count += 1
                    elif _scalar_value_is_filled(entry_data):
                        filled_items_count += 1

        if total_items_in_section == 0:
            yield section, 'N/A'
        elif filled_items_count == 0:
            yield section, 'Not Started'
        elif filled_items_count < total_items_in_section:
            yield section, 'in_progress'
        else:
            yield section, 'Completed'


def calculate_section_completion_status(
    all_sections,
    existing_data_processed,
    existing_submitted_documents_dict,
    skip_field_ids: set[int] | None = None,
):
    """Calculate completion status for sections, keyed by section name (template format).

    Names are not guaranteed unique; use ``calculate_section_completion_status_by_id``
    when each section must keep its own status.
    """
    return {
        section.name: status
        for section, status in _iter_section_completion_statuses(
            all_sections,
            existing_data_processed,
            existing_submitted_documents_dict,
            skip_field_ids,
        )
    }


def calculate_section_completion_status_by_id(
    all_sections,
    existing_data_processed,
    existing_submitted_documents_dict,
    skip_field_ids: set[int] | None = None,
):
    """Like ``calculate_section_completion_status`` but keyed by ``str(section.id)``."""
    return {
        str(section.id): status
        for section, status in _iter_section_completion_statuses(
            all_sections,
            existing_data_processed,
            existing_submitted_documents_dict,
            skip_field_ids,
        )
    }


def build_submitted_documents_dict(assignment_entity_status_id):
    """Build the field_value-keyed submitted-documents map used by section status logic."""
    # The entry form is rendered with ``stream_template``: the ORM session is gone by the
    # time Jinja iterates, so the uploader shown on each document card must be loaded here.
    submitted_docs = (
        SubmittedDocument.query.options(*SubmittedDocument.entry_stream_load_options())
        .filter_by(assignment_entity_status_id=assignment_entity_status_id)
        .order_by(SubmittedDocument.uploaded_at.desc())
        .all()
    )
    SubmittedDocument.hydrate_for_entry_stream(submitted_docs)
    return _group_documents_by_field(submitted_docs)


def parse_csv_id_set(raw: str | None) -> set[int]:
    """Parse comma-separated numeric ids (FormItem / FormSection ids from the client)."""
    if not raw or not str(raw).strip():
        return set()
    out: set[int] = set()
    for part in str(raw).split(','):
        part = part.strip()
        if part.isascii() and part.isdigit():
            out.add(int(part))
    return out


def compute_entry_form_progress_metrics(
    assignment_entity_status,
    form_template,
    all_sections,
    *,
    hidden_field_ids: set[int] | None = None,
    hidden_section_ids: set[int] | None = None,
):
    """Reload saved assignment data and return completion rate + section statuses for the UI."""
    existing_data_processed = _load_existing_data_for_assignment(
        assignment_entity_status, form_template
    )
    existing_submitted_documents_dict = build_submitted_documents_dict(
        assignment_entity_status.id
    )
    from app.utils.documents.assignment_document_carryover import merge_carryover_into_submitted_documents_dict

    merge_carryover_into_submitted_documents_dict(
        existing_submitted_documents_dict,
        assignment_entity_status,
        all_sections,
    )
    skip_field_ids = set(hidden_field_ids or ())
    published_version_id = getattr(form_template, 'published_version_id', None)
    if getattr(assignment_entity_status, 'id', None) and published_version_id:
        skip_field_ids |= AssignmentCompletionService._empty_option_list_ids_for_assignment(
            assignment_entity_status.id,
            form_template.id,
            published_version_id,
        )
    section_statuses = calculate_section_completion_status_by_id(
        all_sections or [],
        existing_data_processed,
        existing_submitted_documents_dict,
        skip_field_ids=skip_field_ids,
    )

    completion_rate = 0.0
    if getattr(assignment_entity_status, 'id', None):
        completion_rate = AssignmentCompletionService.refresh_and_persist(
            assignment_entity_status.id
        )

    from app.services.assignments.page_submission_service import (
        is_page_submission_enabled,
        page_progress_counts,
        page_workflow_statuses,
        section_workflow_from_pages,
    )

    workflow_statuses = {}
    page_statuses = {}
    pages_submitted_count = 0
    pages_total_count = 0
    aes_id = getattr(assignment_entity_status, 'id', None)
    if is_page_submission_enabled(assignment_entity_status) and aes_id:
        page_statuses = page_workflow_statuses(aes_id, all_sections)
        workflow_statuses = section_workflow_from_pages(aes_id, all_sections)
        pages_submitted_count, pages_total_count = page_progress_counts(aes_id, all_sections)

    return {
        'completion_rate': completion_rate,
        'section_statuses': section_statuses,
        'section_workflow_statuses': workflow_statuses,
        'page_workflow_statuses': page_statuses,
        'pages_submitted_count': pages_submitted_count,
        'pages_total_count': pages_total_count,
    }


def entry_form_is_stale(form_template, posted_version_id) -> bool:
    """Serialise a data-entry save against a deploy and report whether the form is outdated.

    The share lock on the template row makes a concurrent deploy (which takes the row
    exclusively) wait until this save commits, so the deploy's remap sees the saved rows.
    If a deploy finished first, the form the user filled in belongs to a version that is no
    longer live and its field ids would not match anything: the save must be refused rather
    than silently dropped. A missing value (older cached page) is accepted for compatibility.

    The lock is held until the surrounding transaction ends, so callers must commit or roll
    back promptly after this check. ``populate_existing`` refreshes the template row, which
    discards unflushed changes to ``form_template`` in the current session; do not modify it
    before calling. A template row that no longer exists reports "not stale" so the caller's
    own not-found handling applies.
    """
    from app.models import FormTemplate

    current = (
        db.session.query(FormTemplate)
        .filter(FormTemplate.id == form_template.id)
        .with_for_update(read=True)
        .populate_existing()
        .first()
    )
    if current is None or posted_version_id in (None, ''):
        return False
    try:
        return int(posted_version_id) != int(current.published_version_id or 0)
    except (TypeError, ValueError):
        return True
