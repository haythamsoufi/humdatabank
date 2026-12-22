"""Form item creation (factory) helpers for the form_builder package."""

from contextlib import suppress
from flask import flash, current_app
from app import db
from app.models import FormItem, FormSection, QuestionType, LookupList, IndicatorBank
from app.models.item_types import canonical_field_type, is_scalar_item_type
from app.utils.database.transactions import request_transaction_rollback
from config.config import Config
from .item_updaters import is_conditions_meaningful, sanitize_blank_body_html
from .item_config_fields import build_create_config_base
from .field_parsing import coerce_single_text, make_field_reader, parse_translations_json
import json


def _apply_validation_message_translations(form_item, raw, *, clear=False):
    """Persist validation_message_translations from form JSON, or clear them."""
    if clear:
        form_item.validation_message_translations = None
        return
    supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))
    form_item.validation_message_translations = parse_translations_json(raw, supported_codes)


def _apply_validation_message(form_item, raw):
    """Persist validation_message, flattening duplicate JSON / PG-array values."""
    form_item.validation_message = coerce_single_text(raw)


def _create_form_item(template, section, form_data, item_type):
    """Unified function for creating form items (indicators, questions, document fields)"""
    # Get the last order for proper sequencing (exclude archived items)
    last_item = FormItem.query.filter_by(section_id=section.id, archived=False).order_by(FormItem.order.desc()).first()
    order = (last_item.order + 1) if last_item else 1

    if item_type == 'indicator':
        return _create_indicator_form_item(template, section, form_data, order)
    elif item_type == 'question' or is_scalar_item_type(item_type):
        return _create_question_form_item(template, section, form_data, order, data_type=item_type if is_scalar_item_type(item_type) else None)
    elif item_type in ('document_field', 'matrix') or item_type.startswith('plugin_'):
        if item_type == 'document_field':
            created = _create_document_field_form_item(template, section, form_data, order)
        elif item_type == 'matrix':
            created = _create_matrix_form_item(template, section, form_data, order)
        else:
            created = _create_plugin_form_item(template, section, form_data, item_type, order)
        if created is not None:
            # Optional standard-indicator link posted by the shared modal section.
            from .item_updaters import _apply_optional_indicator_link, _apply_indicator_text_binding
            _apply_optional_indicator_link(created, form_data)
            _apply_indicator_text_binding(created, form_data)
        return created
    elif item_type == 'image':
        return _create_image_form_item(template, section, form_data, order)
    else:
        flash(f"Unknown item type: {item_type}", "danger")
        return None


