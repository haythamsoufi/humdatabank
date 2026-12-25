"""Entry form rendering and display routes.

Contains the unified form viewing/editing endpoint, assignment form handler,
and template preview route.
"""
from __future__ import annotations

from contextlib import suppress
import json
import re
import time

from flask import current_app, flash, g, redirect, render_template, request, url_for
from flask_babel import _
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from sqlalchemy.orm import joinedload

from app import get_locale
from app.models import (
    db, AssignedForm, AssignmentEntityStatus, Country, DynamicIndicatorData,
    FormData, FormItem, FormPage, FormSection, PublicSubmission,
    QuestionType, RepeatGroupData, RepeatGroupInstance, SubmittedDocument,
    SubmissionDiscussionComment,
)
from app.models.enums import EntityType
from app.routes.admin.shared import admin_required
from app.services.organization.entity_service import EntityService
from app.services.assignments.completion_service import AssignmentCompletionService
from app.services.forms.data_service import FormDataService
from app.services.forms.processing_service import get_form_items_for_section, slugify_age_group, _create_dynamic_indicator_object
from app.services.monitoring.debug import debug_manager, performance_monitor
from app.services.notification.core import (
    log_entity_activity,
    notify_assignment_sent_for_review,
    notify_assignment_submitted,
)
from app.services.templates.preparation_service import TemplatePreparationService
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_bad_request, json_error, json_ok, json_server_error
from app.utils.documents.assignment_document_carryover import merge_carryover_into_submitted_documents_dict
from app.utils.forms.form_localization import (
    get_localized_country_name,
    get_localized_indicator_definition,
    get_localized_indicator_type,
    get_localized_indicator_unit,
    get_localized_page_name,
    get_localized_section_name,
    get_localized_template_name,
    get_translation_key,
)
from app.utils.http.request_utils import is_json_request
from app.utils.http.route_helpers import get_unified_form_url, get_unified_form_item_id
from app.utils.database.transactions import request_transaction_rollback
from config import Config

from .helpers import (
    _load_existing_data_for_assignment,
    apply_carry_forward_suggestions,
    assignment_shows_suggested_values,
    build_entry_form_features,
    build_submitted_documents_dict,
    calculate_section_completion_status,
    compute_entry_form_progress_metrics,
    entry_form_is_stale,
    process_existing_data_for_template,
    render_dynamic_indicator_item_html,
)

# Late import to avoid circular reference at module level
def _get_bp():
    from . import bp
    return bp


def documents_library_url_for_current_user():
    """Page where this user manages entity documents, or None when they cannot."""
    if not getattr(current_user, "is_authenticated", False):
        return None
    from app.services.organization.authorization_service import AuthorizationService

    if AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(
        current_user, "admin.documents.manage"
    ):
        return url_for("content_management.manage_documents")
    if AuthorizationService.has_role(
        current_user, "assignment_documents_uploader"
    ) and AuthorizationService.has_rbac_permission(current_user, "assignment.documents.upload"):
        return url_for("main.documents_submit")
    return None


def register_entry_routes(bp):
    """Register all entry/rendering routes onto the forms blueprint."""

    @bp.route("/<form_type>/<int:form_id>", methods=["GET", "POST"])
    @login_required
    def view_edit_form(form_type, form_id):
        """Unified form viewing/editing endpoint for all form types."""
        if form_type == "assignment":
            return redirect(url_for("assignments.view_assignment", aes_id=form_id), 301)
        elif form_type == "public-submission":
            return redirect(url_for("forms.view_public_submission", submission_id=form_id))
        else:
            flash(_("Invalid form type."), "danger")
            return redirect(url_for("main.dashboard"))

    @bp.route("/assignment_status/<int:aes_id>", methods=["GET", "POST"])
    @login_required
    def enter_data(aes_id):
        """Legacy route for backward compatibility - redirects to unified route."""
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    @bp.route("/templates/preview/<int:template_id>", methods=["GET"])
    @admin_required
    def preview_template(template_id):
        """Preview a form template using existing form processing logic."""
        return _preview_template_impl(template_id)


