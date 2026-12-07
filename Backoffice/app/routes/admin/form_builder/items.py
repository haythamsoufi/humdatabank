"""Form item management routes."""

import copy
import threading
from contextlib import suppress
from flask import request, flash, redirect, url_for, current_app
from flask_login import current_user
from flask_babel import _

from . import bp
from app import db
from app.models import (FormTemplate, FormSection, FormItem, IndicatorBank,
    FormTemplateVersion)
from app.forms.form_builder import IndicatorForm, QuestionForm, DocumentFieldForm
from app.routes.admin.shared import permission_required
from app.utils.http.request_utils import is_json_request, get_request_data, get_request_int
from app.services.platform.user_analytics_service import log_admin_action
from app.utils.database.transactions import request_transaction_rollback, register_post_commit, safe_remove
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import (json_forbidden, json_bad_request, json_ok,
    json_server_error, json_form_errors)
from app.services.forms.item_duplication_service import ItemDuplicationService
from app.services.forms.matrix_column_validation import validate_matrix_config
from app.services.forms.matrix_column_migration_service import (
    MatrixColumnMigrationService, column_codes, validate_renames, rewrite_matrix_config_refs)
from .helpers import (_create_form_item, _update_indicator_fields, _update_question_fields,
    _update_document_field_fields, _update_matrix_fields, _update_image_fields, _update_plugin_fields,
    _update_item_config, _update_version_timestamp, _ensure_template_access_or_redirect,
    is_conditions_meaningful)
from .helpers.field_parsing import coerce_single_text, parse_translations_json
from .helpers.item_updaters import (
    _apply_optional_indicator_link, _apply_indicator_text_binding, _enforce_indicator_reporting_rules,
    widget_switch_notice)
from config.config import Config
import json

from app.services.assignments.completion_service import AssignmentCompletionService


def _start_completion_rate_refresh_bg(template_id: int) -> None:
    """
    Kick off completion rate recalculation without blocking the request.

    Called via register_post_commit so it only runs after the item config
    change has committed and is visible to the new session's DB connection.
    Opens its own app context (own DB session) — same pattern as
    _start_assignment_notification_dispatch in assignment_management.py.
    Runs synchronously under TESTING so tests can assert on the outcome.
    """
    worker_app = current_app._get_current_object()

    def _run(app: object, tmpl_id: int) -> None:
        with app.app_context():
            try:
                count = AssignmentCompletionService.refresh_for_template_with_existing_rates(tmpl_id)
                current_app.logger.info(
                    "[completion_rate_refresh] Background refresh completed for template %s: "
                    "%d assignment(s) updated",
                    tmpl_id, count,
                )
            except Exception as exc:
                current_app.logger.error(
                    "[completion_rate_refresh] Background refresh failed for template %s: %s",
                    tmpl_id, exc, exc_info=True,
                )
            finally:
                safe_remove(reason="completion_rate_refresh_bg")

    if current_app.config.get("TESTING"):
        _run(worker_app, template_id)
    else:
        threading.Thread(
            target=_run,
            args=(worker_app, template_id),
            daemon=False,
            name=f"completion-rate-refresh-{template_id}",
        ).start()


def _form_item_audit_snapshot(form_item):
    """Serializable state for admin audit (before/after form item edits)."""
    section = form_item.form_section
    tpl = form_item.template
    cfg = form_item.config
    if cfg is not None:
        cfg = copy.deepcopy(cfg)

    def _jsonish(val):
        if val is None:
            return None
        if isinstance(val, (dict, list)):
            return copy.deepcopy(val)
        return val

    return {
        'template_name': tpl.name if tpl else None,
        'section_id': form_item.section_id,
        'section_name': section.name if section else None,
        'item_type': form_item.item_type,
        'label': form_item.label,
        'order': form_item.order,
        'archived': bool(form_item.archived),
        'relevance_condition': form_item.relevance_condition,
        'validation_condition': form_item.validation_condition,
        'validation_message': form_item.validation_message,
        'validation_message_translations': _jsonish(form_item.validation_message_translations),
        'config': cfg,
        'indicator_bank_id': form_item.indicator_bank_id,
        'definition': form_item.definition,
        'type': form_item.type,
        'unit': form_item.unit,
        'options_json': _jsonish(form_item.options_json),
        'lookup_list_id': form_item.lookup_list_id,
        'list_display_column': form_item.list_display_column,
        'list_filters_json': _jsonish(form_item.list_filters_json),
        'description': form_item.description,
        'label_translations': _jsonish(form_item.label_translations),
        'definition_translations': _jsonish(form_item.definition_translations),
        'options_translations': _jsonish(form_item.options_translations),
        'description_translations': _jsonish(form_item.description_translations),
    }


def _requested_column_renames(data):
    """Column renames reported by the form builder, as a list of ``{from, to}`` dicts."""
    raw = data.get('matrix_column_renames') if 'matrix_column_renames' in data else data.get('renames')
    if isinstance(raw, (list, tuple)) and raw and all(isinstance(r, str) for r in raw):
        raw = coerce_single_text(raw)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    return raw if isinstance(raw, list) else []