def _create_indicator_form_item(template, section, form_data, default_order):
    """Create a new indicator form item"""
    # Use the provided default order
    order = default_order

    get_field_value = make_field_reader(form_data, 'add_ind_modal-')

    # Get indicator bank
    indicator_bank_id_raw = get_field_value('indicator_bank_id')
    indicator_bank_id_int = None
    try:
        if indicator_bank_id_raw:
            indicator_bank_id_int = int(indicator_bank_id_raw)
    except (ValueError, TypeError):
        indicator_bank_id_int = None

    indicator_bank = IndicatorBank.query.get(indicator_bank_id_int) if indicator_bank_id_int else None

    # Handle order field - use form value if valid, otherwise use calculated default
    order_value = get_field_value('order', '')
    if order_value and str(order_value).strip():
        with suppress(ValueError, TypeError):
            order = float(order_value)

    # Determine custom definition (store only if provided; otherwise rely on bank fallback at render time)
    _custom_def_val = None
    try:
        _def_raw = get_field_value('definition', '')
        if _def_raw and str(_def_raw).strip():
            _custom_def_val = str(_def_raw).strip()
    except Exception as e:
        current_app.logger.debug("_custom_def_val parse failed: %s", e)
        _custom_def_val = None

    stored_type = canonical_field_type(
        indicator_bank.type if indicator_bank else None,
        fallback='number',
    )
    # Create FormItem. item_type is the data type; the bank link is optional metadata.
    form_item = FormItem(
        item_type=stored_type,
        section_id=section.id,
        template_id=template.id,  # Add template_id
        version_id=section.version_id,
        label=(get_field_value('label', '') or (indicator_bank.name if indicator_bank else 'Indicator')),
        type=stored_type,
        unit=indicator_bank.unit if indicator_bank else '',
        indicator_type_id=indicator_bank.indicator_type_id if indicator_bank else None,
        indicator_unit_id=indicator_bank.indicator_unit_id if indicator_bank else None,
        order=order,
        definition=_custom_def_val,
        indicator_bank_id=indicator_bank_id_int if indicator_bank_id_int else None
    )

    # Initialize config with default values
    config = build_create_config_base(form_data)
    config.update({
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
        'default_value': None,
    })

    # Default value (optional): literal or template variable like [var_name]
    try:
        dv_raw = get_field_value('default_value', '')
        dv_raw = str(dv_raw).strip() if dv_raw is not None else ''
        if dv_raw:
            config['default_value'] = dv_raw
    except Exception as e:
        current_app.logger.debug("default_value config update failed: %s", e)

    # Handle disaggregation options
    current_app.logger.debug("DISAGG_DEBUG: Processing disaggregation options")
    current_app.logger.debug(f"DISAGG_DEBUG: Form data keys: {list(form_data.keys())}")

    # Try both unprefixed and prefixed versions
    disagg_options = form_data.getlist('allowed_disaggregation_options')
    current_app.logger.debug(f"DISAGG_DEBUG: Unprefixed options: {disagg_options}")

    if not disagg_options:
        # Try with prefix
        disagg_options = form_data.getlist('add_ind_modal-allowed_disaggregation_options')
        current_app.logger.debug(f"DISAGG_DEBUG: Prefixed options: {disagg_options}")

    if disagg_options:
        current_app.logger.debug(f"DISAGG_DEBUG: Setting options in config: {disagg_options}")
        config['allowed_disaggregation_options'] = disagg_options
    else:
        current_app.logger.warning("DISAGG_DEBUG: No disaggregation options found in form data")

    # Handle age groups config
    age_groups_json = get_field_value('age_groups_config')
    if age_groups_json:
        try:
            config['age_groups_config'] = json.loads(age_groups_json)
        except json.JSONDecodeError:
            config['age_groups_config'] = age_groups_json  # Store as string if JSON parsing fails

    # Set the consolidated config
    form_item.config = config

    # Handle conditions (save only if meaningful)
    _rel = get_field_value('relevance_condition', '') or ''
    _val = get_field_value('validation_condition', '') or ''
    form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None
    form_item.validation_condition = _val if is_conditions_meaningful(_val) else None
    _apply_validation_message(form_item, get_field_value('validation_message', ''))
    _apply_validation_message_translations(form_item, get_field_value('validation_message_translations', ''))

    # Save translations if provided
    with suppress(Exception):
        label_translations_raw = get_field_value('label_translations', '')
        if label_translations_raw:
            import json as _json
            lt = _json.loads(label_translations_raw)
            supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))
            filtered_translations = {}
            if isinstance(lt, dict):
                for k, v in lt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and str(v).strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        filtered_translations[code] = str(v).strip()
            form_item.label_translations = filtered_translations or None
    with suppress(Exception):
        definition_translations_raw = get_field_value('definition_translations', '')
        if definition_translations_raw:
            import json as _json
            dt = _json.loads(definition_translations_raw)
            supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))
            filtered_translations = {}
            if isinstance(dt, dict):
                for k, v in dt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and str(v).strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        filtered_translations[code] = str(v).strip()
            form_item.definition_translations = filtered_translations or None

    db.session.add(form_item)
    db.session.flush()

    return form_item


