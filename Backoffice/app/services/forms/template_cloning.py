"""Template structure cloning helpers shared by the form-builder routes and services (moved from the route helpers; BE-7)."""

import copy
from contextlib import suppress
from typing import Any, Dict, Optional
from flask import current_app
from app import db
from app.models import FormPage, FormSection, FormItem
from app.utils.common.json_helpers import deep_copy_json as _deep_copy_json_value
from app.utils.templates.stable_key import defer_stable_key_autogen
import json
import re


def _parse_rule_payload(rule_payload):
    """Parse a stored rule payload; supports double-encoded JSON strings."""
    if rule_payload is None:
        return None
    if isinstance(rule_payload, (dict, list)):
        return _deep_copy_json_value(rule_payload)
    if not isinstance(rule_payload, str):
        return None
    s = rule_payload.strip()
    if not s or s in ("{}", "null"):
        return None
    try:
        parsed = json.loads(s)
    except Exception as e:
        current_app.logger.debug("_parse_rule_payload json.loads failed: %s", e)
        return None
    if isinstance(parsed, str):
        # Some historical rows were double-encoded: "\"{...}\""
        try:
            parsed2 = json.loads(parsed)
            return parsed2
        except Exception as e:
            current_app.logger.debug("_parse_rule_payload double-encoded parse failed: %s", e)
            return None
    return parsed


def _remap_item_ref(raw_ref, id_map):
    """Remap a rule/reference item id using an old->new FormItem.id map.

    Stored rule builder formats seen in production:
    - Standard items: "66" (numeric string)
    - Plugin items/measures: "plugin_123" or "plugin_123_measure_name"
    - Legacy prefixed forms: "question_66", "indicator_66", "document_field_66"
    """
    if raw_ref is None:
        return None
    # Keep rule engine happy: item_id is expected to behave like a string in JS.
    if isinstance(raw_ref, int):
        old = raw_ref
        return str(id_map.get(old, old))
    if not isinstance(raw_ref, str):
        return raw_ref

    ref = raw_ref.strip()
    if not ref:
        return raw_ref

    # Numeric-only id
    if ref.isdigit():
        old = int(ref)
        return str(id_map.get(old, old))

    # Plugin field / plugin measure reference
    m = re.match(r'^(plugin_)(\d+)(_.*)?$', ref)
    if m:
        old = int(m.group(2))
        suffix = m.group(3) or ''
        if old in id_map:
            return f"plugin_{id_map[old]}{suffix}"
        return ref

    # Legacy prefixed ids that should resolve to numeric ids at runtime
    m = re.match(r'^(question_|indicator_|document_field_|matrix_|image_|form_item_)(\d+)$', ref)
    if m:
        old = int(m.group(2))
        return str(id_map.get(old, old))

    return raw_ref


def _remap_ids_in_obj(obj, id_map):
    """Recursively remap known id fields inside a condition/list-filter structure."""
    if isinstance(obj, list):
        for i in range(len(obj)):
            obj[i] = _remap_ids_in_obj(obj[i], id_map)
        return obj
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k in {"item_id", "field_id", "field", "value_field_id"}:
                obj[k] = _remap_item_ref(v, id_map)
            else:
                obj[k] = _remap_ids_in_obj(v, id_map)
        return obj
    return obj


def _remap_rule_payload_to_string(rule_payload, id_map):
    """Return a JSON string with remapped ids, or the original value if unparsable."""
    parsed = _parse_rule_payload(rule_payload)
    if parsed is None:
        return rule_payload
    try:
        remapped = _remap_ids_in_obj(parsed, id_map)
        return json.dumps(remapped)
    except Exception as e:
        current_app.logger.debug("_remap_rule_payload_to_string failed: %s", e)
        return rule_payload


def _clone_template_structure(template_id: int, source_version_id: int, target_version_id: int) -> Dict[int, int]:
    """Clone pages, sections, and items from source_version_id to target_version_id preserving order.

    Rows are inserted with new IDs and mapped FKs; stable_key values are carried over so
    the clone keeps cross-version identity with its source.
    """
    return _clone_template_structure_between_templates(
        source_template_id=template_id,
        source_version_id=source_version_id,
        target_template_id=template_id,
        target_version_id=target_version_id,
    )