def _stored_matrix_column_codes(config):
    matrix_config = (config or {}).get('matrix_config') if isinstance(config, dict) else None
    return column_codes((matrix_config or {}).get('columns') if isinstance(matrix_config, dict) else None)


def _matrix_column_code_error_response(errors, is_ajax, template_id, version_id):
    """Reject a matrix save whose column codes are invalid (duplicates, reserved, ...)."""
    message = ' '.join(errors)
    if is_ajax:
        return json_bad_request(message, success=False, errors={'matrix_config': list(errors)})
    flash(message, 'danger')
    return redirect(url_for('form_builder.edit_template', template_id=template_id, version_id=version_id))


@bp.route("/items/<int:item_id>/matrix-column-rename-preview", methods=["POST"])
@permission_required('admin.templates.edit')
def matrix_column_rename_preview(item_id):
    """How much saved data would move if these matrix column codes were renamed."""
    data = get_request_data()
    form_item = FormItem.query.get_or_404(item_id)
    version_ctx = data.get('version_id') or form_item.version_id
    if _ensure_template_access_or_redirect(form_item.template_id, version_ctx):
        return json_forbidden('Access denied', success=False)
    if form_item.item_type != 'matrix':
        return json_bad_request('Only matrix items have column codes.', success=False)

    requested = _requested_column_renames(data)
    old_codes = _stored_matrix_column_codes(form_item.config)
    targets = [r.get('to') for r in requested if isinstance(r, dict) and isinstance(r.get('to'), str)]
    renames = validate_renames(requested, old_codes, [t.strip() for t in targets])
    try:
        stats = MatrixColumnMigrationService.preview(form_item.id, renames, old_codes)
    except Exception as exc:
        current_app.logger.error("matrix column rename preview failed for item %s: %s", item_id, exc, exc_info=True)
        return json_server_error(GENERIC_ERROR_MESSAGE, success=False)
    return json_ok(preview=stats)


@bp.route("/templates/<int:template_id>/sections/<int:section_id>/items/new", methods=["POST"])
@permission_required('admin.templates.edit')
def new_section_item(template_id, section_id):
    """Unified route for creating new form items (indicators, questions, document fields, plugin items)"""
    is_ajax = is_json_request()
    data = get_request_data()
    template = FormTemplate.query.get_or_404(template_id)
    version_ctx = data.get('version_id')
    access_redirect = _ensure_template_access_or_redirect(template_id, version_ctx)
    if access_redirect:
        if is_ajax:
            try:
                loc = getattr(access_redirect, 'location', None) or None
            except Exception as e:
                current_app.logger.debug("getattr access_redirect.location failed: %s", e)
                loc = None
            return json_forbidden('Access denied', success=False, redirect_url=loc)
        return access_redirect
    section = FormSection.query.get_or_404(section_id)
    if section.template_id != template.id:
        flash("Section does not belong to the specified template.", "danger")
        target_version_id = version_ctx or section.version_id
        redirect_url = url_for("form_builder.edit_template", template_id=template.id, version_id=target_version_id)
        if is_ajax:
            return json_bad_request("Section does not belong to the specified template.", success=False, errors={'section_id': ["Invalid section for template"]}, redirect_url=redirect_url)
        return redirect(redirect_url)

    if (section.section_type or '').lower() == 'discussion':
        msg = _('Form items cannot be added to a discussion section.')
        target_version_id = version_ctx or section.version_id
        redirect_url = url_for('form_builder.edit_template', template_id=template.id, version_id=target_version_id)
        if is_ajax:
            return json_bad_request(str(msg), success=False, redirect_url=redirect_url)
        flash(str(msg), 'danger')
        return redirect(redirect_url)

    item_type = data.get('item_type')
    if item_type == 'discussion':
        msg = _('Discussion is configured as a section type. Add a Discussion section instead of a form item.')
        target_version_id = version_ctx or section.version_id
        redirect_url = url_for('form_builder.edit_template', template_id=template.id, version_id=target_version_id)
        if is_ajax:
            return json_bad_request(str(msg), success=False, redirect_url=redirect_url)
        flash(str(msg), 'danger')
        return redirect(redirect_url)

    if not item_type:
        flash("Item type is required", "danger")
        target_version_id = data.get('version_id') or section.version_id
        redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
        if is_ajax:
            return json_bad_request("Item type is required", success=False, errors={'item_type': ["Item type is required"]}, redirect_url=redirect_url)
        return redirect(redirect_url)

    if item_type == 'matrix':
        code_errors = validate_matrix_config(
            coerce_single_text(data.get('matrix_config')) or coerce_single_text(data.get('config'))
        )
        if code_errors:
            return _matrix_column_code_error_response(
                code_errors, is_ajax, template_id, data.get('version_id') or section.version_id
            )

    try:
        form_item = _create_form_item(template, section, data, item_type)
        if form_item:
            _update_version_timestamp(form_item.version_id, current_user.id)
            db.session.flush()
            try:
                AssignmentCompletionService.maybe_refresh_after_exclude_from_completion_change(
                    form_item, False
                )
            except Exception as refresh_err:
                current_app.logger.warning(
                    "Completion rate refresh after new item exclude flag failed for template %s: %s",
                    template_id,
                    refresh_err,
                )
            log_admin_action(
                action_type='form_item_create',
                description=f"Created new {item_type} in template '{template.name}'",
                target_type='form_item',
                target_id=form_item.id,
                target_description=f"Template ID: {template_id}, Item ID: {form_item.id}",
                risk_level='low'
            )

            flash_message = f"{item_type.title()} added successfully."
            flash(flash_message, "success")
            target_version_id = data.get('version_id') or section.version_id
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
            if is_ajax:
                return json_ok(message=flash_message, redirect_url=redirect_url)
        else:
            flash_message = f'Failed to create {item_type}. Please check your input.'
            flash(flash_message, "danger")
            target_version_id = data.get('version_id') or section.version_id
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
            if is_ajax:
                return json_bad_request(flash_message, success=False, errors={'__all__': [flash_message]}, redirect_url=redirect_url)

    except Exception as e:
        request_transaction_rollback()
        flash_message = GENERIC_ERROR_MESSAGE
        flash(flash_message, "danger")
        current_app.logger.error(f"Error adding {item_type} to section {section_id}: {e}", exc_info=True)
        target_version_id = data.get('version_id') or section.version_id
        redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
        if is_ajax:
            return json_server_error(flash_message, success=False, errors={'database': [flash_message]}, redirect_url=redirect_url)

    target_version_id = data.get('version_id') or section.version_id
    redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
    if is_ajax:
        return json_bad_request('Failed to create item', success=False, errors={'__all__': ['Failed to create item']}, redirect_url=redirect_url)
    return redirect(redirect_url)