def _create_question_form_item(template, section, form_data, default_order, data_type=None):
    """Create a new question form item"""
    # Use the provided default order
    order = default_order

    get_field_value = make_field_reader(form_data, 'add_q_modal-')

    # Get question type. A data-type tile posts item_type='number' (and so on)
    # without a separate question_type field.
    question_type_str = get_field_value('question_type') or (
        data_type if data_type and data_type != 'question' else None
    )
    if not question_type_str:
        flash("Question type is required", "danger")
        return None

    try:
        question_type = QuestionType(question_type_str)
    except ValueError:
        flash(f"Invalid question type: {question_type_str}", "danger")
        return None

    # Handle order field - use form value if valid, otherwise use calculated default
    order_value = get_field_value('order', '')
    if order_value and str(order_value).strip():
        with suppress(ValueError, TypeError):
            order = float(order_value)

    # Create FormItem
    # Blank/note questions may keep an empty label. Others fall back to the linked
    # indicator name (below) and then to a generic default.
    question_label = get_field_value('label', '')

    _raw_def = get_field_value('definition', '') or ''
    _definition = (
        sanitize_blank_body_html(_raw_def) if question_type.value == 'blank' else _raw_def
    )
    stored_type = canonical_field_type(question_type.value, fallback='text')
    form_item = FormItem(
        item_type=stored_type,
        section_id=section.id,
        template_id=template.id,  # Add template_id
        version_id=section.version_id,
        label=question_label or '',  # Allow empty label for blank questions
        type=stored_type,
        unit=(get_field_value('unit', '') or '').strip() or None,
        order=order,
        definition=_definition,
    )

    # Initialize config with default values
    config = build_create_config_base(form_data)
    config.update({
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
    })

    if question_type.value == 'blank':
        config['is_required'] = False
        config['allow_data_not_available'] = False
        config['allow_not_applicable'] = False

    # Set the consolidated config
    form_item.config = config

    # Optional standard-indicator link and its reporting settings (disaggregation, default).
    from .item_updaters import (
        _apply_default_value,
        _apply_indicator_reporting_settings,
        _apply_indicator_text_binding,
        _apply_optional_indicator_link,
        _enforce_indicator_reporting_rules,
        _use_bank_label_when_empty,
    )
    _apply_optional_indicator_link(form_item, form_data)
    _apply_indicator_text_binding(form_item, form_data)
    _use_bank_label_when_empty(form_item)
    if not form_item.label and question_type.value != 'blank':
        form_item.label = 'Question'
    _apply_default_value(form_item, form_data)
    _apply_indicator_reporting_settings(form_item, form_data)
    _enforce_indicator_reporting_rules(form_item)

    # Handle options vs calculated lists
    options_source = get_field_value('options_source') or 'manual'
    is_choice_type = question_type.value in ['single_choice', 'multiple_choice']

    if is_choice_type and options_source == 'calculated':
        # Calculated list fields
        lookup_list_id_raw = get_field_value('lookup_list_id')

        # Handle plugin lookup lists (including emergency_operations)
        if lookup_list_id_raw and not lookup_list_id_raw.isdigit():
            # This is a plugin lookup list (non-numeric ID)
            form_item.lookup_list_id = lookup_list_id_raw
            # Display column: provided or default to 'name'
            display_column = get_field_value('list_display_column')
            if not display_column:
                # Prefer sensible defaults for known system/plugin lists
                if lookup_list_id_raw == 'reporting_currency':
                    display_column = 'code'
                else:
                    display_column = 'name'  # Generic default
            form_item.list_display_column = display_column
        else:
            # Regular lookup list from database
            lookup_list_id_int = None
            try:
                if lookup_list_id_raw:
                    lookup_list_id_int = int(lookup_list_id_raw)
            except (ValueError, TypeError):
                lookup_list_id_int = None

            lookup_obj = LookupList.query.get(lookup_list_id_int) if lookup_list_id_int else None
            form_item.lookup_list_id = lookup_list_id_int if lookup_obj else None

            display_column = get_field_value('list_display_column')
            if not display_column and lookup_obj and getattr(lookup_obj, 'columns_config', None):
                try:
                    display_column = lookup_obj.columns_config[0]['name'] if lookup_obj.columns_config else None
                except Exception as e:
                    current_app.logger.debug("columns_config display_column (edit) failed: %s", e)
                    display_column = None
            form_item.list_display_column = display_column

        filters_json_raw = get_field_value('list_filters_json')
        try:
            form_item.list_filters_json = json.loads(filters_json_raw) if filters_json_raw else None
        except (json.JSONDecodeError, TypeError):
            form_item.list_filters_json = None

        # Persist plugin-specific config for configurable lists (e.g. Emergency Operations)
        question_plugin_config_raw = get_field_value('question_plugin_config')
        if question_plugin_config_raw:
            try:
                question_plugin_config = json.loads(question_plugin_config_raw)
                if not isinstance(form_item.config, dict):
                    form_item.config = {}
                form_item.config = {**form_item.config, 'question_plugin_config': question_plugin_config}
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(form_item, 'config')
            except (json.JSONDecodeError, TypeError):
                current_app.logger.debug("Invalid question_plugin_config JSON, ignoring")

        # Ensure manual options cleared
        form_item.options_json = None
    else:
        # Manual options (or non-choice type): persist options_json, clear list references
        options_json_str = get_field_value('options_json')
        if options_json_str:
            try:
                parsed_options = json.loads(options_json_str)
            except json.JSONDecodeError:
                parsed_options = None
            form_item.options_json = parsed_options if isinstance(parsed_options, list) else None
        else:
            form_item.options_json = None

        form_item.lookup_list_id = None
        form_item.list_display_column = None
        form_item.list_filters_json = None

    # Handle conditions (save only if meaningful)
    _rel = get_field_value('relevance_condition', '') or ''
    form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None
    if question_type.value == 'blank':
        form_item.validation_condition = None
        form_item.validation_message = None
        _apply_validation_message_translations(form_item, None, clear=True)
    else:
        _val = get_field_value('validation_condition', '') or ''
        form_item.validation_condition = _val if is_conditions_meaningful(_val) else None
        _apply_validation_message(form_item, get_field_value('validation_message', ''))
        _apply_validation_message_translations(form_item, get_field_value('validation_message_translations', ''))

    # Persist label and definition translations submitted with the creation form
    supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))

    label_translations_raw = get_field_value('label_translations', '')
    if label_translations_raw:
        try:
            lt = json.loads(label_translations_raw)
            if isinstance(lt, dict):
                filtered = {}
                for k, v in lt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        filtered[code] = v.strip()
                form_item.label_translations = filtered or None
        except (json.JSONDecodeError, TypeError):
            pass

    definition_translations_raw = get_field_value('definition_translations', '')
    if definition_translations_raw:
        try:
            dt = json.loads(definition_translations_raw)
            is_blank = question_type.value == 'blank'
            if isinstance(dt, dict):
                filtered = {}
                for k, v in dt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        value = v.strip()
                        filtered[code] = sanitize_blank_body_html(value) if is_blank else value
                form_item.definition_translations = filtered or None
        except (json.JSONDecodeError, TypeError):
            pass

    db.session.add(form_item)
    db.session.flush()

    return form_item