def _remap_variable_item_refs(variables, item_id_map) -> Optional[Dict[str, Any]]:
    """Return a copy of template variables whose ``source_form_item_id`` points at cloned items.

    Used when the clone lands in another template: an id that is not part of the clone would
    otherwise keep reading a field of the source template.
    """
    if not isinstance(variables, dict):
        return variables
    remapped = copy.deepcopy(variables)
    for config in remapped.values():
        if not isinstance(config, dict):
            continue
        raw = config.get('source_form_item_id')
        if raw in (None, ''):
            continue
        try:
            old_id = int(raw)
        except (TypeError, ValueError):
            continue
        new_id = item_id_map.get(old_id)
        if new_id is None:
            config.pop('source_form_item_id', None)
        else:
            config['source_form_item_id'] = new_id
    return remapped


def _remap_variable_template_ids(variables, source_template_id, target_template_id):
    """Point same-template lookups at the clone when the template itself was copied."""
    if not isinstance(variables, dict):
        return variables
    try:
        source_id = int(source_template_id)
        target_id = int(target_template_id)
    except (TypeError, ValueError):
        return variables
    if source_id == target_id:
        return variables
    remapped = copy.deepcopy(variables)
    for config in remapped.values():
        if not isinstance(config, dict):
            continue
        try:
            current = int(config.get('source_template_id'))
        except (TypeError, ValueError):
            continue
        if current == source_id:
            config['source_template_id'] = target_id
    return remapped


def _remap_cloned_version_variables(target_version_id, item_id_map, source_template_id, target_template_id) -> None:
    """Keep variable lookups pointing at the cloned items (and template, when copied)."""
    from app.models import FormTemplateVersion

    version = FormTemplateVersion.query.get(target_version_id)
    if version is None or not isinstance(version.variables, dict) or not version.variables:
        return
    remapped = _remap_variable_item_refs(version.variables, item_id_map)
    remapped = _remap_variable_template_ids(remapped, source_template_id, target_template_id)
    version.variables = remapped


def _remap_item_config_refs(item_pairs, item_id_map) -> int:
    """Point sum-rule config ids at the cloned items."""
    from app.utils.forms.sum_rules import remap_sum_rule_config

    remapped = 0
    for _src_item, new_item in item_pairs:
        config = new_item.config
        if not isinstance(config, dict):
            continue
        updated = remap_sum_rule_config(config, item_id_map)
        if updated != config:
            new_item.config = updated
            remapped += 1
    return remapped


def _remap_section_config_item_refs(section_pairs, item_id_map) -> int:
    """Point section config references (repeat entry label item) at the cloned items."""
    remapped = 0
    for _src_section, new_section in section_pairs:
        config = new_section.config
        if not isinstance(config, dict):
            continue
        old_ref = config.get('entry_label_item_id')
        if old_ref in (None, ''):
            continue
        try:
            old_id = int(old_ref)
        except (TypeError, ValueError):
            continue
        new_id = item_id_map.get(old_id)
        if new_id is None:
            # Referenced item is not part of the cloned structure; a dangling id
            # would silently point at another version's row.
            new_config = dict(config)
            new_config.pop('entry_label_item_id', None)
            new_section.config = new_config
            continue
        if new_id != old_id:
            new_config = dict(config)
            new_config['entry_label_item_id'] = new_id
            new_section.config = new_config
            remapped += 1
    return remapped