@bp.route("/items/edit/<int:item_id>", methods=["POST"])
@permission_required('admin.templates.edit')
def edit_item(item_id):
    """Unified route for editing form items (indicators, questions, document fields)"""
    is_ajax = is_json_request()
    data = get_request_data()
    form_item = FormItem.query.get_or_404(item_id)
    template_id = form_item.template_id
    version_ctx = data.get('version_id') or form_item.version_id
    access_redirect = _ensure_template_access_or_redirect(template_id, version_ctx)
    if access_redirect:
        if is_ajax:
            try:
                loc = getattr(access_redirect, 'location', None) or None
            except Exception as e:
                current_app.logger.debug("getattr access_redirect.location failed: %s", e)
                loc = None
            return json_forbidden('Access denied', success=False, redirect_url=loc)
        return access_redirect

    if form_item.archived:
        msg = "Cannot edit archived items. Please unarchive the item first."
        if is_ajax:
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=version_ctx)
            return json_bad_request(msg, success=False, errors={'__all__': [msg]}, redirect_url=redirect_url)
        flash(msg, "warning")
        return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=version_ctx))

    try:
        current_app.logger.debug(
            "edit_item called: item_id=%s item_type=%s keys=%s",
            item_id,
            getattr(form_item, 'item_type', None),
            list(data.keys())
        )
    except Exception as e:
        current_app.logger.debug("edit_item: debug log failed: %s", e)

    _item_type_raw = data.get('item_type')
    if isinstance(_item_type_raw, list):
        _item_type_raw = next(
            (v for v in reversed(_item_type_raw) if v and str(v).strip()),
            None,
        )
    submitted_item_type = (str(_item_type_raw or '')).strip() or form_item.item_type
    from app.models.item_types import family, is_scalar_item_type
    if (
        submitted_item_type not in ('indicator', 'question', 'document_field', 'matrix', 'image')
        and not is_scalar_item_type(submitted_item_type)
        and not (submitted_item_type and submitted_item_type.startswith('plugin_'))
    ):
        submitted_item_type = form_item.item_type

    # Data-type tiles (number, yesno, ...) edit through the question form.
    # The saved item_type is the data type, not the word "question".
    scalar_question_type = submitted_item_type if is_scalar_item_type(submitted_item_type) else None
    if scalar_question_type:
        submitted_item_type = 'question'

    if submitted_item_type == 'indicator':
        from app.forms.form_builder import IndicatorForm
        form_class = IndicatorForm
        all_ib_objects = IndicatorBank.query.order_by(IndicatorBank.name).all()
        indicator_bank_choices_with_unit = []
        for ib in all_ib_objects:
            if ib and hasattr(ib, 'id') and hasattr(ib, 'name') and hasattr(ib, 'type'):
                indicator_bank_choices_with_unit.append({
                    'value': ib.id,
                    'label': f"{ib.name} (Type: {ib.type}, Unit: {ib.unit or 'N/A'})",
                    'unit': ib.unit if ib.unit else ''
                })
        form_kwargs = {'indicator_bank_choices_with_unit': indicator_bank_choices_with_unit}
    elif submitted_item_type == 'question':
        from app.forms.form_builder import QuestionForm
        form_class = QuestionForm
        form_kwargs = {}
    elif submitted_item_type == 'document_field':
        from app.forms.form_builder import DocumentFieldForm
        form_class = DocumentFieldForm
        form_kwargs = {}
    elif submitted_item_type == 'matrix':
        from app.forms.form_builder import MatrixForm
        form_class = MatrixForm
        form_kwargs = {}
    elif submitted_item_type == 'image':
        from app.forms.form_builder import ImageForm
        form_class = ImageForm
        form_kwargs = {}
    elif submitted_item_type and submitted_item_type.startswith('plugin_'):
        from app.forms.form_builder import PluginItemForm
        form_class = PluginItemForm
        form_kwargs = {}
    else:
        flash(f"Unknown item type: {submitted_item_type or form_item.item_type}", "danger")
        target_version_id = data.get('version_id') or form_item.version_id
        return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id))

    form = form_class(obj=form_item, **form_kwargs)

    template_sections = FormSection.query.filter_by(template_id=template_id, version_id=form_item.version_id).order_by(FormSection.order).all()
    form.section_id.choices = [(s.id, s.name) for s in template_sections]

    parsed_section_id = get_request_int(data, 'section_id')
    if parsed_section_id is not None:
        form.section_id.data = parsed_section_id
    else:
        form.section_id.data = form_item.section_id
    if 'order' in data:
        form.order.data = float(data['order']) if data['order'] else None
    # Checkboxes: when unchecked, browsers omit the key entirely.
    # JSON payloads always include all keys, so the same "key in data" check works.
    if hasattr(form, 'is_required'):
        form.is_required.data = ('is_required' in data) and (data.get('is_required') in ['true', 'on', '1', True])
        if 'is_required' in data:
            current_app.logger.debug(f"FLASH_DEBUG: Processing is_required: {data['is_required']} -> {form.is_required.data}")
    if 'layout_column_width' in data:
        form.layout_column_width.data = str(data['layout_column_width']) if data['layout_column_width'] else '12'
    if hasattr(form, 'layout_break_after'):
        form.layout_break_after.data = ('layout_break_after' in data) and (data.get('layout_break_after') in ['true', 'on', '1', True])
        if 'layout_break_after' in data:
            current_app.logger.debug(f"FLASH_DEBUG: Processing layout_break_after: {data['layout_break_after']} -> {form.layout_break_after.data}")
    if hasattr(form, 'allow_data_not_available'):
        form.allow_data_not_available.data = ('allow_data_not_available' in data) and (data.get('allow_data_not_available') in ['true', 'on', '1', True])
    if hasattr(form, 'allow_not_applicable'):
        form.allow_not_applicable.data = ('allow_not_applicable' in data) and (data.get('allow_not_applicable') in ['true', 'on', '1', True])
    if hasattr(form, 'allow_disability_questions'):
        form.allow_disability_questions.data = ('allow_disability_questions' in data) and (data.get('allow_disability_questions') in ['true', 'on', '1', True])
    if hasattr(form, 'indirect_reach'):
        form.indirect_reach.data = ('indirect_reach' in data) and (data.get('indirect_reach') in ['true', 'on', '1', True])

    if 'relevance_condition' in data and hasattr(form, 'relevance_condition'):
        form.relevance_condition.data = data['relevance_condition'] if data['relevance_condition'] != 'null' else None
    if 'validation_condition' in data and hasattr(form, 'validation_condition'):
        form.validation_condition.data = data['validation_condition'] if data['validation_condition'] != 'null' else None
    if 'validation_message' in data and hasattr(form, 'validation_message'):
        form.validation_message.data = coerce_single_text(data.get('validation_message'))

    if submitted_item_type == 'indicator':
        if 'label' in data and hasattr(form, 'label'):
            form.label.data = data['label']
        if 'definition' in data and hasattr(form, 'definition'):
            form.definition.data = data['definition'] or None
        if 'indicator_bank_id' in data:
            form.indicator_bank_id.data = int(data['indicator_bank_id']) if data['indicator_bank_id'] else None
        if 'allowed_disaggregation_options' in data:
            disagg_options = data.getlist('allowed_disaggregation_options')
            form.allowed_disaggregation_options.data = disagg_options if disagg_options else ["total"]
        if 'age_groups_config' in data:
            form.age_groups_config.data = data['age_groups_config'] if data['age_groups_config'] else None
    elif submitted_item_type == 'question':
        question_type_value = data.get('question_type') or scalar_question_type
        if question_type_value and hasattr(form, 'question_type'):
            form.question_type.data = question_type_value
        # For JSON requests request.form is empty, so WTForms falls back to obj (DB) values.
        # Explicitly sync all question fields used by validators or _update_question_fields.
        if 'label' in data:
            form.label.data = data['label'] or ''
        if 'definition' in data:
            form.definition.data = data['definition'] or ''
        if 'unit' in data:
            form.unit.data = data['unit'] or ''
        if 'options_source' in data:
            form.options_source.data = data['options_source'] or 'manual'
        if 'options_json' in data:
            form.options_json.data = data['options_json'] or ''
        if 'options_translations_json' in data:
            form.options_translations_json.data = data['options_translations_json'] or ''
        if 'lookup_list_id' in data:
            form.lookup_list_id.data = data['lookup_list_id'] or ''
        if 'list_display_column' in data:
            form.list_display_column.data = data['list_display_column'] or ''
        if 'list_filters_json' in data:
            form.list_filters_json.data = data['list_filters_json'] or ''
    elif submitted_item_type == 'matrix':
        if 'label' in data:
            form.label.data = data['label']
        if 'description' in data:
            try:
                descriptions = data.getlist('description')
                last_non_empty_desc = next((v for v in reversed(descriptions) if str(v).strip()), '') if descriptions else ''
                form.description.data = last_non_empty_desc
            except Exception as e:
                current_app.logger.debug("description getlist fallback failed: %s", e)
                form.description.data = data.get('description', '')
        if 'config' in data:
            form.matrix_config.data = data['config']
        elif 'matrix_config' in data:
            form.matrix_config.data = data['matrix_config']
    elif submitted_item_type == 'image':
        if 'label' in data:
            form.label.data = data['label']
        if 'description' in data:
            form.description.data = data.get('description', '')
        if 'image_config' in data:
            form.image_config.data = data['image_config']
        elif 'config' in data:
            form.image_config.data = data['config']

    if submitted_item_type == 'matrix':
        code_errors = validate_matrix_config(form.matrix_config.data)
        if code_errors:
            return _matrix_column_code_error_response(
                code_errors, is_ajax, template_id, data.get('version_id') or form_item.version_id
            )

    if form.validate_on_submit():
        current_app.logger.info(f"Edit {form_item.item_type.title()} Form validated. Processed form data: {form.data}")

        try:
            old_values_snapshot = _form_item_audit_snapshot(form_item)
            previous_exclude = AssignmentCompletionService._item_exclude_from_completion_rate(form_item)
            previous_widget = form_item.widget_family

            form_item.section_id = form.section_id.data
            form_item.order = form.order.data if form.order.data is not None else form_item.order

            incoming_kind = scalar_question_type or submitted_item_type
            if family(incoming_kind) != family(form_item.item_type):
                form_item.item_type = incoming_kind
                if submitted_item_type == 'indicator':
                    form_item.definition = None
                    form_item.options_json = None
                    form_item.options_translations = None
                    form_item.lookup_list_id = None
                    form_item.list_display_column = None
                    form_item.list_filters_json = None
                elif submitted_item_type == 'question':
                    form_item.indicator_bank_id = None
                    form_item.type = None
                    form_item.unit = None
                    form_item.label_translations = None
                    form_item.definition_translations = None

            if submitted_item_type == 'indicator':
                _update_indicator_fields(form_item, form, data)
            elif submitted_item_type == 'question':
                _update_question_fields(form_item, form, data)
            elif submitted_item_type == 'document_field':
                _update_document_field_fields(form_item, form, data)
            elif submitted_item_type == 'matrix':
                _update_matrix_fields(form_item, form, data)
            elif submitted_item_type == 'image':
                _update_image_fields(form_item, form, data)
            elif submitted_item_type and submitted_item_type.startswith('plugin_'):
                _update_plugin_fields(form_item, form, data)

            if submitted_item_type not in ('indicator', 'question'):
                # Fields and the indicator widget save their own link; every other item
                # kind uses the shared "Standard indicator" section of the item modal.
                _apply_optional_indicator_link(form_item, data)

            _update_item_config(form_item, form, data)
            _apply_indicator_text_binding(form_item, data)
            _enforce_indicator_reporting_rules(form_item)
            widget_notice = widget_switch_notice(form_item, previous_widget)

            matrix_migration = None
            if submitted_item_type == 'matrix' and isinstance(form_item.config, dict):
                old_codes = _stored_matrix_column_codes((old_values_snapshot or {}).get('config'))
                renames = validate_renames(
                    _requested_column_renames(data),
                    old_codes,
                    _stored_matrix_column_codes(form_item.config),
                )
                if renames:
                    # Custom formulas still name the old codes; keep them working either way.
                    rewrite_matrix_config_refs(
                        form_item.config.get('matrix_config'), dict(renames)
                    )
                    if coerce_single_text(data.get('migrate_matrix_columns')) in ('true', 'on', '1'):
                        matrix_migration = MatrixColumnMigrationService.apply(
                            form_item.id, renames, old_codes
                        )

            if isinstance(form_item.config, dict):
                if submitted_item_type == 'image':
                    form_item.config['is_required'] = False
                elif form_item.item_type == 'blank' or (
                    submitted_item_type == 'question' and getattr(form_item, 'type', None) == 'blank'
                ):
                    form_item.config['is_required'] = False
                    form_item.config['allow_data_not_available'] = False
                    form_item.config['allow_not_applicable'] = False

            rel_json = data.get('relevance_condition')
            val_json = data.get('validation_condition')
            val_msg = coerce_single_text(data.get('validation_message'))

            form_item.relevance_condition = rel_json if is_conditions_meaningful(rel_json) else None

            is_display_only = (
                submitted_item_type == 'image'
                or form_item.item_type == 'blank'
                or (submitted_item_type == 'question' and getattr(form_item, 'type', None) == 'blank')
            )
            supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))
            if is_display_only:
                form_item.validation_condition = None
                form_item.validation_message = None
                form_item.validation_message_translations = None
            else:
                form_item.validation_condition = val_json if is_conditions_meaningful(val_json) else None
                form_item.validation_message = val_msg if val_msg else None
                form_item.validation_message_translations = parse_translations_json(
                    data.get('validation_message_translations'), supported_codes
                )

            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(form_item, 'config')

            _update_version_timestamp(form_item.version_id, current_user.id)
            db.session.flush()

            # If exclude_from_completion_rate changed on the published version, all stored
            # completion rates for this template are stale and need recomputing. This is done
            # asynchronously (post-commit background thread) so it never blocks the response.
            _refresh_template = getattr(form_item, 'template', None)
            new_exclude = AssignmentCompletionService._item_exclude_from_completion_rate(form_item)
            _completion_refresh_queued = False
            current_app.logger.info(
                "[completion_rate_refresh] item %s: previous_exclude=%s new_exclude=%s "
                "published_version_id=%s form_item.version_id=%s",
                item_id, previous_exclude, new_exclude,
                getattr(_refresh_template, 'published_version_id', None),
                form_item.version_id,
            )
            if (
                _refresh_template
                and _refresh_template.published_version_id == form_item.version_id
                and new_exclude != previous_exclude
            ):
                current_app.logger.info(
                    "[completion_rate_refresh] exclude_from_completion_rate changed "
                    "(%s -> %s) on published item %s (template %s) — "
                    "queuing background completion rate refresh",
                    previous_exclude, new_exclude, item_id, form_item.template_id,
                )
                register_post_commit(_start_completion_rate_refresh_bg, form_item.template_id)
                _completion_refresh_queued = True

            item_label = form_item.label or f"{form_item.item_type.title()} {item_id}"
            new_values_snapshot = _form_item_audit_snapshot(form_item)

            log_admin_action(
                action_type='form_item_update',
                description=f"Updated form item '{item_label}' in template '{form_item.template.name}'",
                target_type='form_item',
                target_id=item_id,
                target_description=f"Template ID: {template_id}, Item ID: {item_id}",
                old_values=old_values_snapshot,
                new_values=new_values_snapshot,
                risk_level='low'
            )

            if matrix_migration:
                log_admin_action(
                    action_type='matrix_column_migration',
                    description=f"Migrated saved data for renamed matrix column codes of '{item_label}'",
                    target_type='form_item',
                    target_id=item_id,
                    target_description=f"Template ID: {template_id}, Item ID: {item_id}",
                    new_values=matrix_migration,
                    risk_level='medium'
                )

            flash_message = f"{form_item.item_type.title()} '{item_label}' updated successfully."
            if matrix_migration:
                flash_message += (
                    f" Migrated {matrix_migration['cells']} saved cell(s) "
                    f"in {matrix_migration['assignments']} assignment(s) to the new column codes."
                )
            if _completion_refresh_queued:
                flash_message += " Completion rates are being recalculated in the background."
            if widget_notice:
                flash_message += f" {widget_notice}"
            target_version_id = data.get('version_id') or form_item.version_id
            redirect_url = url_for("form_builder.edit_template", template_id=form_item.template_id, version_id=target_version_id)
            if is_ajax:
                return json_ok(message=flash_message, redirect_url=redirect_url)
            flash(flash_message, "success")
            if _completion_refresh_queued:
                flash("Completion rates are being recalculated in the background.", "info")
            return redirect(redirect_url)

        except Exception as e:
            request_transaction_rollback()
            current_app.logger.error(f"Error during DB commit for editing {form_item.item_type} {item_id}: {e}", exc_info=True)
            if is_ajax:
                return json_server_error(GENERIC_ERROR_MESSAGE, success=False, errors={'database': [GENERIC_ERROR_MESSAGE]})
            flash(GENERIC_ERROR_MESSAGE, "danger")
            target_version_id = data.get('version_id') or form_item.version_id
            return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id))
    else:
        current_app.logger.error(f"Form validation failed for Edit {form_item.item_type.title()} (ID: {item_id}). Errors: {form.errors}")
        if is_ajax:
            return json_form_errors(form, 'Validation failed')
        flash(_("Validation failed. Please check the form."), "danger")
        target_version_id = data.get('version_id') or form_item.version_id
        return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id))