def _create_document_field_form_item(template, section, form_data, default_order):
    """Create a new document field form item"""
    # Use the provided default order
    order = default_order

    get_field_value = make_field_reader(form_data, 'doc_field-')

    # Use section_id from form if provided, otherwise use the section parameter
    form_section_id = get_field_value('section_id')
    target_section_id = int(form_section_id) if form_section_id else section.id
    target_section = FormSection.query.get(target_section_id)

    # Handle order field - use form value if valid, otherwise use calculated default
    order_value = get_field_value('order', '')
    if order_value and str(order_value).strip():
        with suppress(ValueError, TypeError):
            order = float(order_value)

    # Create FormItem
    form_item = FormItem(
        item_type='document_field',
        section_id=target_section_id,
        template_id=template.id,  # Add template_id
        version_id=target_section.version_id if target_section else section.version_id,
        label=get_field_value('label', '') or 'Document Field',  # Provide default label
        order=order,
        description=get_field_value('description', '') or ''
    )

    # Get max_documents value
    max_docs_value = None
    max_docs_raw = get_field_value('max_documents', '')
    if max_docs_raw and str(max_docs_raw).strip():
        try:
            max_docs_value = int(max_docs_raw)
        except (ValueError, TypeError):
            max_docs_value = None

    # Optional document type
    document_type = get_field_value('document_type', '')
    if document_type is not None:
        document_type = str(document_type).strip() or None

    show_year_flag = get_field_value('show_year', '') in ['true', 'on', '1', True]
    # Prefer hidden-input mirror (always submitted) over radio (may be absent if radio was disabled)
    preset_mode = str(
        get_field_value('preset_period_mode_value', '')
        or get_field_value('preset_period_mode', '')
        or 'custom'
    ).strip().lower()
    use_assignment_period = (not show_year_flag) and preset_mode == 'assignment'
    preset_period_val = None
    if not show_year_flag and not use_assignment_period:
        preset_period_raw = get_field_value('preset_period', '') or ''
        preset_period_val = str(preset_period_raw).strip()[:500] or None

    # Initialize config with default values
    config = build_create_config_base(form_data)
    config.update({
        'max_documents': max_docs_value,
        'document_type': document_type,
        'show_language': get_field_value('show_language', '') in ['true', 'on', '1', True],
        'show_document_type': get_field_value('show_document_type', '') in ['true', 'on', '1', True],
        'show_year': show_year_flag,
        'preset_period': preset_period_val,
        'preset_period_use_assignment': bool(use_assignment_period),
        'show_public_checkbox': get_field_value('show_public_checkbox', '') in ['true', 'on', '1', True],
        'allow_single_year': get_field_value('allow_single_year', '') in ['true', 'on', '1', True],
        'allow_year_range': get_field_value('allow_year_range', '') in ['true', 'on', '1', True],
        'allow_month_range': get_field_value('allow_month_range', '') in ['true', 'on', '1', True],
        'cross_assignment_period_reuse': get_field_value('cross_assignment_period_reuse', '')
        in ['true', 'on', '1', True],
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
    })

    # Set the consolidated config
    form_item.config = config

    # Handle conditions (save only if meaningful)
    _rel = get_field_value('relevance_condition', '') or ''
    form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None

    db.session.add(form_item)
    db.session.flush()

    return form_item