@performance_monitor("Assignment Form Handling")
def handle_assignment_form(aes_id):
    """Handle assignment form viewing/editing for focal points - CLEANED VERSION."""
    forms_logger = debug_manager.get_logger('app.routes.forms')
    _timing_t0 = time.monotonic()

    def _entry_lap(label: str) -> None:
        nonlocal _timing_t0
        now = time.monotonic()
        current_app.logger.debug("[EntryTiming] %s: %.3fs", label, now - _timing_t0)
        _timing_t0 = now

    from app.services import AssignmentService
    assignment_entity_status = AssignmentService.get_assignment_entity_status_by_id(aes_id)
    if not assignment_entity_status:
        current_app.logger.error(f"AssignmentEntityStatus not found for ID: {aes_id}")
        current_app.logger.error(f"Request method: {request.method}")
        current_app.logger.error(f"Request URL: {request.url}")
        current_app.logger.error(f"User: {current_user.email}")

        available_assignments = AssignmentEntityStatus.query\
            .filter(AssignmentEntityStatus.entity_type == EntityType.country.value)\
            .filter(AssignmentEntityStatus.entity_id.in_([c.id for c in current_user.countries.all()]))\
            .all()
        current_app.logger.error(f"Available AssignmentEntityStatus IDs for current user: {[aes.id for aes in available_assignments]}")

        flash(_("Assignment status for this country not found (ID: %(id)d). Please check the URL or contact support.", id=aes_id), "danger")
        return redirect(url_for("main.dashboard"))

    assignment = assignment_entity_status.assigned_form

    from app.utils.forms.form_authorization import redirect_if_assignment_entry_blocked

    blocked = redirect_if_assignment_entry_blocked(
        assignment,
        inactive_message=_("This assignment is currently inactive."),
    )
    if blocked is not None:
        return blocked

    from app.services.organization.authorization_service import AuthorizationService

    if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
        entity_type = assignment_entity_status.entity_type
        entity_id = assignment_entity_status.entity_id
        entity_name = EntityService.get_entity_display_name(entity_type, entity_id)
        current_app.logger.warning(
            f"Access denied for user {current_user.email} to AssignmentEntityStatus {aes_id} "
            f"(Entity: {entity_type} {entity_id} - {entity_name}) - user does not have entity access."
        )
        from app.services.projects.service import assignment_is_upcoming_cycle

        if assignment_is_upcoming_cycle(assignment_entity_status):
            opens = getattr(assignment, "period_start", None)
            if opens:
                flash(
                    _(
                        "This reporting cycle is upcoming. Data entry opens on %(date)s.",
                        date=opens.isoformat() if hasattr(opens, "isoformat") else "",
                    ),
                    "warning",
                )
            else:
                flash(_("This reporting cycle is upcoming. Data entry is disabled until it opens."), "warning")
        else:
            flash(_("You are not authorized to access this assignment for %(entity)s.", entity=entity_name), "warning")
        return redirect(url_for("main.dashboard"))

    can_edit = AuthorizationService.can_edit_assignment(assignment_entity_status, current_user)
    from app.utils.forms.form_authorization import assignment_allows_live_matrix_lookups
    live_matrix_lookups = assignment_allows_live_matrix_lookups(assignment_entity_status)
    from app.services.assignments.workflow_service import is_delegation_user, review_enabled

    review_enabled_flag = review_enabled(assignment_entity_status)
    is_delegation_user_flag = is_delegation_user(current_user)
    can_send_for_review_flag = AuthorizationService.can_send_for_review(
        assignment_entity_status, current_user
    )
    can_finalize_submit_flag = AuthorizationService.can_submit_assignment(
        assignment_entity_status, current_user
    )
    can_return_for_revision_flag = AuthorizationService.can_return_for_revision(
        assignment_entity_status, current_user
    )
    form_template = assignment.template

    template, all_sections, available_indicators_by_section = TemplatePreparationService.prepare_template_for_rendering(
        form_template, assignment_entity_status, is_preview_mode=False
    )
    _entry_lap("template_prep")

    from app.services.forms.variable_resolution_service import VariableResolutionService
    from app.models import FormTemplateVersion

    template_version = None
    resolved_variables = {}
    variable_configs = {}
    if form_template.published_version_id:
        template_version = FormTemplateVersion.query.get(form_template.published_version_id)

        if template_version:
            variable_configs = template_version.variables or {}
            try:
                placeholder_pattern = re.compile(r'\[(\w+)\]')

                def _extract_placeholders_from_sections(sections):
                    names = set()
                    for section in (sections or []):
                        sn = getattr(section, 'display_name', None)
                        if sn and '[' in sn:
                            names.update(placeholder_pattern.findall(sn))

                        for field in getattr(section, 'fields_ordered', []) or []:
                            if not field:
                                continue

                            for attr in ('label', 'display_label', 'definition', 'description'):
                                t = getattr(field, attr, None)
                                if t and '[' in t:
                                    names.update(placeholder_pattern.findall(t))

                            cfg = getattr(field, 'config', None)
                            short = cfg.get('entry_display_label') if isinstance(cfg, dict) else None
                            if short and '[' in str(short):
                                names.update(placeholder_pattern.findall(str(short)))

                            for attr in ('label_translations', 'definition_translations', 'description_translations'):
                                d = getattr(field, attr, None)
                                if isinstance(d, dict) and d:
                                    for v in d.values():
                                        if v and '[' in v:
                                            names.update(placeholder_pattern.findall(v))

                            if getattr(field, 'item_type', None) == 'matrix' and getattr(field, 'config', None):
                                try:
                                    matrix_config = field.config.get('matrix_config') if isinstance(field.config, dict) and 'matrix_config' in field.config else field.config
                                    if isinstance(matrix_config, dict):
                                        row_mode = matrix_config.get('row_mode', 'manual')
                                        if row_mode == 'manual' or not row_mode:
                                            rows = matrix_config.get('rows', [])
                                            if isinstance(rows, list):
                                                for row in rows:
                                                    if isinstance(row, dict):
                                                        for v in row.values():
                                                            if v and '[' in str(v):
                                                                names.update(placeholder_pattern.findall(str(v)))
                                                    elif isinstance(row, str) and '[' in row:
                                                        names.update(placeholder_pattern.findall(row))
                                        # Column codes, group / subgroup labels and their translations can
                                        # carry placeholders in every row mode (saved keys use the resolved code).
                                        def _collect_matrix_header_placeholders(node):
                                            if isinstance(node, str):
                                                if '[' in node:
                                                    names.update(placeholder_pattern.findall(node))
                                            elif isinstance(node, list):
                                                for child in node:
                                                    _collect_matrix_header_placeholders(child)
                                            elif isinstance(node, dict):
                                                for key, child in node.items():
                                                    _collect_matrix_header_placeholders(key)
                                                    _collect_matrix_header_placeholders(child)

                                        _collect_matrix_header_placeholders(matrix_config.get('columns', []))
                                        _collect_matrix_header_placeholders(matrix_config.get('column_groups', {}))
                                except Exception as e:
                                    current_app.logger.debug("Placeholder extraction from row failed: %s", e)
                    return names

                placeholders = _extract_placeholders_from_sections(all_sections)
                resolvable_token_names = set(variable_configs.keys()) | set(getattr(VariableResolutionService, "_BUILTIN_METADATA_TYPES", {}).keys())
                should_resolve_variables = bool(placeholders & resolvable_token_names)
            except Exception as e:
                current_app.logger.debug("Placeholder extraction failed: %s", e)
                should_resolve_variables = True

            try:
                if should_resolve_variables:
                    resolved_variables = VariableResolutionService.resolve_variables(
                        template_version,
                        assignment_entity_status
                    )
                    current_app.logger.debug(
                        f"Variable resolution: Resolved {len(resolved_variables)} variables: {list(resolved_variables.keys())}"
                    )
                else:
                    resolved_variables = {}
            except Exception as e:
                current_app.logger.warning(f"Variable resolution failed: {e}", exc_info=True)
                resolved_variables = {}

            # Resolve Emergency Operations label variables (EO1/EO2/EO3) server-side, anchored to a
            # stable appeal code per assignment (see plugins/emergency_operations/section_binding). This keeps section
            # names stable across API reordering/filter changes; the client replacement remains a
            # fallback for any [EOn] left untouched (e.g. when no value could be resolved).
            try:
                has_eo_placeholder = any(
                    '[EO' in (getattr(s, 'display_name', '') or '') or '[EO' in (getattr(s, 'name', '') or '')
                    for s in all_sections
                )
                if has_eo_placeholder:
                    from app.services.forms.section_binding import resolve_section_variables
                    eo_vars = resolve_section_variables(assignment_entity_status)
                    if not isinstance(resolved_variables, dict):
                        resolved_variables = {}
                    for key, value in eo_vars.items():
                        # Only override with a non-empty resolved value; leave [EOn] for the client otherwise.
                        if value:
                            resolved_variables[key] = value
            except Exception as e:
                current_app.logger.debug(f"Emergency Operations EO variable resolution skipped: {e}")

            _match_by_bank_cache = {}
            placeholder_pattern = re.compile(r'\[(\w+)\]')

            def _resolved_vars_for_field(field_obj, text_value: str):
                merged = resolved_variables or {}
                if not (template_version and variable_configs and isinstance(variable_configs, dict)):
                    return merged
                if not text_value or '[' not in str(text_value):
                    return merged

                names = set(placeholder_pattern.findall(str(text_value)))
                if not names:
                    return merged

                out = None
                for var_name in names:
                    cfg = variable_configs.get(var_name) if isinstance(variable_configs, dict) else None
                    if not (cfg and isinstance(cfg, dict) and cfg.get('match_by_indicator_bank')):
                        continue
                    val = VariableResolutionService.resolve_variable_by_indicator_bank(
                        cfg,
                        assignment_entity_status,
                        field_obj,
                        cache=_match_by_bank_cache
                    )
                    if out is None:
                        out = dict(merged)
                    out[var_name] = val

                return out if out is not None else merged

            for section in all_sections:
                if hasattr(section, 'display_name') and section.display_name and resolved_variables and '[' in section.display_name:
                    try:
                        section._display_name_resolved = VariableResolutionService.replace_variables_in_text(
                            section.display_name,
                            _resolved_vars_for_field(section, section.display_name),
                            variable_configs
                        )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Error resolving variables in section name for section {getattr(section, 'id', 'unknown')}: {e}",
                            exc_info=True
                        )

                for field in getattr(section, 'fields_ordered', []):
                    if not field or not hasattr(field, 'id'):
                        continue

                    if hasattr(field, 'label') and field.label and resolved_variables and '[' in field.label:
                        original_label = field.label
                        resolved_label = VariableResolutionService.replace_variables_in_text(
                            field.label,
                            _resolved_vars_for_field(field, field.label),
                            variable_configs
                        )
                        field._display_label = resolved_label

                    if hasattr(field, 'display_label') and field.display_label and resolved_variables and '[' in field.display_label:
                        original_display_label = field.display_label
                        resolved_display_label = VariableResolutionService.replace_variables_in_text(
                            field.display_label,
                            _resolved_vars_for_field(field, field.display_label),
                            variable_configs
                        )
                        field._display_label_resolved = resolved_display_label

                    short_label = None
                    if isinstance(getattr(field, 'config', None), dict):
                        short_label = field.config.get('entry_display_label')
                    if short_label and resolved_variables and '[' in str(short_label):
                        try:
                            field._entry_display_label_resolved = VariableResolutionService.replace_variables_in_text(
                                str(short_label).strip(),
                                _resolved_vars_for_field(field, str(short_label)),
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.warning(
                                f"Error resolving variables in entry_display_label for field {getattr(field, 'id', 'unknown')}: {e}",
                                exc_info=True
                            )

                    if hasattr(field, 'label_translations') and field.label_translations and resolved_variables:
                        resolved_label_translations = {}
                        for lang_code, translated_label in field.label_translations.items():
                            if translated_label and '[' in translated_label:
                                original_translated = translated_label
                                resolved_translated = VariableResolutionService.replace_variables_in_text(
                                    translated_label,
                                    _resolved_vars_for_field(field, translated_label),
                                    variable_configs
                                )
                                resolved_label_translations[lang_code] = resolved_translated
                            elif translated_label:
                                resolved_label_translations[lang_code] = translated_label
                        field._display_label_translations = resolved_label_translations

                    if hasattr(field, 'definition') and field.definition and resolved_variables and '[' in field.definition:
                        original_definition = field.definition
                        resolved_definition = VariableResolutionService.replace_variables_in_text(
                            field.definition,
                            _resolved_vars_for_field(field, field.definition),
                            variable_configs
                        )
                        field._display_definition = resolved_definition

                    if hasattr(field, 'description') and field.description and resolved_variables and '[' in field.description:
                        original_description = field.description
                        resolved_description = VariableResolutionService.replace_variables_in_text(
                            field.description,
                            _resolved_vars_for_field(field, field.description),
                            variable_configs
                        )
                        field._display_description = resolved_description

                    if hasattr(field, 'definition_translations') and field.definition_translations:
                        resolved_definition_translations = {}
                        for lang_code, translated_def in field.definition_translations.items():
                            if translated_def and resolved_variables and '[' in translated_def:
                                original_translated = translated_def
                                resolved_translated = VariableResolutionService.replace_variables_in_text(
                                    translated_def,
                                    _resolved_vars_for_field(field, translated_def),
                                    variable_configs
                                )
                                resolved_definition_translations[lang_code] = resolved_translated
                            elif translated_def:
                                resolved_definition_translations[lang_code] = translated_def
                        field._display_definition_translations = resolved_definition_translations

                    if hasattr(field, 'description_translations') and field.description_translations:
                        resolved_description_translations = {}
                        for lang_code, translated_desc in field.description_translations.items():
                            if translated_desc and resolved_variables and '[' in translated_desc:
                                original_translated = translated_desc
                                resolved_translated = VariableResolutionService.replace_variables_in_text(
                                    translated_desc,
                                    _resolved_vars_for_field(field, translated_desc),
                                    variable_configs
                                )
                                resolved_description_translations[lang_code] = resolved_translated
                            elif translated_desc:
                                resolved_description_translations[lang_code] = translated_desc
                        field._display_description_translations = resolved_description_translations

                    if hasattr(field, 'item_type') and field.item_type == 'matrix' and hasattr(field, 'config') and field.config:
                        try:
                            matrix_config = field.config.get('matrix_config') if isinstance(field.config, dict) and 'matrix_config' in field.config else field.config
                            if isinstance(matrix_config, dict):
                                row_mode = matrix_config.get('row_mode', 'manual')
                                if row_mode == 'manual' or not row_mode:
                                    resolved_rows = VariableResolutionService.resolve_matrix_display_rows(
                                        matrix_config,
                                        resolved_variables,
                                        variable_configs,
                                        replace_fn=lambda text: VariableResolutionService.replace_variables_in_text(
                                            text,
                                            _resolved_vars_for_field(field, text),
                                            variable_configs,
                                        ),
                                    )
                                    if resolved_rows is not None:
                                        field._display_matrix_rows = resolved_rows

                                resolved_columns, resolved_groups = VariableResolutionService.resolve_matrix_display_headers(
                                    matrix_config,
                                    resolved_variables,
                                    variable_configs,
                                    replace_fn=lambda text: VariableResolutionService.replace_variables_in_text(
                                        text,
                                        _resolved_vars_for_field(field, text),
                                        variable_configs,
                                    ),
                                )
                                if resolved_columns is not None:
                                    field._display_matrix_columns = resolved_columns
                                if resolved_groups is not None:
                                    field._display_matrix_column_groups = resolved_groups
                        except Exception as e:
                            current_app.logger.warning(f"Error resolving variables in matrix labels for field {field.id}: {e}", exc_info=True)

    live_label_bindings = {}
    try:
        from app.utils.forms.live_label_variables import build_live_label_bindings
        live_label_bindings = build_live_label_bindings(
            sections=all_sections,
            variable_configs=variable_configs,
            resolved_variables=resolved_variables,
            template_id=form_template.id,
            assignment_entity_status=assignment_entity_status,
        )
    except Exception as e:
        current_app.logger.warning(f"Live label variable binding failed: {e}", exc_info=True)
        live_label_bindings = {}

    _entry_lap("variable_resolution")

    db_sections = [s for s in all_sections if s.parent_section_id is None]

    # Feature flags — consumed by entry_form.html to emit window.__formFeatures for
    # conditional dynamic import() of heavy JS modules in main.js.
    form_features = build_entry_form_features(all_sections, form_template, assigned_form=assignment)

    # FormPage rows are immutable once published.
    # The cache stores plain page-ID lists (session-safe); re-query on hit.
    from app.services.templates.preparation_service import _pages_cache_key, _template_cache_get
    _pc_key = _pages_cache_key(form_template.id, form_template.published_version_id)
    _cached_page_ids = _template_cache_get(_pc_key)
    if _cached_page_ids is not None:
        published_pages = (
            FormPage.query
            .filter(FormPage.id.in_(_cached_page_ids))
            .order_by(FormPage.order)
            .all()
        )
    else:
        published_pages = (
            FormPage.query
            .filter_by(template_id=form_template.id, version_id=form_template.published_version_id)
            .order_by(FormPage.order)
            .all()
        )

    csrf_form = FlaskForm()
    SEX_CATEGORIES = Config.DEFAULT_SEX_CATEGORIES

    existing_data_processed = _load_existing_data_for_assignment(
        assignment_entity_status, form_template
    )
    _entry_lap("existing_data_load")

    # Blank fields are filled from the prior round only before the first save.
    # Saved forms still receive the reference so unchanged matrix cells stay highlighted.
    from app.services.forms.carry_forward_service import CarryForwardService

    cf_items = CarryForwardService.iter_carry_forward_items(all_sections)
    if cf_items:
        try:
            apply_carry_forward_suggestions(
                existing_data_processed, assignment_entity_status, cf_items
            )
        except Exception as e:
            current_app.logger.warning("Carry-forward resolution failed for AES %s: %s", aes_id, e)
    _entry_lap("carry_forward")

    # Config default_value is a suggestion for a blank, never-saved assignment.
    # After save/submit/etc., empty fields stay empty — only reported data is shown.
    if assignment_shows_suggested_values(assignment_entity_status):
        for section in all_sections:
            for field in getattr(section, 'fields_ordered', []):
                if not field or not hasattr(field, 'id'):
                    continue

                field_key = f'field_value[{field.id}]'

                if field_key in existing_data_processed:
                    continue

                def _is_numeric_type(t):
                    try:
                        return str(t or '').strip().lower() in ('number', 'integer', 'float', 'currency', 'percentage')
                    except Exception as e:
                        current_app.logger.debug("_is_numeric_type failed: %s", e)
                        return False

                is_number_field = False
                if hasattr(field, 'is_indicator') and field.is_indicator:
                    is_number_field = _is_numeric_type(getattr(field, 'type', None))
                elif hasattr(field, 'is_question') and field.is_question:
                    is_number_field = _is_numeric_type(getattr(field, 'type', None))

                if is_number_field:
                    # Indicator widget and question widget both prefill; a default value
                    # depends on the data type, not on a standard-indicator link.
                    try:
                        cfg = getattr(field, 'config', None)
                        dv_raw = None
                        if isinstance(cfg, dict):
                            dv_raw = cfg.get('default_value')
                        dv_raw = str(dv_raw).strip() if dv_raw is not None else ''

                        if dv_raw:
                            if ('[' in dv_raw) and (not resolved_variables) and template_version:
                                try:
                                    resolved_variables = VariableResolutionService.resolve_variables(
                                        template_version,
                                        assignment_entity_status
                                    )
                                except Exception as e:
                                    current_app.logger.debug("resolve_variables for default_value failed: %s", e)
                                    resolved_variables = resolved_variables or {}

                            dv_resolved = dv_raw
                            if '[' in dv_raw:
                                dv_resolved = VariableResolutionService.replace_variables_in_text(
                                    dv_raw,
                                    _resolved_vars_for_field(field, dv_raw),
                                    variable_configs
                                )
                            dv_resolved_str = str(dv_resolved).strip()
                            dv_resolved_str = dv_resolved_str.replace(',', '')

                            if not dv_resolved_str:
                                continue

                            num_value = float(dv_resolved_str)
                            if num_value.is_integer():
                                num_value = int(num_value)

                            allowed_opts = []
                            try:
                                # Only the indicator widget shows a breakdown; stale
                                # disaggregation config on a question-widget field is ignored.
                                if getattr(field, 'is_indicator', False):
                                    allowed_opts = list(getattr(field, 'allowed_disaggregation_options', []) or [])
                            except Exception as e:
                                current_app.logger.debug("allowed_disaggregation_options failed: %s", e)
                                allowed_opts = []

                            if allowed_opts and len(allowed_opts) > 1:
                                if 'total' not in allowed_opts:
                                    continue
                                if getattr(field, 'indirect_reach', False):
                                    existing_data_processed[field_key] = {'mode': 'total', 'values': {'direct': num_value}}
                                else:
                                    existing_data_processed[field_key] = {'mode': 'total', 'values': {'total': num_value}}
                            else:
                                existing_data_processed[field_key] = num_value

                            existing_data_processed[f'{field_key}_is_prefilled'] = True
                            continue
                    except Exception as e:
                        current_app.logger.debug("Default value parsing failed: %s", e)

    _entry_lap("default_values")

    repeat_instances = RepeatGroupInstance.query.filter_by(
        assignment_entity_status_id=assignment_entity_status.id,
        is_hidden=False
    ).all()

    repeat_instance_ids = [instance.id for instance in repeat_instances]
    all_repeat_data_entries = {}
    if repeat_instance_ids:
        repeat_entries = RepeatGroupData.query.filter(
            RepeatGroupData.repeat_instance_id.in_(repeat_instance_ids)
        ).all()
        for entry in repeat_entries:
            if entry.repeat_instance_id not in all_repeat_data_entries:
                all_repeat_data_entries[entry.repeat_instance_id] = []
            all_repeat_data_entries[entry.repeat_instance_id].append(entry)

    repeat_groups_data = {}
    for repeat_instance in repeat_instances:
        section_id = repeat_instance.section_id
        instance_number = repeat_instance.instance_number

        if section_id not in repeat_groups_data:
            repeat_groups_data[section_id] = {}

        if instance_number not in repeat_groups_data[section_id]:
            repeat_groups_data[section_id][instance_number] = {
                'id': repeat_instance.id,
                'label': repeat_instance.instance_label or '',
                'hidden': repeat_instance.is_hidden,
                'data': {}
            }

        repeat_data_entries = all_repeat_data_entries.get(repeat_instance.id, [])

        for repeat_data_entry in repeat_data_entries:
            if repeat_data_entry.form_item_id:
                field_key = str(repeat_data_entry.form_item_id)
            else:
                continue

            data_not_available = repeat_data_entry.data_not_available
            not_applicable = repeat_data_entry.not_applicable
            # Emergency-operation metadata lives in disagg_data; the select value is in value.
            if repeat_data_entry.disagg_type == 'emergency_operation':
                display_value = repeat_data_entry.value
            elif repeat_data_entry.disagg_data:
                display_value = repeat_data_entry.disagg_data
            else:
                display_value = repeat_data_entry.value

            field_data = {
                'value': display_value,
                'data_not_available': data_not_available,
                'not_applicable': not_applicable
            }

            repeat_groups_data[section_id][instance_number]['data'][field_key] = field_data

    for section in all_sections:
        if section.section_type == 'repeat':
            section_id = section.id

            has_instance_1 = section_id in repeat_groups_data and 1 in repeat_groups_data[section_id]

            if not has_instance_1:
                instance_1_data = {}
                for field in section.fields_ordered:
                    if hasattr(field, 'indicator_bank_id'):
                        field_key = str(field.id)
                        original_key = f"field_value[{field.id}]"
                        if original_key in existing_data_processed:
                            original_value = existing_data_processed[original_key]
                            if isinstance(original_value, dict) and 'mode' in original_value and 'values' in original_value:
                                instance_1_data[field_key] = json.dumps(original_value)
                            else:
                                instance_1_data[field_key] = original_value
                    elif hasattr(field, 'question_type'):
                        field_key = str(field.id)
                        original_key = f"field_value[{field.id}]"
                        if original_key in existing_data_processed:
                            original_value = existing_data_processed[original_key]
                            instance_1_data[field_key] = original_value

                if instance_1_data:
                    if section_id not in repeat_groups_data:
                        repeat_groups_data[section_id] = {}

                    repeat_groups_data[section_id][1] = {
                        'id': None,
                        'label': '',
                        'hidden': False,
                        'data': instance_1_data
                    }

    existing_data_processed['repeat_groups_data'] = repeat_groups_data

    # Build per-repeat-instance dynamic indicator data for the frontend.
    # Structure: { section_id: { instance_number: [ { assignment_id, html? } ] } }
    # Repeat-instance indicators are pre-rendered here (typically a small count per entry)
    # so the client can insert them synchronously without N lazy-fetch round trips that
    # were failing intermittently under slow networks or page reloads.
    repeat_dynamic_indicator_data: dict = {}
    per_instance_assignments = DynamicIndicatorData.query.filter(
        DynamicIndicatorData.assignment_entity_status_id == assignment_entity_status.id,
        DynamicIndicatorData.repeat_instance_number.isnot(None)
    ).options(
        joinedload(DynamicIndicatorData.indicator_bank),
    ).order_by(
        DynamicIndicatorData.section_id,
        DynamicIndicatorData.repeat_instance_number,
        DynamicIndicatorData.order,
    ).all()

    section_ids = {row.section_id for row in per_instance_assignments}
    sections_by_id = {}
    if section_ids:
        sections_by_id = {
            section.id: section
            for section in FormSection.query.filter(FormSection.id.in_(section_ids))
            .options(joinedload(FormSection.template))
            .all()
        }

    for _did in per_instance_assignments:
        section = sections_by_id.get(_did.section_id)
        if not section:
            continue
        try:
            indicator_html = render_dynamic_indicator_item_html(
                _did,
                section,
                assignment_entity_status,
            )
        except Exception as exc:
            current_app.logger.exception(
                'Failed to pre-render repeat dynamic indicator %s: %s',
                _did.id,
                exc,
            )
            indicator_html = None

        payload = {'assignment_id': _did.id}
        if indicator_html:
            payload['html'] = indicator_html
        repeat_dynamic_indicator_data.setdefault(_did.section_id, {}).setdefault(
            _did.repeat_instance_number, []
        ).append(payload)

    existing_data_processed['repeat_dynamic_indicator_data'] = repeat_dynamic_indicator_data
    _entry_lap("repeat_and_dynamic_data")

    existing_submitted_documents_dict = build_submitted_documents_dict(
        assignment_entity_status.id
    )

    entity_repo_document_ids = merge_carryover_into_submitted_documents_dict(
        existing_submitted_documents_dict, assignment_entity_status, all_sections
    )

    if request.method == "POST":
        is_ajax = is_json_request()

        if not can_edit:
             from app.services.projects.service import assignment_is_upcoming_cycle

             if assignment_is_upcoming_cycle(assignment_entity_status):
                 opens = assignment.period_start
                 flash(
                     _(
                         "This reporting cycle is upcoming. Data entry opens on %(date)s.",
                         date=opens.isoformat() if opens else "",
                     ),
                     "warning",
                 )
             else:
                 entity_name = EntityService.get_entity_display_name(assignment_entity_status.entity_type, assignment_entity_status.entity_id)
                 flash(_("This assignment for %(entity)s is in '%(status)s' status and cannot be edited by you at this time.", entity=entity_name, status=assignment_entity_status.status), "warning")
             return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))

        if csrf_form.validate_on_submit():
            from app.utils.forms.form_authorization import lock_aes_for_update

            # Template lock first, then the assignment row: deploy uses the same order.
            if entry_form_is_stale(form_template, request.form.get('form_version_id')):
                stale_msg = _(
                    "This form was updated while you were working on it. Reload the page to get the "
                    "latest version; your unsaved changes on this page could not be saved."
                )
                request_transaction_rollback()
                if is_ajax:
                    return json_error(stale_msg, 409, success=False, stale_form=True)
                flash(stale_msg, "warning")
                return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))
            if lock_aes_for_update(assignment_entity_status):
                can_edit = AuthorizationService.can_edit_assignment(
                    assignment_entity_status, current_user
                )
                if not can_edit:
                    flash(_("This assignment was changed by someone else and can no longer be edited."), "warning")
                    if is_ajax:
                        return json_bad_request(
                            _("This assignment was changed by someone else and can no longer be edited."),
                            success=False,
                        )
                    return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))
            try:
                plugin_manager = getattr(current_app, "plugin_manager", None)
                activity_error = (
                    plugin_manager.save_entry_extras(assignment_entity_status, request.form)
                    if plugin_manager is not None
                    else None
                )
                if activity_error:
                    request_transaction_rollback()
                    if is_ajax:
                        return json_bad_request(activity_error, success=False)
                    flash(activity_error, "danger")
                    return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))
                submission_result = FormDataService.process_form_submission(
                    assignment_entity_status, all_sections, csrf_form
                )
                if submission_result.get("sent_for_review"):
                    g.audit_activity_type = "form_sent_for_review"
                elif submission_result.get("submitted"):
                    g.audit_activity_type = "form_submitted"
                if not submission_result['success']:
                    for error in submission_result['validation_errors']:
                        flash(error, "danger")
                    if is_ajax:
                        if submission_result.get('internal_error'):
                            return json_server_error(GENERIC_ERROR_MESSAGE, success=False)
                        msg = '; '.join(submission_result['validation_errors'])
                        return json_bad_request(msg, success=False)
                    else:
                        redirect_url = url_for("assignments.view_assignment", aes_id=assignment_entity_status.id)
                        return redirect(redirect_url)

                if plugin_manager is not None:
                    plugin_manager.after_entry_save(assignment_entity_status, request.form)

                field_changes_tracker = submission_result['field_changes']

                def parse_field_value(value, data_not_available=None, not_applicable=None):
                    """Parse field value to extract meaningful information for display."""
                    if data_not_available:
                        return "Data not available"
                    if not_applicable:
                        return "Not applicable"

                    if value is None:
                        return "N/A"

                    if isinstance(value, dict):
                        if 'mode' in value and 'values' in value:
                            mode = value.get('mode', '')
                            values = value.get('values', {})
                            if mode == 'total' and 'total' in values:
                                return f"Total: {values['total']}"
                            elif mode == 'disaggregated' and values:
                                items = list(values.items())[:3]
                                result = ", ".join([f"{k}: {v}" for k, v in items])
                                if len(values) > 3:
                                    result += f" (+{len(values) - 3} more)"
                                return result
                            else:
                                return str(values)
                        elif 'values' in value:
                            return str(value['values'])
                        else:
                            if 'direct' in value and len(value) == 1:
                                direct_value = value['direct']
                                if isinstance(direct_value, dict):
                                    parts = []
                                    for age_group, count in direct_value.items():
                                        if count and count != 0:
                                            parts.append(f"{age_group}: {count}")
                                    return ", ".join(parts) if parts else "0"
                                else:
                                    return str(direct_value)
                            elif 'total' in value and len(value) == 1:
                                total_value = value['total']
                                if isinstance(total_value, dict):
                                    parts = []
                                    for age_group, count in total_value.items():
                                        if count and count != 0:
                                            parts.append(f"{age_group}: {count}")
                                    return ", ".join(parts) if parts else "0"
                                else:
                                    return str(total_value)
                            elif value.get('_matrix_change') or any(
                                    isinstance(k, str) and '_' in k and not k.startswith('_')
                                    for k in value.keys()):
                                if not value.get('_matrix_change'):
                                    value = dict(value)
                                    value['_matrix_change'] = True
                                return value
                            else:
                                keys = set(value.keys())
                                if keys and keys.issubset({'name', 'code'}):
                                    name = str(value.get('name') or '').strip()
                                    code = str(value.get('code') or '').strip()
                                    if name == '[object Object]':
                                        name = ''
                                    if name and code:
                                        return f"{name} ({code})"
                                    if name or code:
                                        return name or code
                                return str(value)
                    elif isinstance(value, str):
                        return value[:100] + "..." if len(value) > 100 else value
                    else:
                        return str(value)

                meaningful_changes = []

                for change in field_changes_tracker:
                    old_data_not_available = change.get('old_data_not_available', False)
                    new_data_not_available = change.get('new_data_not_available', False)
                    old_not_applicable = change.get('old_not_applicable', False)
                    new_not_applicable = change.get('new_not_applicable', False)

                    old_value_parsed = parse_field_value(change.get('old_value'), old_data_not_available, old_not_applicable)
                    new_value_parsed = parse_field_value(change.get('new_value'), new_data_not_available, new_not_applicable)

                    if old_value_parsed == new_value_parsed:
                        continue

                    if old_value_parsed == 'N/A':
                        change_type = 'added'
                        display_old_value = None
                        display_new_value = new_value_parsed
                    elif new_value_parsed == 'N/A':
                        change_type = 'removed'
                        display_old_value = old_value_parsed
                        display_new_value = None
                    else:
                        change_type = 'updated'
                        display_old_value = old_value_parsed
                        display_new_value = new_value_parsed

                    formatted_change = {
                        'type': change_type,
                        'form_item_id': change.get('form_item_id'),
                        'field_id_kind': change.get('field_id_kind'),
                        'field_name': change.get('field_name', f"Field {change.get('form_item_id', 'Unknown')}"),
                        'old_value': display_old_value,
                        'new_value': display_new_value
                    }
                    meaningful_changes.append(formatted_change)

                if meaningful_changes:
                    try:
                        if len(meaningful_changes) == 1:
                            ch = meaningful_changes[0]
                            summary_key = 'activity.form_data_updated.single'
                            summary_params = {
                                'field': ch['field_name'],
                                'field_id': ch.get('form_item_id'),
                                'field_id_kind': ch.get('field_id_kind'),
                                'old': ch.get('old_value') or '',
                                'new': ch.get('new_value') or '',
                                'change_type': ch.get('type') or 'updated',
                                'template': assignment_entity_status.assigned_form.template.name
                                            if assignment_entity_status
                                            and assignment_entity_status.assigned_form
                                            and assignment_entity_status.assigned_form.template
                                            else None,
                            }
                            activity_description = "Field updated"
                        else:
                            changes_list = []
                            change_type_counts = {'added': 0, 'updated': 0, 'removed': 0}
                            for ch in meaningful_changes:
                                ct = (ch.get('type') or 'updated')
                                change_type_counts[ct] = change_type_counts.get(ct, 0) + 1
                                changes_list.append({
                                    'field': ch.get('field_name', 'Field'),
                                    'field_id': ch.get('form_item_id'),
                                    'field_id_kind': ch.get('field_id_kind'),
                                    'old': ch.get('old_value') or '',
                                    'new': ch.get('new_value') or '',
                                    'change_type': ct
                                })

                            total_changes = len(meaningful_changes)
                            if change_type_counts['added'] == total_changes:
                                activity_description = "Fields added"
                                dominant_type = 'added'
                            elif change_type_counts['removed'] == total_changes:
                                activity_description = "Fields removed"
                                dominant_type = 'removed'
                            elif change_type_counts['updated'] == total_changes:
                                activity_description = "Fields updated"
                                dominant_type = 'updated'
                            else:
                                activity_description = "Fields modified"
                                dominant_type = 'updated'

                            summary_key = 'activity.form_data_updated.multiple'
                            summary_params = {
                                'count': total_changes,
                                'template': assignment_entity_status.assigned_form.template.name,
                                'change_type': dominant_type,
                                'changes': changes_list
                            }

                        log_entity_activity(
                            assignment_entity_status.entity_type,
                            assignment_entity_status.entity_id,
                            'data_update',
                            activity_description,
                            summary_key=summary_key,
                            summary_params=summary_params,
                            related_object_type='form_data',
                            related_object_id=assignment_entity_status.id,
                            assignment_id=assignment_entity_status.id,
                            user_id=current_user.id
                        )
                    except Exception as e:
                        current_app.logger.error(f"Error logging grouped activity: {e}", exc_info=True)

                if submission_result.get('sent_for_review'):
                    notify_assignment_sent_for_review(assignment_entity_status)
                    flash(_("Assignment sent for review successfully."), "success")
                    is_ajax = is_json_request()
                    if is_ajax:
                        return json_ok(
                            message=_("Assignment sent for review successfully."),
                            redirect_url=url_for("main.dashboard"),
                        )
                    return redirect(url_for("main.dashboard"))

                if submission_result.get('submitted'):
                    notify_assignment_submitted(assignment_entity_status)
                    flash(_("Assignment submitted successfully!"), "success")

                    is_ajax = is_json_request()
                    if is_ajax:
                        return json_ok(
                            message=_("Assignment submitted successfully!"),
                            redirect_url=url_for("main.dashboard")
                        )
                    else:
                        return redirect(url_for("main.dashboard"))
                if submission_result.get('page_submitted'):
                    flash(_("Page submitted successfully."), "success")
                    is_ajax = is_json_request()
                    progress = compute_entry_form_progress_metrics(
                        assignment_entity_status,
                        form_template,
                        all_sections,
                    )
                    if is_ajax:
                        return json_ok(
                            message=_("Page submitted successfully."),
                            completion_rate=float(progress['completion_rate']),
                            section_statuses=progress['section_statuses'],
                            section_workflow_statuses=progress.get('section_workflow_statuses') or {},
                            page_workflow_statuses=progress.get('page_workflow_statuses') or {},
                            pages_submitted_count=progress.get('pages_submitted_count', 0),
                            pages_total_count=progress.get('pages_total_count', 0),
                            page_id=submission_result.get('page_id'),
                            page_submitted=True,
                        )
                    return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))
                else:
                    is_ajax = is_json_request()
                    if is_ajax:
                        uploaded_documents = [
                            {
                                'form_item_id': ch['form_item_id'],
                                'submitted_document_id': ch['submitted_document_id'],
                                'filename': ch.get('new_value'),
                            }
                            for ch in (submission_result.get('field_changes') or [])
                            if ch.get('submitted_document_id')
                        ]
                        previous_rate = None
                        raw_previous = getattr(assignment_entity_status, 'completion_rate', None)
                        try:
                            if raw_previous is not None:
                                previous_rate = float(raw_previous)
                        except (TypeError, ValueError):
                            previous_rate = None
                        progress = compute_entry_form_progress_metrics(
                            assignment_entity_status,
                            form_template,
                            all_sections,
                        )
                        current_app.logger.info(
                            "Entry form save returning completion_rate for aes_id=%s: "
                            "previous=%s new=%s",
                            assignment_entity_status.id,
                            previous_rate,
                            progress['completion_rate'],
                        )
                        return json_ok(
                            message="Progress saved successfully.",
                            uploaded_documents=uploaded_documents,
                            completion_rate=float(progress['completion_rate']),
                            section_statuses=progress['section_statuses'],
                            section_workflow_statuses=progress.get('section_workflow_statuses') or {},
                            page_workflow_statuses=progress.get('page_workflow_statuses') or {},
                            pages_submitted_count=progress.get('pages_submitted_count', 0),
                            pages_total_count=progress.get('pages_total_count', 0),
                            page_id=submission_result.get('page_id'),
                        )
                    else:
                        flash("Progress saved successfully.", "success")
                        redirect_url = url_for("assignments.view_assignment", aes_id=assignment_entity_status.id)
                        return redirect(redirect_url)

            except Exception as e:
                request_transaction_rollback()
                error_message = GENERIC_ERROR_MESSAGE
                current_app.logger.exception("Error during data save/submit for AssignmentEntityStatus %s: %s", aes_id, e)

                if is_ajax:
                    return json_server_error(error_message, success=False)
                else:
                    flash(error_message, "danger")
                    return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))
        else:
            current_app.logger.error("CSRF validation failed")
            current_app.logger.error(f"CSRF form errors: {csrf_form.errors}")
            error_message = "Form submission failed due to a security issue or validation errors. Please try again."
            current_app.logger.error(f"CSRF or other form validation failed for ACS {aes_id}. Errors: {csrf_form.errors}")

            if is_ajax:
                return json_bad_request(error_message, success=False)
            else:
                flash(error_message, "danger")
                return redirect(url_for("assignments.view_assignment", aes_id=assignment_entity_status.id))

    plugin_manager = getattr(current_app, "plugin_manager", None)
    if plugin_manager is not None:
        plugin_manager.prepare_entry_values(assignment_entity_status, existing_data_processed)

    template_structure = form_template

    empty_option_ids = AssignmentCompletionService._empty_option_list_ids_for_assignment(
        assignment_entity_status.id,
        form_template.id,
        form_template.published_version_id,
    ) if form_template.published_version_id else frozenset()
    section_statuses = calculate_section_completion_status(
        all_sections,
        existing_data_processed,
        existing_submitted_documents_dict,
        skip_field_ids=empty_option_ids,
    )
    enable_page_submission = bool(getattr(assignment, 'enable_page_submission', False))
    section_workflow_statuses = {}
    page_workflow_statuses = {}
    pages_submitted_count = 0
    pages_total_count = 0
    section_page_ids = {}
    page_first_section_ids = {}
    page_last_section_ids = {}
    if enable_page_submission:
        from app.services.assignments.page_submission_service import (
            page_boundary_section_ids,
            page_progress_counts,
            page_workflow_statuses as _page_workflow_map,
            section_to_page_ids,
            section_workflow_from_pages,
        )
        page_workflow_statuses = _page_workflow_map(
            assignment_entity_status.id, all_sections
        )
        section_workflow_statuses = section_workflow_from_pages(
            assignment_entity_status.id, all_sections
        )
        pages_submitted_count, pages_total_count = page_progress_counts(
            assignment_entity_status.id, all_sections
        )
        section_page_ids = section_to_page_ids(all_sections)
        page_first_section_ids, page_last_section_ids = page_boundary_section_ids(all_sections)
    _entry_lap("section_statuses")

    for section in all_sections:
        if section.section_type == 'dynamic_indicators':
            section.data_entry_display_filters_config = getattr(section, 'data_entry_display_filters_list', [])

    current_locale = (get_locale() or 'en')
    current_locale_short = current_locale.split('_', 1)[0] if isinstance(current_locale, str) else 'en'

    try:
        for page in (published_pages or []):
            page.display_name = get_localized_page_name(page)
    except Exception as e:
        current_app.logger.debug("Page localization failed; continuing without localized page names: %s", e, exc_info=True)

    page_ids_processed = set()
    for section in (all_sections or []):
        if getattr(section, 'page', None) and getattr(section.page, 'id', None) not in page_ids_processed:
            try:
                section.page.display_name = get_localized_page_name(section.page)
            except Exception as e:
                current_app.logger.debug(
                    "Page localization failed for page_id=%s; continuing: %s",
                    getattr(section.page, "id", None),
                    e,
                    exc_info=True,
                )
            page_ids_processed.add(section.page.id)

    for section in (all_sections or []):
        translated_name = None
        nt = getattr(section, 'name_translations', None)
        if isinstance(nt, dict) and nt:
            for k in (current_locale_short, 'en'):
                val = nt.get(k)
                if val and str(val).strip():
                    translated_name = str(val).strip()
                    break
        section.display_name = translated_name if translated_name else getattr(section, 'name', '')

    open_validation_questions = []
    if form_template and getattr(form_template, "enable_data_quality", False):
        try:
            from app.models.validation import ValidationQuestion

            open_validation_questions = (
                ValidationQuestion.query.filter_by(
                    assignment_entity_status_id=assignment_entity_status.id,
                    status="open",
                )
                .order_by(ValidationQuestion.severity, ValidationQuestion.asked_at.desc())
                .all()
            )
        except Exception:
            open_validation_questions = []

    discussion_comments = []
    has_discussion_section = any(
        getattr(sec, 'section_type', None) == 'discussion' for sec in (all_sections or [])
    )
    if form_template and (getattr(form_template, 'enable_discussion', False) or has_discussion_section):
        discussion_cfg = getattr(form_template, 'discussion_config', None) or {}
        sort_newest_first = (
            isinstance(discussion_cfg, dict)
            and discussion_cfg.get('sort_order') == 'newest_first'
        )
        comment_query = SubmissionDiscussionComment.query.filter_by(
            assignment_entity_status_id=assignment_entity_status.id,
        )
        order_clause = (
            SubmissionDiscussionComment.created_at.desc()
            if sort_newest_first
            else SubmissionDiscussionComment.created_at.asc()
        )
        discussion_comments = comment_query.order_by(order_clause).all()

    from app.routes.main.helpers import (
        format_activity_value,
        get_assignment_data_change_history,
        get_assignment_status_change_history,
        matrix_activity_has_visible_changes,
        render_matrix_change,
    )

    assignment_data_history = None
    assignment_status_history = None
    try:
        assignment_data_history = get_assignment_data_change_history(
            assignment_entity_status.id
        )
    except Exception as history_exc:
        current_app.logger.warning(
            "Could not load change history for assignment %s: %s",
            assignment_entity_status.id,
            history_exc,
        )
    try:
        assignment_status_history = get_assignment_status_change_history(
            assignment_entity_status.id
        )
    except Exception as status_history_exc:
        current_app.logger.warning(
            "Could not load status history for assignment %s: %s",
            assignment_entity_status.id,
            status_history_exc,
        )

    _entry_lap("pre_render")
    try:
        entry_assignment_year = VariableResolutionService.get_assignment_year(assignment)
    except Exception:
        current_app.logger.debug("entry assignment year resolve failed", exc_info=True)
        entry_assignment_year = None
    # Do not switch to stream_template: Flask-SQLAlchemy removes the session before a
    # streamed body renders, and this template lazy-loads ORM relationships.
    response = render_template(
        "forms/entry_form/entry_form.html",
        open_validation_questions=open_validation_questions,
        completion_rate=(
            round(float(assignment_entity_status.completion_rate), 1)
            if assignment_entity_status.completion_rate is not None
            else None
        ),
        assignment_entity_status_id_for_rate=assignment_entity_status.id,
        template_structure=template_structure,
        sections=db_sections,
        all_sections=all_sections,
        published_pages=published_pages,
        assignment_status=assignment_entity_status,
        assignment=assignment,
        existing_data=existing_data_processed,
        existing_submitted_documents=existing_submitted_documents_dict,
        entity_repo_document_ids=entity_repo_document_ids,
        documents_library_url=documents_library_url_for_current_user(),
        can_edit=can_edit,
        live_matrix_lookups=live_matrix_lookups,
        review_enabled=review_enabled_flag,
        is_delegation_user=is_delegation_user_flag,
        can_send_for_review=can_send_for_review_flag,
        can_finalize_submit=can_finalize_submit_flag,
        can_return_for_revision=can_return_for_revision_flag,
        csrf_form=csrf_form,
        sex_categories=SEX_CATEGORIES,
        form_type="assignment",
        section_statuses=section_statuses,
        enable_page_submission=enable_page_submission,
        section_workflow_statuses=section_workflow_statuses,
        page_workflow_statuses=page_workflow_statuses,
        pages_submitted_count=pages_submitted_count,
        pages_total_count=pages_total_count,
        section_page_ids=section_page_ids,
        page_first_section_ids=page_first_section_ids,
        page_last_section_ids=page_last_section_ids,
        available_indicators_by_section=available_indicators_by_section,
        slugify_age_group=slugify_age_group,
        config=Config,
        QuestionType=QuestionType,
        isinstance=isinstance,
        json=json,
        hasattr=hasattr,
        get_localized_country_name=get_localized_country_name,
        form_action=url_for("assignments.view_assignment", aes_id=assignment_entity_status.id),
        translation_key=get_translation_key(),
        get_localized_indicator_definition=get_localized_indicator_definition,
        get_localized_indicator_type=get_localized_indicator_type,
        get_localized_indicator_unit=get_localized_indicator_unit,
        get_localized_template_name=get_localized_template_name,
        get_assignment_year=VariableResolutionService.get_assignment_year,
        get_assignment_year_from_period_name=VariableResolutionService.get_assignment_year_from_period_name,
        entry_assignment_year=entry_assignment_year,
        plugin_manager=current_app.plugin_manager if hasattr(current_app, 'plugin_manager') else None,
        form_integration=current_app.form_integration if hasattr(current_app, 'form_integration') else None,
        template_id=form_template.id,
        form_version_id=form_template.published_version_id,
        assignment_entity_status_id=assignment_entity_status.id,
        template_variables=variable_configs if 'variable_configs' in locals() else {},
        live_label_bindings=live_label_bindings if 'live_label_bindings' in locals() else {},
        form_features=form_features,
        discussion_comments=discussion_comments,
        assignment_data_history=assignment_data_history,
        assignment_status_history=assignment_status_history,
        format_activity_value=format_activity_value,
        render_matrix_change=render_matrix_change,
        matrix_activity_has_visible_changes=matrix_activity_has_visible_changes,
        # Defer heavy chatbot modules (12 ES modules, ~567 KB) on entry form pages.
        # The chatbot is initialised lazily by entry_form.html after formInitialized instead.
        skip_layout_chatbot=True,
    )
    _entry_lap("render")
    return response