@bp.route("/items/delete/<int:item_id>", methods=["POST"])
@permission_required('admin.templates.edit')
def delete_item(item_id):
    """Unified route for deleting form items (indicators, questions, document fields)"""
    is_ajax = is_json_request()
    data = get_request_data()
    from app.models.forms import FormData, RepeatGroupData
    from app.models import SubmittedDocument

    form_item = FormItem.query.get_or_404(item_id)
    template_id = form_item.template_id
    version_ctx = data.get('version_id') or form_item.version_id
    access_redirect = _ensure_template_access_or_redirect(template_id, version_ctx)
    if access_redirect:
        if is_ajax:
            try:
                loc = getattr(access_redirect, 'location', None) or None
            except Exception as e:
                current_app.logger.debug("getattr access_redirect.location failed: %s", e)
                loc = None
            return json_forbidden('Access denied', success=False, redirect_url=loc)
        return access_redirect

    # Check if user wants to delete data, keep data and delete item, or cancel
    delete_data_param = data.get('delete_data', 'true')
    delete_data = delete_data_param.lower() == 'true'
    keep_data_delete_item = delete_data_param.lower() == 'false-keep-data'

    try:
        item_type = form_item.item_type.title()
        item_label = form_item.label or f"{item_type} {item_id}"
        template_name = form_item.template.name
        version_id = form_item.version_id

        # Count existing data entries
        data_count = 0
        data_count += FormData.query.filter_by(form_item_id=form_item.id).count()
        data_count += RepeatGroupData.query.filter_by(form_item_id=form_item.id).count()
        if form_item.item_type == 'document_field':
            data_count += SubmittedDocument.query.filter_by(form_item_id=form_item.id).count()

        # If user wants to keep data but not delete item (cancel), do nothing
        if data_count > 0 and not delete_data and not keep_data_delete_item:
            # This shouldn't happen as the frontend should handle cancel, but just in case
            target_version_id = data.get('version_id') or form_item.version_id
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
            if is_ajax:
                return json_ok(message='Cancelled', redirect_url=redirect_url)
            return redirect(redirect_url)

        # If delete_data is true and data exists, delete it first
        if delete_data and data_count > 0:
            FormData.query.filter_by(form_item_id=form_item.id).delete(synchronize_session=False)
            RepeatGroupData.query.filter_by(form_item_id=form_item.id).delete(synchronize_session=False)
            if form_item.item_type == 'document_field':
                SubmittedDocument.query.filter_by(form_item_id=form_item.id).delete(synchronize_session=False)
            db.session.flush()
        # If keep_data_delete_item is true, archive the item instead of deleting it
        # This preserves the FK relationship so data can remain
        if keep_data_delete_item:
            form_item.archived = True
            db.session.add(form_item)
            _update_version_timestamp(version_id)
            db.session.flush()
        else:
            # Actually delete the item
            if form_item.item_type == 'image':
                from app.utils.templates.template_image_assets import delete_all_image_sources_from_config
                delete_all_image_sources_from_config(form_item.config)
            db.session.delete(form_item)
            _update_version_timestamp(version_id)
            db.session.flush()

        # Log admin action for audit trail
        if keep_data_delete_item:
            action_desc = f"Archived {item_type.lower()} '{item_label}' from template '{template_name}' (data preserved)"
        else:
            action_desc = f"Deleted {item_type.lower()} '{item_label}' from template '{template_name}'" + (f" (and {data_count} data entries)" if delete_data and data_count > 0 else "")

        log_admin_action(
            action_type='form_item_delete',
            description=action_desc,
            target_type='form_item',
            target_id=item_id,
            target_description=f"Template ID: {template_id}, Item ID: {item_id}",
            risk_level='medium'
        )

        if delete_data and data_count > 0:
            flash_message = f"{item_type} '{item_label}' and {data_count} associated data entries deleted successfully."
        elif keep_data_delete_item and data_count > 0:
            flash_message = f"{item_type} '{item_label}' archived (removed from template). {data_count} data entries preserved."
        else:
            flash_message = f"{item_type} '{item_label}' deleted successfully."
        flash(flash_message, "success")
    except Exception as e:
        request_transaction_rollback()
        flash_message = f"Error deleting {form_item.item_type}."
        flash(flash_message, "danger")
        current_app.logger.error(f"Error deleting {form_item.item_type} {item_id}: {e}", exc_info=True)
        target_version_id = data.get('version_id') or form_item.version_id
        redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
        if is_ajax:
            return json_server_error(flash_message, success=False, errors={'database': [flash_message]}, redirect_url=redirect_url)

    # Preserve version context after deleting an item
    target_version_id = data.get('version_id') or form_item.version_id
    redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
    if is_ajax:
        return json_ok(message=flash_message, redirect_url=redirect_url)
    return redirect(redirect_url)