def _clone_template_structure_between_templates(*, source_template_id: int, source_version_id: int, target_template_id: int, target_version_id: int) -> Dict[int, int]:
    """Clone pages, sections, and items from one template/version to another template/version.

    This mirrors _clone_template_structure but allows source and target template IDs to differ.
    """
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates called for source_template_id={source_template_id}, source_version_id={source_version_id}, target_template_id={target_template_id}, target_version_id={target_version_id}")
    page_id_map = {}
    section_id_map = {}

    # Clone pages from source -> target
    src_pages = (
        FormPage.query
        .filter_by(template_id=source_template_id, version_id=source_version_id)
        .order_by(FormPage.order)
        .all()
    )
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - cloning {len(src_pages)} pages")
    for p in src_pages:
        new_p = FormPage(
            template_id=target_template_id,
            version_id=target_version_id,
            name=p.name,
            order=p.order,
            name_translations=p.name_translations
        )
        db.session.add(new_p)
        db.session.flush()
        page_id_map[p.id] = new_p.id
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - cloned {len(page_id_map)} pages")

    # Clone sections (two-pass to preserve parents)
    src_sections = (
        FormSection.query
        .filter_by(template_id=source_template_id, version_id=source_version_id)
        .order_by(FormSection.order)
        .all()
    )
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - cloning {len(src_sections)} sections")
    section_pairs = []  # (src_section, new_section) for later rule-id remap
    for s in src_sections:
        # Deep copy config to avoid cross-template mutations
        _new_config = _deep_copy_json_value(s.config) if s.config is not None else None

        new_s = FormSection(
            template_id=target_template_id,
            version_id=target_version_id,
            name=s.name,
            order=s.order,
            parent_section_id=None,
            page_id=page_id_map.get(s.page_id) if s.page_id else None,
            section_type=s.section_type,
            stable_key=s.stable_key,
            max_dynamic_indicators=s.max_dynamic_indicators,
            allowed_sectors=s.allowed_sectors,
            indicator_filters=s.indicator_filters,
            allow_data_not_available=s.allow_data_not_available,
            allow_not_applicable=s.allow_not_applicable,
            allowed_disaggregation_options=s.allowed_disaggregation_options,
            data_entry_display_filters=s.data_entry_display_filters,
            add_indicator_note=s.add_indicator_note,
            name_translations=s.name_translations,
            relevance_condition=None,  # Will be set after remapping
            config=_new_config,
            archived=getattr(s, 'archived', False)
        )
        if not s.stable_key:
            defer_stable_key_autogen(new_s)
        db.session.add(new_s)
        db.session.flush()
        section_id_map[s.id] = new_s.id
        section_pairs.append((s, new_s))

    # Second pass: wire parent relations
    parent_updates = 0
    for s in src_sections:
        if s.parent_section_id:
            new_id = section_id_map[s.id]
            new_parent_id = section_id_map.get(s.parent_section_id)
            if new_parent_id:
                FormSection.query.filter_by(id=new_id).update({'parent_section_id': new_parent_id})
                parent_updates += 1
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - cloned {len(section_id_map)} sections, updated {parent_updates} parent relationships")

    # Clone items
    src_items = (
        FormItem.query
        .join(FormSection, FormItem.section_id == FormSection.id)
        .filter(
            FormItem.template_id == source_template_id,
            FormItem.version_id == source_version_id
        )
        .order_by(FormItem.order)
        .all()
    )
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - cloning {len(src_items)} items")
    items_cloned = 0
    item_pairs = []  # (src_item, new_item) for later rule-id remap
    for it in src_items:
        # Deep copy config to avoid cross-template mutations
        _new_config2 = _deep_copy_json_value(it.config) if it.config is not None else None

        new_it = FormItem(
            template_id=target_template_id,
            version_id=target_version_id,
            section_id=section_id_map.get(it.section_id),
            item_type=it.item_type,
            stable_key=it.stable_key,
            label=it.label,
            order=it.order,
            relevance_condition=None,  # Will be set after remapping
            config=_new_config2,
            indicator_bank_id=it.indicator_bank_id,
            type=it.type,
            unit=it.unit,
            indicator_type_id=it.indicator_type_id,
            indicator_unit_id=it.indicator_unit_id,
            validation_condition=None,  # Will be set after remapping
            validation_message=it.validation_message,
            definition=it.definition,
            options_json=_deep_copy_json_value(it.options_json),
        )
        new_it.lookup_list_id = it.lookup_list_id
        new_it.list_display_column = it.list_display_column
        new_it.list_filters_json = _deep_copy_json_value(it.list_filters_json)
        new_it.label_translations = _deep_copy_json_value(it.label_translations)
        new_it.definition_translations = _deep_copy_json_value(it.definition_translations)
        new_it.options_translations = _deep_copy_json_value(it.options_translations)
        new_it.description_translations = _deep_copy_json_value(it.description_translations)
        new_it.validation_message_translations = _deep_copy_json_value(it.validation_message_translations)
        new_it.description = it.description
        new_it.archived = bool(it.archived)
        if not it.stable_key:
            defer_stable_key_autogen(new_it)
        db.session.add(new_it)
        item_pairs.append((it, new_it))
        items_cloned += 1

    # Flush once to obtain new IDs, then remap rule references to the new IDs.
    db.session.flush()
    item_id_map = {
        src_it.id: new_it.id
        for (src_it, new_it) in item_pairs
        if getattr(src_it, 'id', None) is not None and getattr(new_it, 'id', None) is not None
    }

    # Remap relevance/validation conditions and calculated list filter references
    current_app.logger.debug(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - Remapping conditions using item_id_map with {len(item_id_map)} entries: {item_id_map}")
    remapped_count = 0
    for src_it, new_it in item_pairs:
        try:
            old_rel = getattr(src_it, 'relevance_condition', None)
            if old_rel:
                new_rel = _remap_rule_payload_to_string(old_rel, item_id_map)
                new_it.relevance_condition = new_rel
                if new_rel != old_rel:
                    remapped_count += 1
                    current_app.logger.debug(f"VERSIONING_DEBUG: Remapped relevance_condition for item {src_it.id} -> {new_it.id}: '{old_rel[:100]}...' -> '{new_rel[:100]}...'")

            old_val = getattr(src_it, 'validation_condition', None)
            if old_val:
                new_val = _remap_rule_payload_to_string(old_val, item_id_map)
                new_it.validation_condition = new_val
                if new_val != old_val:
                    remapped_count += 1

            with suppress(Exception):
                lf = _deep_copy_json_value(getattr(src_it, 'list_filters_json', None))
                if lf is not None:
                    remapped_lf = _remap_ids_in_obj(lf, item_id_map)
                    new_it.list_filters_json = remapped_lf
        except Exception as e:
            current_app.logger.warning(f"VERSIONING_DEBUG: Error remapping conditions for item {src_it.id} -> {new_it.id}: {e}", exc_info=True)

    for src_s, new_s in section_pairs:
        try:
            old_rel = getattr(src_s, 'relevance_condition', None)
            if old_rel:
                new_rel = _remap_rule_payload_to_string(old_rel, item_id_map)
                new_s.relevance_condition = new_rel
                if new_rel != old_rel:
                    remapped_count += 1
                    current_app.logger.debug(f"VERSIONING_DEBUG: Remapped relevance_condition for section {src_s.id} -> {new_s.id}: '{old_rel[:100]}...' -> '{new_rel[:100]}...'")
        except Exception as e:
            current_app.logger.warning(f"VERSIONING_DEBUG: Error remapping section condition {src_s.id} -> {new_s.id}: {e}", exc_info=True)

    remapped_count += _remap_section_config_item_refs(section_pairs, item_id_map)
    remapped_count += _remap_item_config_refs(item_pairs, item_id_map)
    _remap_cloned_version_variables(
        target_version_id, item_id_map, source_template_id, target_template_id
    )

    # Flush again to persist the remapped conditions
    db.session.flush()
    current_app.logger.info(f"VERSIONING_DEBUG: _clone_template_structure_between_templates - successfully cloned structure: {len(page_id_map)} pages, {len(section_id_map)} sections, {items_cloned} items from template {source_template_id}/version {source_version_id} to template {target_template_id}/version {target_version_id}, remapped {remapped_count} conditions")
    return item_id_map