def _preview_period_sort_key(period_name: str):
    """Group project cycles by reference, then by slot (Y1Q1 … Y1Q3, Final).

    A reverse name sort puts Y1Q3 ahead of Y1Q1 because "3" > "1".
    """
    from app.services.projects.monitoring import slot_sort_key
    from app.services.projects.service import parse_cycle_slot

    raw = (period_name or "").strip()
    slot = parse_cycle_slot(raw)
    if slot and raw != slot:
        prefix = raw[: raw.rfind(slot)].strip(" ·-").casefold()
    else:
        prefix = "" if slot else raw.casefold()
    return (prefix, slot_sort_key(slot or raw), raw.casefold())


def _preview_period_name_options(template_id, entity_type=None, entity_id=None):
    """Period names for the template-preview assignment dropdown.

    With no entity selected, every period on the template is listed. With a
    view-as entity, only periods assigned to that entity are listed. A country
    also includes project-cycle assignments for projects in that country.
    """
    query = db.session.query(AssignedForm.period_name).filter(
        AssignedForm.template_id == template_id
    )
    if entity_type and entity_id:
        from app.routes.main.helpers import dashboard_assignment_entity_filter

        query = query.join(
            AssignmentEntityStatus,
            AssignmentEntityStatus.assigned_form_id == AssignedForm.id,
        ).filter(dashboard_assignment_entity_filter(entity_type, int(entity_id)))
    rows = query.distinct().all()
    names = [row[0] for row in rows if row and row[0]]
    return sorted(names, key=_preview_period_sort_key)