@bp.route("/items/duplicate/<int:item_id>", methods=["POST"])
@permission_required('admin.templates.edit')
def duplicate_item(item_id):
    """Duplicate a form item including all its properties."""
    is_ajax = is_json_request()
    data = get_request_data()
    form_item = FormItem.query.get_or_404(item_id)
    template_id = form_item.template_id
    version_id = form_item.version_id
    version_ctx = data.get('version_id') or version_id
    access_redirect = _ensure_template_access_or_redirect(template_id, version_ctx)
    if access_redirect:
        if is_ajax:
            try:
                loc = getattr(access_redirect, 'location', None) or None
            except Exception as e:
                current_app.logger.debug("getattr access_redirect.location failed: %s", e)
                loc = None
            return json_forbidden('Access denied', success=False, redirect_url=loc)
        return access_redirect

    try:
        # Use the item duplication service
        new_item = ItemDuplicationService.duplicate_item(
            item_id=item_id,
            user_id=current_user.id
        )

        # Update version timestamp
        _update_version_timestamp(version_id, current_user.id)
        db.session.flush()

        # Log admin action for audit trail
        try:
            item_type = form_item.item_type.title()
            item_label = form_item.label or f"{item_type} {item_id}"
            log_admin_action(
                action_type='form_item_duplicate',
                description=f"Duplicated {item_type.lower()} '{item_label}' in template '{form_item.template.name}'",
                target_type='form_item',
                target_id=new_item.id,
                target_description=f"Source Item ID: {item_id}, New Item ID: {new_item.id}, Template ID: {template_id}, Version ID: {version_id}",
                risk_level='low'
            )
        except Exception as log_error:
            current_app.logger.error(f"Error logging item duplication: {log_error}")

        item_type = form_item.item_type.title()
        item_label = form_item.label or f"{item_type} {item_id}"
        flash(f"{item_type} '{item_label}' duplicated as '{new_item.label}'.", "success")
        flash_message = f"{item_type} '{item_label}' duplicated as '{new_item.label}'."

    except ValueError as e:
        request_transaction_rollback()
        flash_message = "An error occurred. Please try again."
        flash(flash_message, "danger")
        current_app.logger.error(f"Error duplicating item {item_id}: {e}", exc_info=True)
        if is_ajax:
            target_version_id = data.get('version_id') or version_id
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
            return json_bad_request(flash_message, success=False, errors={'__all__': [flash_message]}, redirect_url=redirect_url)
    except Exception as e:
        request_transaction_rollback()
        flash_message = "An error occurred. Please try again."
        flash(flash_message, "danger")
        current_app.logger.error(f"Error duplicating item {item_id}: {e}", exc_info=True)
        if is_ajax:
            target_version_id = data.get('version_id') or version_id
            redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
            return json_server_error(flash_message, success=False, errors={'database': [flash_message]}, redirect_url=redirect_url)

    # Preserve version context after duplication
    target_version_id = data.get('version_id') or version_id
    redirect_url = url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id)
    if is_ajax:
        return json_ok(message=flash_message or 'Item duplicated', redirect_url=redirect_url)
    return redirect(redirect_url)