def _create_matrix_form_item(template, section, form_data, default_order):
    """Create a new matrix form item"""
    # Use the provided default order
    order = default_order

    get_field_value = make_field_reader(form_data)

    # Use section_id from form if provided, otherwise use the section parameter
    form_section_id = get_field_value('section_id')
    target_section_id = int(form_section_id) if form_section_id else section.id
    target_section = FormSection.query.get(target_section_id)

    # Handle order field - use form value if valid, otherwise use calculated default
    order_value = get_field_value('order')
    if order_value and str(order_value).strip():
        with suppress(ValueError, TypeError):
            order = float(order_value)

    # Create FormItem
    form_item = FormItem(
        item_type='matrix',
        section_id=target_section_id,
        template_id=template.id,
        version_id=target_section.version_id if target_section else section.version_id,
        label=get_field_value('label') or 'Matrix Table',
        order=order,
        description=get_field_value('description') or ''
    )

    # Initialize config with default values including matrix configuration
    matrix_config_raw = get_field_value('matrix_config') or get_field_value('config')
    matrix_config = {}

    # Parse matrix configuration if provided
    if matrix_config_raw:
        try:
            import json
            matrix_config = json.loads(matrix_config_raw)
        except (json.JSONDecodeError, TypeError):
            # If parsing fails, use default empty config
            matrix_config = {
                'type': 'matrix',
                'rows': [],
                'columns': []
            }
    else:
        matrix_config = {
            'type': 'matrix',
            'rows': [],
            'columns': []
        }

    if isinstance(matrix_config, dict):
        matrix_config.pop('include_calculated_totals_in_api', None)

    config = build_create_config_base(form_data)
    config.update({
        'matrix_config': matrix_config,
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
    })

    # Set the consolidated config
    form_item.config = config

    # Handle list library configuration for advanced matrix mode (list_library + hybrid)
    if matrix_config.get('row_mode') in ('list_library', 'hybrid'):
        if 'lookup_list_id' in matrix_config:
            form_item.lookup_list_id = matrix_config['lookup_list_id']
        if 'list_display_column' in matrix_config:
            form_item.list_display_column = matrix_config['list_display_column']
        if 'list_filters' in matrix_config:
            form_item.list_filters_json = json.dumps(matrix_config['list_filters'])

    # Handle conditions (save only if meaningful)
    _rel = get_field_value('relevance_condition') or ''
    form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None

    db.session.add(form_item)
    db.session.flush()

    return form_item