def _preview_template_impl(template_id):
    """Preview a form template using existing form processing logic."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.routes.admin.shared import check_template_access
    if not AuthorizationService.has_rbac_permission(current_user, "admin.templates.view"):
        flash(_("Access denied."), "warning")
        return redirect(url_for("main.dashboard"))
    if not check_template_access(template_id, current_user.id):
        flash(_("Access denied."), "warning")
        return redirect(url_for("main.dashboard"))

    from app.models import FormTemplate
    from app.models.forms import FormTemplateVersion, FormPage

    template = FormTemplate.query.get_or_404(template_id)

    requested_version_id = request.args.get('version_id', type=int)
    selected_version = None
    if requested_version_id:
        selected_version = FormTemplateVersion.query.filter_by(id=requested_version_id, template_id=template.id).first()
    if not selected_version and template.published_version_id:
        selected_version = FormTemplateVersion.query.get(template.published_version_id)
    if not selected_version:
        selected_version = FormTemplateVersion.query.filter_by(template_id=template.id).order_by(FormTemplateVersion.created_at.desc()).first()

    selected_version_id = selected_version.id if selected_version else None

    from app.models.assignments import AssignedForm, AssignmentEntityStatus
    from app.models.enums import EntityType
    from app import db

    requested_period_name = (request.args.get("period_name") or "").strip()
    selected_period_name = requested_period_name

    requested_view_as = (request.args.get("view_as") or "").strip()
    selected_entity_type = None
    selected_entity_id = None
    if requested_view_as and ":" in requested_view_as:
        try:
            et, eid_str = requested_view_as.split(":", 1)
            eid = int(eid_str)
            allowed_types = {e.value for e in EntityType}
            if et in allowed_types and eid > 0:
                selected_entity_type = et
                selected_entity_id = eid
        except Exception as e:
            current_app.logger.debug("view_as parse failed: %s", e)
            selected_entity_type = None
            selected_entity_id = None

    preview_view_as_options = []
    try:
        option_rows = []
        from app.models.core import UserEntityPermission

        # Full ORM loads of every NS local unit / branch make preview multi-second
        # for admins. Prefer ID-only queries for the common catalog types, and merge
        # the current user's permissions for deep NS hierarchy entities.
        _preview_full_catalog_types = {
            EntityType.country.value,
            EntityType.national_society.value,
            EntityType.division.value,
            EntityType.department.value,
            EntityType.regional_office.value,
            EntityType.cluster_office.value,
        }

        def _append_active_entity_ids(entity_type):
            model_cls = EntityService.ENTITY_MODEL_MAP.get(entity_type)
            if not model_cls:
                return
            q = db.session.query(model_cls.id)
            if hasattr(model_cls, "is_active"):
                q = q.filter(model_cls.is_active.is_(True))
            for (eid,) in q.all():
                if eid:
                    option_rows.append((entity_type, int(eid)))

        if AuthorizationService.is_admin(current_user) or AuthorizationService.is_system_manager(current_user):
            for et in _preview_full_catalog_types:
                try:
                    _append_active_entity_ids(et)
                except Exception as e:
                    current_app.logger.debug("preview entity id query failed for %s: %s", et, e)
            perms = UserEntityPermission.query.filter_by(user_id=current_user.id).all()
            for p in perms:
                if not p:
                    continue
                et = getattr(p, "entity_type", None)
                eid = getattr(p, "entity_id", None)
                if et and eid:
                    option_rows.append((et, int(eid)))
        else:
            perms = UserEntityPermission.query.filter_by(user_id=current_user.id).all()
            for p in perms:
                if not p:
                    continue
                et = getattr(p, "entity_type", None)
                eid = getattr(p, "entity_id", None)
                if et and eid:
                    option_rows.append((et, int(eid)))

        # Keep the currently selected view_as entity even if outside the catalog above.
        if selected_entity_type and selected_entity_id:
            option_rows.append((selected_entity_type, int(selected_entity_id)))

        seen = set()
        enriched = []
        name_map = EntityService.batch_entity_names(
            option_rows, include_hierarchy=True, localized=True,
        ) if option_rows else {}
        type_labels = {}
        for et, eid in option_rows:
            key = (et, eid)
            if key in seen:
                continue
            seen.add(key)
            try:
                if et not in type_labels:
                    type_labels[et] = EntityService.get_entity_type_label(et)
                name = name_map.get(key) or f"{et}:{eid}"
                label = f"{type_labels[et]}: {name}"
            except Exception as e:
                current_app.logger.debug("entity preview label failed: %s", e)
                label = f"{et}:{eid}"
            enriched.append((label, et, eid))

        for label, et, eid in sorted(enriched, key=lambda x: (x[0] or "").lower()):
            preview_view_as_options.append({"value": f"{et}:{eid}", "label": label})
    except Exception as e:
        current_app.logger.debug("preview_view_as_options failed: %s", e)

    preview_period_name_options = []
    try:
        preview_period_name_options = _preview_period_name_options(
            template.id,
            selected_entity_type,
            selected_entity_id,
        )
    except Exception as e:
        current_app.logger.debug("preview_period_name_options failed: %s", e)
        preview_period_name_options = []

    all_sections = FormSection.query.filter_by(template_id=template.id, version_id=selected_version_id).order_by(FormSection.order).all()

    class MockACS:
        def __init__(self, template, period_name, entity_type=None, entity_id=None):
            self.id = 0
            self.status = 'Preview Mode'
            self.due_date = None
            self.entity_type = entity_type
            self.entity_id = entity_id

            mock_assignment = type('MockAssignment', (), {})()
            mock_assignment.template = template
            mock_assignment.period_name = period_name or 'Preview Period'
            # Mirror the AssignedForm columns/relationship most commonly read directly
            # (without getattr) elsewhere — e.g. variable_resolution_service's period-year
            # resolution — so preview mode degrades to the intended "derive year from
            # period_name" fallback instead of AttributeError.
            mock_assignment.period_start = None
            mock_assignment.period_end = None
            mock_assignment.period_id = None
            mock_assignment.reporting_period = None
            # "Preview Period" has no year, so [assignment_year] blanks out and
            # [[assignment_year]+1] stays literal in table group headers. Until the
            # viewer picks a period, use the current calendar year.
            from app.services.forms.variable_resolution_service import VariableResolutionService
            if VariableResolutionService.get_assignment_year(mock_assignment) is None:
                from datetime import date
                mock_assignment.period_end = date(date.today().year, 12, 31)
            self.assigned_form = mock_assignment

            self._placeholder_country = TemplatePreparationService.create_preview_mock_country()

        @property
        def entity(self):
            """Entity object for non-country entity previews."""
            if not self.entity_type or not self.entity_id:
                return None
            try:
                return EntityService.get_entity(self.entity_type, int(self.entity_id))
            except Exception as e:
                current_app.logger.debug("MockACS.entity get_entity failed: %s", e)
                return None

        @property
        def country(self):
            """Country for the preview context (used heavily by templates and JS)."""
            if not self.entity_type or not self.entity_id:
                return self._placeholder_country
            try:
                c = EntityService.get_country_for_entity(self.entity_type, int(self.entity_id))
                return c or self._placeholder_country
            except Exception as e:
                current_app.logger.debug("MockACS.country failed: %s", e)
                return self._placeholder_country

        @property
        def country_id(self):
            """Compatibility helper for legacy code that expects country_id."""
            try:
                if self.entity_type == EntityType.country.value and self.entity_id:
                    return int(self.entity_id)
                c = self.country
                return int(c.id) if c and hasattr(c, "id") else None
            except Exception as e:
                current_app.logger.debug("MockACS.country_id failed: %s", e)
                return None

    mock_acs = MockACS(
        template,
        selected_period_name,
        entity_type=selected_entity_type,
        entity_id=selected_entity_id,
    )

    for section in all_sections:
        section.fields_ordered = get_form_items_for_section(section, mock_acs)

    published_pages = FormPage.query.filter_by(template_id=template.id, version_id=selected_version_id).order_by(FormPage.order).all()
    for page in published_pages:
        page.display_name = get_localized_page_name(page)

    page_ids_processed = set()
    for section in all_sections:
        if section.page and section.page.id not in page_ids_processed:
            section.page.display_name = get_localized_page_name(section.page)
            page_ids_processed.add(section.page.id)

    for section in all_sections:
        if section.name_translations:
            current_locale = get_locale()
            translated_name = section.name_translations.get(current_locale)

            if translated_name and translated_name.strip():
                section.display_name = translated_name
            else:
                section.display_name = section.name
        else:
            section.display_name = section.name

    for section in all_sections:
        if section.section_type == 'dynamic_indicators':
            section.data_entry_display_filters_config = getattr(section, 'data_entry_display_filters_list', [])

    available_indicators_by_section = TemplatePreparationService._prepare_available_indicators(all_sections)

    csrf_form = FlaskForm()

    variable_configs = {}
    try:
        from app.services.forms.variable_resolution_service import VariableResolutionService
        if selected_version:
            variable_configs = getattr(selected_version, "variables", None) or {}
            resolved_variables = VariableResolutionService.resolve_variables(
                selected_version,
                mock_acs
            )

            for section in all_sections:
                if hasattr(section, 'display_name') and section.display_name and resolved_variables:
                    try:
                        section._display_name_resolved = VariableResolutionService.replace_variables_in_text(
                            section.display_name,
                            resolved_variables,
                            variable_configs
                        )
                    except Exception as e:
                        current_app.logger.debug("section display_name replace failed: %s", e)

                for field in getattr(section, 'fields_ordered', []) or []:
                    if not field or not hasattr(field, 'id'):
                        continue

                    if hasattr(field, 'label') and field.label and resolved_variables:
                        try:
                            field._display_label = VariableResolutionService.replace_variables_in_text(
                                field.label,
                                resolved_variables,
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.debug("field label replace failed: %s", e)

                    if hasattr(field, 'display_label') and field.display_label and resolved_variables:
                        try:
                            field._display_label_resolved = VariableResolutionService.replace_variables_in_text(
                                field.display_label,
                                resolved_variables,
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.debug("field display_label replace failed: %s", e)

                    short_label = None
                    if isinstance(getattr(field, 'config', None), dict):
                        short_label = field.config.get('entry_display_label')
                    if short_label and resolved_variables and '[' in str(short_label):
                        try:
                            field._entry_display_label_resolved = VariableResolutionService.replace_variables_in_text(
                                str(short_label).strip(),
                                resolved_variables,
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.debug("field entry_display_label replace failed: %s", e)

                    if hasattr(field, 'definition') and field.definition and resolved_variables:
                        try:
                            field._display_definition = VariableResolutionService.replace_variables_in_text(
                                field.definition,
                                resolved_variables,
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.debug("field definition replace failed: %s", e)

                    if hasattr(field, 'description') and field.description and resolved_variables:
                        try:
                            field._display_description = VariableResolutionService.replace_variables_in_text(
                                field.description,
                                resolved_variables,
                                variable_configs
                            )
                        except Exception as e:
                            current_app.logger.debug("field description replace failed: %s", e)

                    if hasattr(field, 'item_type') and field.item_type == 'matrix' and hasattr(field, 'config') and field.config:
                        try:
                            matrix_config = field.config.get('matrix_config') if isinstance(field.config, dict) and 'matrix_config' in field.config else field.config
                            if isinstance(matrix_config, dict):
                                row_mode = matrix_config.get('row_mode', 'manual')
                                if row_mode == 'manual' or not row_mode:
                                    resolved_preview = VariableResolutionService.resolve_matrix_display_rows(
                                        matrix_config,
                                        resolved_variables,
                                        variable_configs,
                                        replace_fn=lambda text: VariableResolutionService.replace_variables_in_text(
                                            text,
                                            resolved_variables,
                                            variable_configs,
                                        ),
                                    )
                                    if resolved_preview is not None:
                                        field._display_matrix_rows = resolved_preview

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
                                if resolved_columns is not None:
                                    field._display_matrix_columns = resolved_columns
                                if resolved_groups is not None:
                                    field._display_matrix_column_groups = resolved_groups
                        except Exception as e:
                            current_app.logger.debug("matrix row variable replace failed: %s", e)
    except Exception as e:
        current_app.logger.debug("Preview variable resolution failed: %s", e)
        variable_configs = {}

    live_label_bindings = {}
    try:
        from app.utils.forms.live_label_variables import build_live_label_bindings
        live_label_bindings = build_live_label_bindings(
            sections=all_sections,
            variable_configs=variable_configs,
            resolved_variables=resolved_variables if 'resolved_variables' in locals() else {},
            template_id=template.id,
            assignment_entity_status=mock_acs,
        )
    except Exception as e:
        current_app.logger.debug("Preview live label variable binding failed: %s", e)
        live_label_bindings = {}

    section_statuses = {section.name: 'Not Started' for section in all_sections}

    from app.services.forms.variable_resolution_service import VariableResolutionService

    form_features = build_entry_form_features(all_sections, template, assigned_form=mock_acs.assigned_form)

    return render_template("forms/entry_form/entry_form.html",
                         title=_("Preview: %(name)s", name=get_localized_template_name(template)),
                         assignment=mock_acs.assigned_form,
                         assignment_status=mock_acs,
                         template_structure=template,
                         all_sections=all_sections,
                         form=csrf_form,
                         csrf_form=csrf_form,
                         published_pages=published_pages,
                         existing_data={},
                         existing_submitted_documents={},
                         entity_repo_document_ids=frozenset(),
                         documents_library_url=documents_library_url_for_current_user(),
                         section_statuses=section_statuses,
                         slugify_age_group=slugify_age_group,
                         config=Config,
                         can_edit=True,
                         live_matrix_lookups=True,
                         # Explicit False: overrides the globally-injected `can_return_for_revision`
                         # RBAC helper (app/routes/main/__init__.py), which is a callable and would
                         # otherwise be truthy here, wrongly rendering the standalone "return for
                         # revision" form (entry_form.html) against a non-existent mock assignment.
                         can_return_for_revision=False,
                         QuestionType=QuestionType,
                         isinstance=isinstance,
                         json=json,
                         hasattr=hasattr,
                         available_indicators_by_section=available_indicators_by_section,
                         get_localized_country_name=get_localized_country_name,
                         get_localized_indicator_definition=get_localized_indicator_definition,
                         get_localized_indicator_type=get_localized_indicator_type,
                         get_localized_indicator_unit=get_localized_indicator_unit,
                         get_localized_template_name=get_localized_template_name,
                         get_assignment_year=VariableResolutionService.get_assignment_year,
                         get_assignment_year_from_period_name=VariableResolutionService.get_assignment_year_from_period_name,
                         entry_assignment_year=VariableResolutionService.get_assignment_year(mock_acs.assigned_form),
                         is_preview_mode=True,
                         template_id=template.id,
                         template_variables=variable_configs,
                         live_label_bindings=live_label_bindings,
                         preview_version_id=selected_version_id,
                         preview_selected_view_as=(f"{selected_entity_type}:{selected_entity_id}" if selected_entity_type and selected_entity_id else ""),
                         preview_selected_period_name=selected_period_name,
                         preview_view_as_options=preview_view_as_options,
                         preview_period_name_options=preview_period_name_options,
                         form_features=form_features,
                         # Same as assignment entry: defer chatbot JS until formInitialized.
                         skip_layout_chatbot=True,
                         plugin_manager=current_app.plugin_manager if hasattr(current_app, 'plugin_manager') else None,
                         form_integration=current_app.form_integration if hasattr(current_app, 'form_integration') else None)