@bp.route("/items/unarchive/<int:item_id>", methods=["POST"])
@permission_required('admin.templates.edit')
def unarchive_item(item_id):
    """Unarchive a form item so it appears in the form again. Also unarchives parent section if needed."""
    data = get_request_data()
    form_item = FormItem.query.get_or_404(item_id)
    template_id = form_item.template_id
    version_id = form_item.version_id
    version_ctx = data.get('version_id') or version_id
    access_redirect = _ensure_template_access_or_redirect(template_id, version_ctx)
    if access_redirect:
        return access_redirect

    try:
        if not form_item.archived:
            flash("Item is not archived.", "warning")
            target_version_id = data.get('version_id') or version_id
            return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id))

        item_type = form_item.item_type.title()
        item_label = form_item.label or f"{item_type} {item_id}"
        template_name = form_item.template.name

        # Unarchive the item
        form_item.archived = False
        db.session.add(form_item)

        # Check if the item's section is archived and unarchive it if so
        section = FormSection.query.get(form_item.section_id)
        section_unarchived = False
        if section and section.archived:
            section.archived = False
            db.session.add(section)
            section_unarchived = True

            # Log section unarchive action
            log_admin_action(
                action_type='form_section_unarchive',
                description=f"Auto-unarchived section '{section.name}' in template '{template_name}' (item unarchived)",
                target_type='form_section',
                target_id=section.id,
                target_description=f"Template ID: {template_id}, Section ID: {section.id}",
                risk_level='low'
            )

            # Also check if there's a parent section and unarchive it if needed
            if section.parent_section_id:
                parent_section = FormSection.query.get(section.parent_section_id)
                if parent_section and parent_section.archived:
                    parent_section.archived = False
                    db.session.add(parent_section)

                    # Log parent section unarchive action
                    log_admin_action(
                        action_type='form_section_unarchive',
                        description=f"Auto-unarchived parent section '{parent_section.name}' in template '{template_name}' (child section unarchived)",
                        target_type='form_section',
                        target_id=parent_section.id,
                        target_description=f"Template ID: {template_id}, Section ID: {parent_section.id}",
                        risk_level='low'
                    )

        _update_version_timestamp(version_id)
        db.session.flush()

        # Log admin action for audit trail
        log_admin_action(
            action_type='form_item_unarchive',
            description=f"Unarchived {item_type.lower()} '{item_label}' in template '{template_name}'",
            target_type='form_item',
            target_id=item_id,
            target_description=f"Template ID: {template_id}, Item ID: {item_id}",
            risk_level='low'
        )

        # Prepare flash message
        flash_msg = f"{item_type} '{item_label}' has been unarchived and is now visible in the form."
        if section_unarchived:
            flash_msg += f" The section '{section.name}' has also been unarchived."
        flash(flash_msg, "success")
    except Exception as e:
        request_transaction_rollback()
        flash_message = GENERIC_ERROR_MESSAGE
        flash(flash_message, "danger")
        current_app.logger.error(f"Error unarchiving {form_item.item_type} {item_id}: {e}", exc_info=True)

    target_version_id = data.get('version_id') or version_id
    return redirect(url_for("form_builder.edit_template", template_id=template_id, version_id=target_version_id))