def _create_image_form_item(template, section, form_data, default_order):
    """Create a new image display form item."""
    order = default_order

    get_field_value = make_field_reader(form_data)

    form_section_id = get_field_value('section_id')
    target_section_id = int(form_section_id) if form_section_id else section.id
    target_section = FormSection.query.get(target_section_id)

    order_value = get_field_value('order')
    if order_value and str(order_value).strip():
        with suppress(ValueError, TypeError):
            order = float(order_value)

    form_item = FormItem(
        item_type='image',
        section_id=target_section_id,
        template_id=template.id,
        version_id=target_section.version_id if target_section else section.version_id,
        label=get_field_value('label') or '',
        order=order,
        description=get_field_value('description') or '',
    )

    config_raw = get_field_value('image_config') or get_field_value('config')
    image_config = {}
    if config_raw:
        try:
            parsed = json.loads(config_raw) if isinstance(config_raw, str) else config_raw
            from app.utils.templates.template_image_assets import normalize_image_config
            image_config = normalize_image_config(parsed)
        except (json.JSONDecodeError, TypeError):
            image_config = {'image': {'alignment': 'center', 'max_width': '100%', 'sources': {}}}

    config = build_create_config_base(form_data)
    config['is_required'] = False
    config.update(image_config)
    config.update({
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
    })
    form_item.config = config

    _rel = get_field_value('relevance_condition') or ''
    form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None

    supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))

    label_translations_raw = get_field_value('label_translations', '')
    if label_translations_raw:
        try:
            lt = json.loads(label_translations_raw)
            if isinstance(lt, dict):
                filtered = {}
                for k, v in lt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        filtered[code] = v.strip()
                form_item.label_translations = filtered or None
        except (json.JSONDecodeError, TypeError):
            pass

    description_translations_raw = get_field_value('description_translations', '')
    if description_translations_raw:
        try:
            dt = json.loads(description_translations_raw)
            if isinstance(dt, dict):
                filtered = {}
                for k, v in dt.items():
                    if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                        continue
                    code = k.strip().lower().split('_', 1)[0]
                    if code in supported_codes:
                        filtered[code] = v.strip()
                form_item.description_translations = filtered or None
        except (json.JSONDecodeError, TypeError):
            pass

    db.session.add(form_item)
    db.session.flush()
    return form_item


def _create_plugin_form_item(template, section, form_data, item_type, default_order):
    """Create a new plugin form item"""
    try:
        # Extract the plugin type from the item_type (e.g., 'plugin_interactive_map' -> 'interactive_map')
        plugin_type = item_type.replace('plugin_', '')

        # Use the provided default order
        order = default_order

        # Handle order field - use form value if valid, otherwise use calculated default
        order_value = form_data.get('order', '')
        if order_value and str(order_value).strip():
            with suppress(ValueError, TypeError):
                order = float(order_value)

        # Get plugin configuration from form data
        plugin_config = {}
        plugin_config_raw = form_data.get('plugin_config')
        if plugin_config_raw:
            try:
                plugin_config = json.loads(plugin_config_raw) if isinstance(plugin_config_raw, str) else plugin_config_raw
            except (json.JSONDecodeError, TypeError):
                current_app.logger.warning(f"Invalid plugin config JSON for {item_type}: {plugin_config_raw}")
                plugin_config = {}

        form_integration = getattr(current_app, 'form_integration', None)
        if form_integration is not None and plugin_config:
            form_integration.log_invalid_field_config(plugin_type, plugin_config)

        # Get label - check if it's meaningful (not empty/whitespace)
        label_value = form_data.get('label', '').strip() if form_data.get('label') else ''
        if not label_value:
            label_value = f'{plugin_type.title()} Field'

        # Get description
        description_value = form_data.get('description', '').strip() if form_data.get('description') else ''

        config = build_create_config_base(form_data)
        config.update({
            'plugin_type': plugin_type,
            'plugin_config': plugin_config,
        })

        # Create a new FormItem with the plugin type
        form_item = FormItem(
            template_id=template.id,
            section_id=section.id,
            version_id=section.version_id,
            item_type=item_type,
            label=label_value,
            description=description_value,
            order=order,
            config=config,
        )

        # Handle conditions (save only if meaningful)
        with suppress(Exception):
            _rel = form_data.get('relevance_condition') or ''
            _val = form_data.get('validation_condition') or ''
            form_item.relevance_condition = _rel if is_conditions_meaningful(_rel) else None
            form_item.validation_condition = _val if is_conditions_meaningful(_val) else None
            _apply_validation_message(form_item, form_data.get('validation_message'))
            _apply_validation_message_translations(form_item, form_data.get('validation_message_translations'))

        # Add to database
        db.session.add(form_item)
        db.session.flush()

        current_app.logger.info(f"Created plugin form item: {item_type} with ID {form_item.id}")
        return form_item

    except Exception as e:
        current_app.logger.error(f"Error creating plugin form item {item_type}: {e}", exc_info=True)
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        return None
