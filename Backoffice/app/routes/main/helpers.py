from flask import session, current_app, g
from flask_login import current_user
from app.models import Country, FormItem
from app.models.core import UserEntityPermission
from app.models.enums import AssignmentEntityStatusValue, EntityType
from app.services.organization.entity_service import EntityService
from app.utils.common.constants import SELECTED_COUNTRY_ID_SESSION_KEY
from app.utils.forms.form_localization import (
    get_localized_national_society_name as _get_localized_national_society_name,
    get_localized_template_name as _get_localized_template_name,
    get_localized_indicator_name,
    get_translation_key,
)
from app.models.assignments import AssignmentEntityStatus
from app.utils.organization.entity_groups import get_allowed_entity_type_codes, get_enabled_entity_groups
from flask_babel import _
from contextlib import suppress
from sqlalchemy.orm import joinedload
import json
import re

from app.routes.main import bp

SELECTED_ENTITY_TYPE_SESSION_KEY = 'selected_entity_type'
SELECTED_ENTITY_ID_SESSION_KEY = 'selected_entity_id'

# Admin assignment lifecycle events excluded from dashboard assignment-card
# contributor avatars and the recent-activity feed (not data-entry contributors).
DASHBOARD_EXCLUDED_ASSIGNMENT_ACTIVITY_TYPES = frozenset({'assignment_created'})

# Field-level saves written by the entry form (and the older notifier name).
ASSIGNMENT_DATA_CHANGE_ACTIVITY_TYPES = ('data_update', 'form_data_updated')
# Assignment workflow / status transitions (header status tooltip history).
ASSIGNMENT_STATUS_HISTORY_ACTIVITY_TYPES = (
    'assignment_created',
    'assignment_submitted',
    'assignment_sent_for_review',
    'assignment_returned_for_revision',
    'assignment_approved',
    'assignment_reopened',
)
# Enough recent saves to rebuild per-field history, not only the latest page of the feed.
ASSIGNMENT_DATA_HISTORY_LIMIT = 200
ASSIGNMENT_FIELD_HISTORY_LIMIT = 8
ASSIGNMENT_STATUS_HISTORY_LIMIT = 8


def filter_dashboard_assignment_activities(activities):
    """Drop admin-only assignment lifecycle events from dashboard activity lists."""
    filtered = []
    for activity in activities or []:
        activity_type = getattr(activity, 'activity_type', None)
        if activity_type in DASHBOARD_EXCLUDED_ASSIGNMENT_ACTIVITY_TYPES:
            continue
        summary_key = getattr(activity, 'summary_key', None)
        if summary_key == 'activity.assignment_created':
            continue
        filtered.append(activity)
    return _drop_inaccessible_assignment_activities(filtered)


def _drop_inaccessible_assignment_activities(activities):
    """Hide activity rows about assignments the current user may not access."""
    from app.services.assignments.access_service import (
        filter_accessible_assigned_form_ids,
        get_access_scope,
    )

    if not activities or get_access_scope(current_user).unrestricted:
        return activities
    aes_ids = {
        int(a.assignment_id) for a in activities
        if getattr(a, 'assignment_id', None)
    }
    if not aes_ids:
        return activities
    rows = (
        AssignmentEntityStatus.query
        .filter(AssignmentEntityStatus.id.in_(aes_ids))
        .with_entities(AssignmentEntityStatus.id, AssignmentEntityStatus.assigned_form_id)
        .all()
    )
    form_id_by_aes = {int(aes_id): int(form_id) for aes_id, form_id in rows}
    visible_forms = filter_accessible_assigned_form_ids(current_user, form_id_by_aes.values())
    return [
        a for a in activities
        if not getattr(a, 'assignment_id', None)
        or int(a.assignment_id) not in form_id_by_aes
        or form_id_by_aes[int(a.assignment_id)] in visible_forms
    ]


def activity_assignment_display_title(assigned_form, fallback_template=None):
    """Assignment label for activity UI: custom title when set, else template – period."""
    if assigned_form is not None:
        with suppress(Exception):
            title = getattr(assigned_form, 'display_name', None)
            if title and str(title).strip():
                return str(title).strip()
    fallback = str(fallback_template).strip() if fallback_template else ''
    if not fallback:
        return None
    period_name = getattr(assigned_form, 'period_name', None) if assigned_form else None
    if period_name:
        return f"{fallback} \u2013 {period_name}"
    return fallback


def enrich_activity_assignment_display(params, assigned_form):
    """Attach assignment title/period to activity summary params for dashboard display."""
    if not isinstance(params, dict):
        return

    period_name = getattr(assigned_form, 'period_name', None) if assigned_form else None
    if period_name and 'period' not in params:
        params['period'] = period_name

    title = activity_assignment_display_title(assigned_form, params.get('template'))
    if title:
        params['assignment_title'] = title
        params['template_period'] = title


def enrich_dashboard_recent_activities(activities):
    """Batch-load assignment titles and trim matrix diffs on recent-activity params."""
    if not activities:
        return activities

    assignment_ids = [
        getattr(activity, 'assignment_id', None)
        for activity in activities
        if getattr(activity, 'assignment_id', None)
    ]
    aes_by_id = {}
    if assignment_ids:
        rows = (
            AssignmentEntityStatus.query
            .filter(AssignmentEntityStatus.id.in_(assignment_ids))
            .options(joinedload(AssignmentEntityStatus.assigned_form))
            .all()
        )
        aes_by_id = {aes.id: aes for aes in rows}

    for activity in activities:
        try:
            params = getattr(activity, 'summary_params', None)
            if not isinstance(params, dict):
                params = {}
                activity.summary_params = params

            assignment_id = getattr(activity, 'assignment_id', None)
            aes = aes_by_id.get(assignment_id) if assignment_id else None
            assigned_form = getattr(aes, 'assigned_form', None) if aes else None
            enrich_activity_assignment_display(params, assigned_form)
            postprocess_activity_summary_params(params, getattr(activity, 'summary_key', None))
        except Exception as e:
            current_app.logger.debug(
                "Could not enrich dashboard activity %s: %s",
                getattr(activity, 'id', None),
                e,
            )
    return activities


def get_assignment_data_change_history(assignment_id, limit=ASSIGNMENT_DATA_HISTORY_LIMIT):
    """Field-level save history for one assignment.

    Returns who recorded the first save, who made the latest save, and the
    most recent save events (newest first) with summary params safe to render.
    Activity rows on the session are not mutated.
    """
    empty = {
        'activities': [],
        'entered_by': None,
        'entered_at': None,
        'last_changed_by': None,
        'last_changed_at': None,
        'total_count': 0,
        'truncated': False,
        'by_field': {},
    }
    if not assignment_id:
        return empty

    import copy
    from types import SimpleNamespace

    from sqlalchemy import asc, desc

    from app.models import EntityActivityLog

    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = ASSIGNMENT_DATA_HISTORY_LIMIT
    if limit < 1:
        limit = ASSIGNMENT_DATA_HISTORY_LIMIT

    def _scoped():
        # Fresh query each time so order_by on one statement cannot leak into another.
        return (
            EntityActivityLog.query.options(joinedload(EntityActivityLog.user))
            .filter(
                EntityActivityLog.assignment_id == assignment_id,
                EntityActivityLog.activity_type.in_(ASSIGNMENT_DATA_CHANGE_ACTIVITY_TYPES),
            )
        )

    total = _scoped().count()
    if not total:
        return empty

    recent = (
        _scoped()
        .order_by(desc(EntityActivityLog.timestamp), desc(EntityActivityLog.id))
        .limit(limit)
        .all()
    )
    earliest = (
        _scoped()
        .order_by(asc(EntityActivityLog.timestamp), asc(EntityActivityLog.id))
        .first()
    )

    display_rows = []
    for activity in recent:
        params = activity.summary_params if isinstance(activity.summary_params, dict) else {}
        display_rows.append(SimpleNamespace(
            id=activity.id,
            user=activity.user,
            timestamp=activity.timestamp,
            summary_key=activity.summary_key,
            summary_params=copy.deepcopy(params),
            assignment_id=activity.assignment_id,
            activity_type=activity.activity_type,
            activity_description=activity.activity_description,
        ))

    try:
        enrich_dashboard_recent_activities(display_rows)
    except Exception as exc:
        current_app.logger.debug(
            "Could not enrich assignment %s change history: %s",
            assignment_id,
            exc,
        )

    latest = recent[0] if recent else earliest
    show_last_changed = bool(
        latest and earliest and getattr(latest, 'id', None) != getattr(earliest, 'id', None)
    )
    return {
        'activities': display_rows,
        'entered_by': getattr(earliest, 'user', None) if earliest else None,
        'entered_at': getattr(earliest, 'timestamp', None) if earliest else None,
        'last_changed_by': getattr(latest, 'user', None) if show_last_changed else None,
        'last_changed_at': getattr(latest, 'timestamp', None) if show_last_changed else None,
        'total_count': total,
        'truncated': total > len(display_rows),
        'by_field': _index_field_change_history(display_rows),
    }


def _field_history_key(field_id, field_id_kind):
    """Stable lookup key for one form item or dynamic indicator."""
    if field_id is None or field_id == '':
        return None
    try:
        numeric_id = int(field_id)
    except (TypeError, ValueError):
        return None
    kind = str(field_id_kind or 'form_item').lower().strip()
    if kind in ('indicator_bank', 'indicatorbank', 'indicator'):
        kind = 'indicator_bank'
    else:
        kind = 'form_item'
    return f'{kind}:{numeric_id}'


def _field_change_events(activity):
    """One activity row may record a single field or many fields."""
    params = activity.summary_params if isinstance(activity.summary_params, dict) else {}
    if params.get('_suppress_matrix_display'):
        return []
    summary_key = getattr(activity, 'summary_key', None)
    user = getattr(activity, 'user', None)
    timestamp = getattr(activity, 'timestamp', None)
    if summary_key == 'activity.form_data_updated.single':
        sources = [params]
    elif summary_key == 'activity.form_data_updated.multiple':
        changes = params.get('changes')
        sources = changes if isinstance(changes, list) else []
    else:
        return []

    events = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        key = _field_history_key(source.get('field_id'), source.get('field_id_kind'))
        if not key:
            continue
        events.append({
            'key': key,
            'user': user,
            'timestamp': timestamp,
            'change_type': source.get('change_type') or source.get('type') or 'updated',
            'old': source.get('old'),
            'new': source.get('new'),
            'field_id': source.get('field_id'),
        })
    return events


def _index_field_change_history(activities):
    """Group save events by field. Activities must be newest first."""
    buckets = {}
    for activity in activities or []:
        for event in _field_change_events(activity):
            bucket = buckets.get(event['key'])
            if bucket is None:
                bucket = {
                    'events': [],
                    'more': 0,
                    'has_more': False,
                    'entered_by': None,
                    'entered_at': None,
                    'last_changed_by': event['user'],
                    'last_changed_at': event['timestamp'],
                }
                buckets[event['key']] = bucket
            if len(bucket['events']) < ASSIGNMENT_FIELD_HISTORY_LIMIT:
                bucket['events'].append(event)
            else:
                bucket['more'] += 1
                bucket['has_more'] = True
            # Newest-first scan: the last event seen is the oldest in this window.
            bucket['entered_by'] = event['user']
            bucket['entered_at'] = event['timestamp']

    for bucket in buckets.values():
        if bucket['entered_at'] == bucket['last_changed_at']:
            bucket['last_changed_by'] = None
            bucket['last_changed_at'] = None
    return buckets


def _enriched_field_events_for_activity(activity):
    """Copy + matrix-trim summary params, then expand into per-field events."""
    import copy
    from types import SimpleNamespace

    raw = getattr(activity, 'summary_params', None)
    params = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    try:
        postprocess_activity_summary_params(params, getattr(activity, 'summary_key', None))
    except Exception as exc:
        current_app.logger.debug(
            "Could not postprocess activity %s for field history: %s",
            getattr(activity, 'id', None),
            exc,
        )
    return _field_change_events(SimpleNamespace(
        summary_key=getattr(activity, 'summary_key', None),
        summary_params=params,
        user=getattr(activity, 'user', None),
        timestamp=getattr(activity, 'timestamp', None),
    ))


def get_field_change_history_page(
    assignment_id,
    field_id,
    field_id_kind=None,
    *,
    offset=0,
    limit=ASSIGNMENT_FIELD_HISTORY_LIMIT,
):
    """Paginate change events for one field (newest first).

    Walks assignment activity rows in chunks until enough matching field events
    are collected for ``offset`` + ``limit`` (+1 to detect ``has_more``).
    """
    empty = {'events': [], 'has_more': False, 'next_offset': max(0, int(offset or 0))}
    field_key = _field_history_key(field_id, field_id_kind)
    if not assignment_id or not field_key:
        return empty

    from sqlalchemy import desc

    from app.models import EntityActivityLog

    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = ASSIGNMENT_FIELD_HISTORY_LIMIT
    if limit < 1:
        limit = ASSIGNMENT_FIELD_HISTORY_LIMIT
    limit = min(limit, 50)

    needed = offset + limit + 1
    matched = []
    batch_size = 50
    batch_offset = 0

    while len(matched) < needed:
        batch = (
            EntityActivityLog.query.options(joinedload(EntityActivityLog.user))
            .filter(
                EntityActivityLog.assignment_id == assignment_id,
                EntityActivityLog.activity_type.in_(ASSIGNMENT_DATA_CHANGE_ACTIVITY_TYPES),
            )
            .order_by(desc(EntityActivityLog.timestamp), desc(EntityActivityLog.id))
            .offset(batch_offset)
            .limit(batch_size)
            .all()
        )
        if not batch:
            break
        for activity in batch:
            for event in _enriched_field_events_for_activity(activity):
                if event.get('key') == field_key:
                    matched.append(event)
                    if len(matched) >= needed:
                        break
            if len(matched) >= needed:
                break
        batch_offset += batch_size
        if len(batch) < batch_size:
            break

    page = matched[offset:offset + limit]
    return {
        'events': page,
        'has_more': len(matched) > offset + limit,
        'next_offset': offset + len(page),
    }


def get_assignment_status_change_history(
    assignment_id,
    *,
    offset=0,
    limit=ASSIGNMENT_STATUS_HISTORY_LIMIT,
):
    """Paginate workflow/status transition events for one assignment (newest first)."""
    empty = {'events': [], 'has_more': False, 'next_offset': max(0, int(offset or 0))}
    if not assignment_id:
        return empty

    from sqlalchemy import desc

    from app.models import EntityActivityLog

    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = ASSIGNMENT_STATUS_HISTORY_LIMIT
    if limit < 1:
        limit = ASSIGNMENT_STATUS_HISTORY_LIMIT
    limit = min(limit, 50)

    needed = offset + limit + 1
    rows = (
        EntityActivityLog.query.options(joinedload(EntityActivityLog.user))
        .filter(
            EntityActivityLog.assignment_id == assignment_id,
            EntityActivityLog.activity_type.in_(ASSIGNMENT_STATUS_HISTORY_ACTIVITY_TYPES),
        )
        .order_by(desc(EntityActivityLog.timestamp), desc(EntityActivityLog.id))
        .offset(offset)
        .limit(needed)
        .all()
    )
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    events = [
        {
            'user': getattr(row, 'user', None),
            'timestamp': getattr(row, 'timestamp', None),
            'activity_type': getattr(row, 'activity_type', None),
            'summary_key': getattr(row, 'summary_key', None),
        }
        for row in page_rows
    ]
    return {
        'events': events,
        'has_more': has_more,
        'next_offset': offset + len(events),
    }


def _parse_int(value, field_name, *, minimum=None) -> int:
    """Parse an integer from form inputs with optional minimum enforcement."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {field_name}")

    if minimum is not None and parsed < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return parsed


def _build_user_nav_entities(current_user):
    """Build the same entity list as the dashboard (permissions + enabled entity groups)."""
    user_entities = []
    entity_permissions = UserEntityPermission.query.filter_by(user_id=current_user.id).all()
    if entity_permissions:
        pairs = [(perm.entity_type, perm.entity_id) for perm in entity_permissions]
        prefetched = EntityService.prefetch_entities(pairs, include_hierarchy=False)
        for perm in entity_permissions:
            entity = prefetched.get((perm.entity_type, perm.entity_id))
            if entity:
                user_entities.append(
                    {
                        "entity_type": perm.entity_type,
                        "entity_id": perm.entity_id,
                        "entity": entity,
                    }
                )
    else:
        all_entities = EntityService.get_entities_for_user(current_user)
        for ent in all_entities:
            entity_type = None
            if isinstance(ent, Country):
                entity_type = EntityType.country.value
            else:
                for et, model_class in EntityService.ENTITY_MODEL_MAP.items():
                    if isinstance(ent, model_class):
                        entity_type = et
                        break
            if entity_type:
                eid = getattr(ent, "id", None)
                if eid is not None:
                    user_entities.append(
                        {
                            "entity_type": entity_type,
                            "entity_id": eid,
                            "entity": ent,
                        }
                    )

    enabled_entity_groups = get_enabled_entity_groups()
    allowed_entity_types = get_allowed_entity_type_codes(enabled_entity_groups)
    if allowed_entity_types:
        user_entities = [e for e in user_entities if e["entity_type"] in allowed_entity_types]
    else:
        user_entities = []

    user_countries = [
        e["entity"]
        for e in user_entities
        if e["entity_type"] == EntityType.country.value and isinstance(e["entity"], Country)
    ]
    if user_entities:
        EntityService.attach_display_names(
            user_entities, include_hierarchy=True, localized=True,
        )
    return user_entities, user_countries, allowed_entity_types


def _document_modal_entity_choice_rows(user_entities):
    """Rows for document modal entity <select> (focal users: assigned entities only)."""
    pairs = []
    for e in user_entities or []:
        et = e.get("entity_type")
        eid = e.get("entity_id")
        if et and eid is not None:
            pairs.append((et, eid))

    name_map = EntityService.batch_entity_names(
        pairs, include_hierarchy=True, localized=True,
    )

    rows = []
    for et, eid in pairs:
        try:
            label = name_map.get((et, int(eid))) or f"{et} #{eid}"
        except Exception:
            label = f"{et} #{eid}"
        rows.append({"entity_type": et, "entity_id": int(eid), "label": label})
    EntityService.sort_document_modal_entity_choice_rows(rows)
    return rows


def _resolve_selected_entity_for_focal_nav(
    current_user,
    user_entities,
    user_countries,
    allowed_entity_types,
    *,
    countries_group_enabled: bool,
):
    """Resolve selected entity from session (shared with dashboard) or default alphabetically."""
    selected_entity = None
    selected_entity_type = None
    selected_entity_id = None
    selected_country = None

    if SELECTED_ENTITY_TYPE_SESSION_KEY in session and SELECTED_ENTITY_ID_SESSION_KEY in session:
        retrieved_entity_type = session.get(SELECTED_ENTITY_TYPE_SESSION_KEY)
        retrieved_entity_id = session.get(SELECTED_ENTITY_ID_SESSION_KEY)
        temp_entity = EntityService.get_entity(retrieved_entity_type, retrieved_entity_id)
        if temp_entity and retrieved_entity_type in allowed_entity_types:
            if current_user.has_entity_access(retrieved_entity_type, retrieved_entity_id):
                selected_entity_type = retrieved_entity_type
                selected_entity_id = retrieved_entity_id
                selected_entity = temp_entity
                if retrieved_entity_type == EntityType.country.value:
                    selected_country = temp_entity
                    session[SELECTED_COUNTRY_ID_SESSION_KEY] = retrieved_entity_id
            else:
                session.pop(SELECTED_ENTITY_TYPE_SESSION_KEY, None)
                session.pop(SELECTED_ENTITY_ID_SESSION_KEY, None)
        else:
            session.pop(SELECTED_ENTITY_TYPE_SESSION_KEY, None)
            session.pop(SELECTED_ENTITY_ID_SESSION_KEY, None)

    elif countries_group_enabled and SELECTED_COUNTRY_ID_SESSION_KEY in session:
        retrieved_country_id = session[SELECTED_COUNTRY_ID_SESSION_KEY]
        temp_selected_country = Country.query.get(retrieved_country_id)
        if temp_selected_country:
            user_country_ids = [c.id for c in user_countries] if user_countries else []
            if temp_selected_country.id in user_country_ids or current_user.has_entity_access(
                EntityType.country.value, temp_selected_country.id
            ):
                selected_country = temp_selected_country
                selected_entity_type = EntityType.country.value
                selected_entity_id = temp_selected_country.id
                selected_entity = temp_selected_country
                session[SELECTED_ENTITY_TYPE_SESSION_KEY] = EntityType.country.value
                session[SELECTED_ENTITY_ID_SESSION_KEY] = temp_selected_country.id
            else:
                session.pop(SELECTED_COUNTRY_ID_SESSION_KEY, None)

    if selected_entity is None and user_entities:
        pairs = [(e["entity_type"], e["entity_id"]) for e in user_entities]
        hierarchy_names = EntityService.batch_entity_names(pairs, include_hierarchy=True)

        def get_sort_key(e):
            display_name = hierarchy_names.get((e["entity_type"], e["entity_id"]))
            return (display_name or "").lower()

        sorted_entities = sorted(user_entities, key=get_sort_key)
        first_entity = sorted_entities[0]
        selected_entity_type = first_entity["entity_type"]
        selected_entity_id = first_entity["entity_id"]
        selected_entity = first_entity["entity"]
        if selected_entity_type == EntityType.country.value:
            selected_country = selected_entity
            session[SELECTED_COUNTRY_ID_SESSION_KEY] = selected_entity.id
        session[SELECTED_ENTITY_TYPE_SESSION_KEY] = selected_entity_type
        session[SELECTED_ENTITY_ID_SESSION_KEY] = selected_entity_id

    if selected_entity and selected_entity_type and selected_entity_id:
        entity_country = EntityService.get_country_from_entity(selected_entity_type, selected_entity)
        if entity_country:
            selected_country = entity_country

    return selected_entity, selected_entity_type, selected_entity_id, selected_country


# Logging configuration is now handled centrally in app/__init__.py via debug_utils
# Use debug_utils functions for consistent debugging patterns

def _format_age_group_breakdown(age_groups, fmt_number_func):
    """Format age group breakdown as plain text (detail, then total)."""
    from app.utils.common.formatting import age_group_label, age_group_sort_key

    non_zero_groups = [(age_group, count) for age_group, count in age_groups.items()
                      if count and count != 0]

    if not non_zero_groups:
        return "0"

    non_zero_groups.sort(key=age_group_sort_key)

    parts = []
    total = None
    for age_group, count in non_zero_groups:
        label = age_group_label(age_group)
        formatted_count = fmt_number_func(count)
        if age_group == 'total':
            total = formatted_count
        else:
            parts.append(f"{label}: {formatted_count}")

    detail = ", ".join(parts)
    if total and detail:
        return f"{detail} → {total}"
    elif total:
        return total
    return detail


def _is_numeric_scalar(value):
    """Return True for numeric scalars, excluding bool (bool is a subclass of int)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _format_boolean_for_display(value):
    """Format boolean-like values as localized Yes/No."""
    if value is True or (isinstance(value, str) and value.strip().lower() in ('true', 'yes', '1')):
        return _("Yes")
    if value is False or (isinstance(value, str) and value.strip().lower() in ('false', 'no', '0')):
        return _("No")
    return str(value)


def _format_metadata_label(key):
    """Map known metadata keys to human-readable labels."""
    labels = {
        'disaggregated_by_disability': _('Disaggregated by disability'),
        'washington_group_compliant': _('Washington Group compliant'),
    }
    return labels.get(key, key.replace('_', ' ').title())


def _format_metadata_dict(metadata):
    """Format metadata dicts (e.g. disability flags) as labeled Yes/No pairs."""
    if not isinstance(metadata, dict):
        return ""

    parts = []
    preferred = ['disaggregated_by_disability', 'washington_group_compliant']
    keys = list(metadata.keys())
    ordered = [k for k in preferred if k in keys] + [k for k in keys if k not in preferred]
    for key in ordered:
        val = metadata.get(key)
        if isinstance(val, bool):
            parts.append(f"{_format_metadata_label(key)}: {_format_boolean_for_display(val)}")
        elif val is not None and val != '':
            parts.append(f"{_format_metadata_label(key)}: {val}")
    return ", ".join(parts)


def _is_metadata_only_dict(data):
    """Return True when a dict contains only booleans and empty values."""
    if not isinstance(data, dict) or not data:
        return False
    return all(isinstance(v, bool) or v is None or v == '' for v in data.values())


def _format_emergency_operation_metadata(value):
    """Format emergency-operation disagg_data {name, code} for activity display."""
    if not isinstance(value, dict):
        return None
    keys = set(value.keys())
    if not keys or not keys.issubset({'name', 'code'}):
        return None
    name = str(value.get('name') or '').strip()
    code = str(value.get('code') or '').strip()
    if name == '[object Object]':
        name = ''
    if code == '[object Object]':
        code = ''
    if name and code:
        return f"{name} ({code})"
    if name:
        return name
    if code:
        return code
    return None


def _parse_field_value_for_display(value, data_not_available=None, not_applicable=None, form_item_id=None):
    """Parse field value to extract meaningful information for display in activity summaries."""
    # Handle data availability flags first
    if data_not_available:
        return "Data not available"
    if not_applicable:
        return "Not applicable"

    if value is None:
        return "N/A"

    # Helper for number formatting
    def _fmt_number(n):
        if isinstance(n, bool):
            return str(n)
        if isinstance(n, str):
            cleaned = n.strip().replace(',', '')
            if not cleaned:
                return n
            try:
                num = float(cleaned)
                n = int(num) if num.is_integer() else num
            except ValueError:
                return n
        elif not _is_numeric_scalar(n):
            return str(n)
        try:
            if isinstance(n, float) and n.is_integer():
                return f"{int(n):,}"
            return f"{int(n):,}" if isinstance(n, int) else f"{n:,}"
        except (ValueError, TypeError, OverflowError):
            return str(n)

    # Helper to format matrix data with row/column labels
    def _format_matrix_data(matrix_dict, form_item_id):
        """Format matrix data using actual row/column labels from FormItem config."""
        if not form_item_id:
            return None

        try:
            form_item = FormItem.query.get(form_item_id)
            if not form_item or form_item.item_type != 'matrix':
                return None

            # Get matrix config
            matrix_config = None
            if form_item.config and isinstance(form_item.config, dict):
                matrix_config = form_item.config.get('matrix_config')

            if not matrix_config or not isinstance(matrix_config, dict):
                return None

            # Get rows and columns
            rows = matrix_config.get('rows', [])
            columns = matrix_config.get('columns', [])

            # Helper to get label by index
            def get_row_label(index):
                """Get row label by 0-based index."""
                with suppress(ValueError, TypeError):
                    idx = int(index) - 1  # Convert from 1-based to 0-based
                    if 0 <= idx < len(rows):
                        row = rows[idx]
                        if isinstance(row, dict):
                            return row.get('label', f'Row {index}')
                        return str(row)
                return f'Row {index}'

            def get_column_label(index):
                """Get column label by 0-based index."""
                with suppress(ValueError, TypeError):
                    idx = int(index) - 1  # Convert from 1-based to 0-based
                    if 0 <= idx < len(columns):
                        col = columns[idx]
                        if isinstance(col, dict):
                            return col.get('label', f'Column {index}')
                        return str(col)
                return f'Column {index}'

            # Format matrix data
            parts = []
            for key, val in sorted(matrix_dict.items()):
                if val is None or val == 0:
                    continue
                # Parse key like "r1_c1" or "r2_c3"
                if key.startswith('r') and '_c' in key:
                    try:
                        row_num, col_num = key[1:].split('_c', 1)
                        row_label = get_row_label(row_num)
                        col_label = get_column_label(col_num)
                        parts.append(f"{row_label} × {col_label}: {_fmt_number(val)}")
                    except (ValueError, TypeError):
                        parts.append(f"{key.replace('_', ' ')}: {_fmt_number(val)}")
                else:
                    parts.append(f"{key.replace('_', ' ')}: {_fmt_number(val)}")

            if parts:
                return ", ".join(parts)
            return None
        except Exception as e:
            current_app.logger.debug(f"Error formatting matrix data: {e}")
            return None

    # If value is a string that looks like a dict, try to parse it
    if isinstance(value, str) and value.strip().startswith('{'):
        parsed = None
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            import ast
            try:
                parsed = ast.literal_eval(value.strip())
            except (ValueError, SyntaxError):
                parsed = None
        if isinstance(parsed, dict):
            value = parsed

    if isinstance(value, dict):
        emergency_display = _format_emergency_operation_metadata(value)
        if emergency_display:
            return emergency_display

        # Special handling for trimmed matrix changes coming from activity logs
        if value.get('_matrix_change'):
            # Remove sentinel and format only the changed cells
            core_items = [(k, v) for k, v in value.items() if k != '_matrix_change']
            parts = []
            for k, v in core_items:
                if v is None:
                    continue
                # Some plugins store per-cell metadata like
                # {'original': '1', 'modified': '1', 'isModified': False}.
                # For display we only care about the effective value, not the metadata.
                effective_v = v
                if isinstance(v, dict) and ('modified' in v or 'original' in v):
                    effective_v = v.get('modified', v.get('original'))
                parts.append(f"{k}: {_fmt_number(effective_v)}")
            if parts:
                return ", ".join(parts)
            return ""

        # Check if this looks like matrix data (keys match r\d+_c\d+ pattern)
        if form_item_id:
            matrix_formatted = _format_matrix_data(value, form_item_id)
            if matrix_formatted:
                return matrix_formatted
        # Handle complex field structures
        if 'mode' in value and 'values' in value:
            # Handle disaggregation fields
            mode = value.get('mode', '')
            values = value.get('values', {})
            if mode == 'total' and values:
                # For total mode, extract the direct value
                if 'direct' in values:
                    return _fmt_number(values['direct'])
                elif 'total' in values:
                    return _fmt_number(values['total'])
                else:
                    # Return first available value
                    for k, v in values.items():
                        if v is not None:
                            return _fmt_number(v)
            elif mode == 'disaggregated' and values:
                # Show first few disaggregated values
                items = list(values.items())[:3]  # Show first 3
                result = ", ".join([f"{k}: {_fmt_number(v)}" for k, v in items])
                if len(values) > 3:
                    result += f" (+{len(values) - 3} more)"
                return result
            else:
                return str(values)
        elif 'values' in value:
            # Handle other value structures
            return str(value['values'])
        else:
            # Handle 'direct' key with or without sibling keys (e.g. disability metadata)
            if 'direct' in value:
                direct_value = value['direct']
                if isinstance(direct_value, dict):
                    return _format_age_group_breakdown(direct_value, _fmt_number)
                if direct_value is not None:
                    return _fmt_number(direct_value)
                return ""
            elif 'total' in value:
                total_value = value['total']
                if isinstance(total_value, dict):
                    return _format_age_group_breakdown(total_value, _fmt_number)
                if total_value is not None:
                    return _fmt_number(total_value)
                return ""
            # Handle flat maps where all values are scalars, e.g. {'female': 234, 'male': 645}
            elif _is_metadata_only_dict(value):
                return _format_metadata_dict(value)
            elif all(
                isinstance(v, bool)
                or isinstance(v, str)
                or v is None
                or _is_numeric_scalar(v)
                for v in value.values()
            ):
                preferred = ['total', 'direct', 'indirect']
                keys = list(value.keys())
                ordered = [k for k in preferred if k in keys] + [k for k in keys if k not in preferred]
                parts = []
                for k in ordered:
                    v = value.get(k)
                    if v is None or v == '' or v == 0:
                        continue
                    label = _format_metadata_label(k)
                    if isinstance(v, bool):
                        parts.append(f"{label}: {_format_boolean_for_display(v)}")
                    elif isinstance(v, str):
                        parts.append(f"{label}: {v}")
                    else:
                        parts.append(f"{label}: {_fmt_number(v)}")
                if parts:
                    return ", ".join(parts)
                return ""
            else:
                # Complex nested dict: extract numeric breakdowns and boolean metadata separately.
                numeric_parts = []
                metadata_parts = []
                for k, v in value.items():
                    if isinstance(v, bool):
                        metadata_parts.append(f"{_format_metadata_label(k)}: {_format_boolean_for_display(v)}")
                    elif isinstance(v, str) and v.strip():
                        metadata_parts.append(f"{_format_metadata_label(k)}: {v}")
                    elif _is_numeric_scalar(v) and v != 0:
                        numeric_parts.append(f"{_format_metadata_label(k)}: {_fmt_number(v)}")
                    elif isinstance(v, dict):
                        if _is_metadata_only_dict(v):
                            formatted = _format_metadata_dict(v)
                            if formatted:
                                metadata_parts.append(formatted)
                        else:
                            sub_nums = {
                                sk: sv for sk, sv in v.items()
                                if _is_numeric_scalar(sv) and sv != 0
                            }
                            if sub_nums:
                                breakdown = _format_age_group_breakdown(sub_nums, _fmt_number)
                                if breakdown:
                                    numeric_parts.append(breakdown)
                parts = numeric_parts + metadata_parts
                if parts:
                    return ", ".join(parts)
                return ""
    elif isinstance(value, str):
        if value.strip() == '[object Object]':
            return "N/A"
        return _fmt_number(value)
    else:
        return _fmt_number(value) if _is_numeric_scalar(value) else str(value)

from app.utils.forms.matrix_activity import (  # noqa: E402
    MATRIX_HEADER_ACTIVITY_ROW,
    collect_matrix_activity_cell_changes,
    is_matrix_activity_payload,
    matrix_activity_row_label,
    matrix_activity_has_visible_changes as _matrix_activity_has_visible_changes,
    matrix_cell_activity_render_displays,
    matrix_cell_activity_values_differ,
    matrix_cell_display_value,
    normalize_matrix_activity_display,
    trim_matrix_activity_maps,
)

def _extract_changed_matrix_values(old_value, new_value):
    """
    For matrix-style values stored as dicts,
    return trimmed mappings that contain only the entries whose values changed.

    This is used for activity summaries so that recent activities only show the
    cells that actually changed instead of the full matrix.
    """
    def _split_flat_matrix_entries(raw_text):
        """
        Split payloads like:
          "1 A: {'original': '', 'modified': '', 'isModified': False}, 1 B: 34,345, Table: national_society"
        into top-level "key: value" chunks while preserving commas inside values.
        """
        entries = []
        if not isinstance(raw_text, str):
            return entries

        text = raw_text.strip()
        if not text:
            return entries

        start = 0
        brace_depth = 0
        quote_char = None
        i = 0
        while i < len(text):
            ch = text[i]

            if quote_char:
                if ch == quote_char and (i == 0 or text[i - 1] != "\\"):
                    quote_char = None
                i += 1
                continue

            if ch in ("'", '"'):
                quote_char = ch
                i += 1
                continue

            if ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
            elif ch == "," and brace_depth == 0:
                rest = text[i + 1 :].lstrip()
                # Separator only when the next top-level token looks like "key: value".
                # This avoids splitting thousands separators (e.g. "34,345").
                if re.match(r"[^:,{}][^:{}]*:\s*", rest):
                    token = text[start:i].strip()
                    if token:
                        entries.append(token)
                    start = i + 1
            i += 1

        tail = text[start:].strip()
        if tail:
            entries.append(tail)
        return entries

    def _parse_flat_matrix_mapping(raw_text):
        """Parse flattened matrix payload text into a dictionary."""
        parsed = {}
        for entry in _split_flat_matrix_entries(raw_text):
            if ":" not in entry:
                continue
            key, raw_val = entry.split(":", 1)
            key = str(key).strip()
            if not key:
                continue
            val_text = str(raw_val).strip()
            if not val_text:
                parsed[key] = ""
                continue
            try:
                # Prefer json.loads for numbers and JSON structures; avoid ast.literal_eval
                stripped = val_text.strip()
                if stripped.startswith(('{', '[', '"')) or (stripped and stripped[0] in '-0123456789'):
                    parsed[key] = json.loads(val_text)
                else:
                    parsed[key] = val_text
            except (json.JSONDecodeError, ValueError):
                parsed[key] = val_text
        return parsed or None

    def _safe_parse_mapping(val):
        # Already a dict
        if isinstance(val, dict):
            return val
        # Try to parse string representations of dicts
        if isinstance(val, str):
            stripped = val.strip()
            if stripped.startswith('{'):
                try:
                    return json.loads(stripped)
                except (json.JSONDecodeError, ValueError):
                    pass
                import ast
                try:
                    parsed = ast.literal_eval(stripped)
                    if isinstance(parsed, dict):
                        return parsed
                except (ValueError, SyntaxError):
                    return None
            # Some matrix plugins store a flat "key: value, key: value" payload.
            # Parse it so we can remove metadata-only entries from activity output.
            parsed_flat = _parse_flat_matrix_mapping(stripped)
            if isinstance(parsed_flat, dict):
                return parsed_flat
        return None

    old_map = _safe_parse_mapping(old_value)
    new_map = _safe_parse_mapping(new_value)

    # --- Case 1: matrix "cell diff" payloads (per-cell metadata) ---
    # Some matrix tables store deltas as a mapping of:
    #   "<row> <col>": { "original": "...", "modified": "...", "isModified": true/false }
    # This is what was showing up on the dashboard as raw metadata. Convert it into
    # a compact old/new mapping that includes ONLY changed cells, and mark it as
    # '_matrix_change' so the template uses render_matrix_change().
    def _looks_like_cell_delta(mapping):
        try:
            if not isinstance(mapping, dict) or not mapping:
                return False
            for k, v in mapping.items():
                if k == '_matrix_change' or (isinstance(k, str) and k.startswith('_')):
                    continue
                if isinstance(v, dict) and ('original' in v or 'modified' in v or 'isModified' in v):
                    return True
            return False
        except Exception as e:
            current_app.logger.debug("template helper failed: %s", e)
            return False

    def _normalize_cell_key(key):
        """
        Normalize keys like '109 Sp1' into '109_Sp1' so render_matrix_change can
        group by row and column.
        """
        try:
            k = str(key).strip()
            if '_' in k:
                return k
            if ' ' in k:
                a, b = k.split(' ', 1)
                a = a.strip()
                b = b.strip()
                if a and b:
                    return f"{a}_{b}"
            return k
        except Exception as e:
            current_app.logger.debug("_format_change_key failed: %s", e)
            return str(key)

    delta_map = None
    if isinstance(old_map, dict) and _looks_like_cell_delta(old_map):
        delta_map = old_map
    elif isinstance(new_map, dict) and _looks_like_cell_delta(new_map):
        delta_map = new_map

    if isinstance(delta_map, dict):
        trimmed_old = {'_matrix_change': True}
        trimmed_new = {'_matrix_change': True}

        keys_to_consider = set()
        if isinstance(old_map, dict):
            keys_to_consider.update(old_map.keys())
        if isinstance(new_map, dict):
            keys_to_consider.update(new_map.keys())

        for k in keys_to_consider:
            if k == '_matrix_change' or (isinstance(k, str) and k.startswith('_')):
                continue
            nk = _normalize_cell_key(k)
            old_entry = old_map.get(k) if isinstance(old_map, dict) else None
            new_entry = new_map.get(k) if isinstance(new_map, dict) else None

            # Metadata-style or scalar entries — compare user-visible values only.
            if matrix_cell_activity_values_differ(old_entry, new_entry):
                old_disp = matrix_cell_display_value(old_entry)
                new_disp = matrix_cell_display_value(new_entry)
                trimmed_old[nk] = old_disp
                trimmed_new[nk] = new_disp

        # If nothing changed, don't override caller values
        if len(trimmed_old) <= 1 and len(trimmed_new) <= 1:
            return None, None

        return trimmed_old, trimmed_new

    def _looks_like_matrix_cell_map(mapping):
        """Heuristic for flattened matrix payloads: keys like '<rowId>_<column>'."""
        if not isinstance(mapping, dict) or not mapping:
            return False
        candidate_keys = []
        for k in mapping.keys():
            if not isinstance(k, str):
                continue
            if k.startswith('_'):
                continue
            candidate_keys.append(k)
        if not candidate_keys:
            return False
        return any('_' in k for k in candidate_keys)

    # --- Case 2: flattened matrix payloads ---
    if not isinstance(old_map, dict) or not isinstance(new_map, dict):
        return None, None
    if not (_looks_like_matrix_cell_map(old_map) and _looks_like_matrix_cell_map(new_map)):
        return None, None

    return trim_matrix_activity_maps(old_map, new_map)


def postprocess_activity_summary_params(params, summary_key):
    """
    Trim matrix cell diffs and drop matrix entries that normalize to no visible change.
    Mutates params in place (updates changes list and count for multi-field activities).
    """
    if not isinstance(params, dict):
        return

    def _apply_matrix_processing(old_val, new_val):
        if not is_matrix_activity_payload(old_val, new_val):
            return old_val, new_val, True

        trimmed_old, trimmed_new = _extract_changed_matrix_values(old_val, new_val)
        if trimmed_old is not None and trimmed_new is not None:
            old_val, new_val = trimmed_old, trimmed_new
        else:
            old_val = old_val if isinstance(old_val, dict) else {}
            new_val = new_val if isinstance(new_val, dict) else {}

        if _matrix_activity_has_visible_changes(old_val, new_val):
            return old_val, new_val, True
        return None, None, False

    if summary_key == 'activity.form_data_updated.single':
        old_val, new_val, keep = _apply_matrix_processing(params.get('old'), params.get('new'))
        if keep:
            params['old'] = old_val
            params['new'] = new_val
        else:
            params['_suppress_matrix_display'] = True
        return

    if summary_key != 'activity.form_data_updated.multiple' or not isinstance(params.get('changes'), list):
        return

    filtered = []
    for change in params['changes']:
        if not isinstance(change, dict):
            continue
        old_val, new_val, keep = _apply_matrix_processing(change.get('old'), change.get('new'))
        if not keep:
            continue
        updated = dict(change)
        updated['old'] = old_val
        updated['new'] = new_val
        filtered.append(updated)

    params['changes'] = filtered
    params['count'] = len(filtered)


@bp.app_template_global()
def matrix_activity_has_visible_changes(old_value, new_value):
    """Jinja helper: True when matrix old/new contains displayable cell diffs."""
    return _matrix_activity_has_visible_changes(old_value, new_value)


from app.utils.http.route_helpers import normalize_value_for_display as _normalize_value_for_summary_display

def _localized_json_text(translations):
    """First non-empty string from a translation map for the active locale."""
    if isinstance(translations, str):
        with suppress(Exception):
            translations = json.loads(translations)
    if not isinstance(translations, dict):
        return ""
    from flask_babel import get_locale

    locale_code = (str(get_locale()) if get_locale() else "en").split("_", 1)[0]
    translation_key = get_translation_key()
    for key in (locale_code, translation_key, "en"):
        value = translations.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _matrix_column_activity_label(form_item_id, column_code):
    """Column name for a selectable-header change, or the column code."""
    code = str(column_code or "").strip()
    if not code or not form_item_id:
        return code
    try:
        form_item = _get_form_item_cached(form_item_id)
        config = getattr(form_item, "config", None) if form_item else None
        if isinstance(config, str):
            with suppress(Exception):
                config = json.loads(config)
        matrix = config.get("matrix_config") if isinstance(config, dict) else None
        if not isinstance(matrix, dict) and isinstance(config, dict):
            matrix = config
        for column in (matrix or {}).get("columns") or []:
            if not isinstance(column, dict):
                continue
            if str(column.get("name") or "").strip() != code:
                continue
            translated = _localized_json_text(column.get("name_translations"))
            if translated:
                return translated
            label = str(column.get("label") or "").strip()
            if label:
                return label
            return code
    except Exception as exc:
        current_app.logger.debug("matrix column activity label failed: %s", exc)
    return code


@bp.app_template_global()
def render_matrix_change(field_label, old_value, new_value, form_item_id=None):
    """
    Jinja helper to render matrix-style field changes in a grouped, human-friendly way.

    Output format (HTML, simplified):
        [Entity Name]:
        SP1: 0 → 1
        SP5: 1 → 0
    """
    from markupsafe import escape

    try:
        if not isinstance(old_value, dict) or not isinstance(new_value, dict):
            # Fallback to simple representation if values are not the expected dicts
            return f"{escape(field_label)}: {escape(str(new_value))}"

        rows = collect_matrix_activity_cell_changes(old_value, new_value)
        if not rows:
            return ""

        # Resolve entity names where possible (e.g. national society id -> NS name).
        # Field history already sits on the item, so an empty label must not render a lone colon.
        label_text = str(field_label or "").strip()
        html_parts = [f"{escape(label_text)}:<br>"] if label_text else []
        has_content = False

        def _row_sort_key(rc):
            rc_str = str(rc)
            if rc_str == MATRIX_HEADER_ACTIVITY_ROW:
                return (0, 0, "")
            if rc_str.isdigit():
                return (1, int(rc_str), "")
            return (2, 0, rc_str)

        for row_code in sorted(rows.keys(), key=_row_sort_key):
            is_header_row = str(row_code) == MATRIX_HEADER_ACTIVITY_ROW
            entity_label = None
            if not is_header_row:
                entity_label = matrix_activity_row_label(row_code, old_value, new_value) or str(row_code)
                try:
                    if str(row_code).isdigit():
                        country = Country.query.get(int(row_code))
                        if country:
                            # Use localized NS name when available
                            entity_label = _get_localized_national_society_name(country)
                except Exception as e:
                    current_app.logger.debug("entity label lookup failed: %s", e)
                    entity_label = str(row_code)

            row_lines = []
            for col_label, old_v, new_v in sorted(rows[row_code], key=lambda item: str(item[0])):
                if is_header_row:
                    col_label_str = _matrix_column_activity_label(form_item_id, col_label)
                else:
                    col_label_str = str(col_label).strip()
                old_disp, new_disp = matrix_cell_activity_render_displays(old_v, new_v)
                if old_disp == new_disp:
                    continue

                if not old_disp and new_disp:
                    row_lines.append(
                        f"{escape(col_label_str)}: {escape(new_disp)}<br>"
                    )
                elif old_disp and not new_disp:
                    row_lines.append(
                        f"{escape(col_label_str)}: {escape(old_disp)} &rarr; <em>removed</em><br>"
                    )
                else:
                    row_lines.append(
                        f"{escape(col_label_str)}: {escape(old_disp)} &rarr; {escape(new_disp)}<br>"
                    )

            if row_lines:
                has_content = True
                if entity_label:
                    html_parts.append(f"<span class='font-semibold'>{escape(entity_label)}</span>:<br>")
                html_parts.extend(row_lines)

        if not has_content:
            return ""
        return "".join(html_parts)
    except Exception as e:
        current_app.logger.error(f"Error rendering matrix change summary: {e}", exc_info=True)
        # Safe fallback – show the new value in a basic way
        try:
            return f"{escape(field_label)}: {escape(str(new_value))}"
        except Exception as e:
            current_app.logger.debug("format_change_display failed: %s", e)
            return ""

def _get_localized_indicator_bank_name_by_id(indicator_bank_id, fallback_name=None):
    """Resolve localized indicator name by IndicatorBank id (for dynamic indicator activities)."""
    if not indicator_bank_id:
        return fallback_name or "Unknown Indicator"
    try:
        from app.models import IndicatorBank
        from app.utils.forms.form_localization import get_localized_indicator_name
        indicator = IndicatorBank.query.get(indicator_bank_id)
        if not indicator:
            return fallback_name or "Deleted Indicator"
        return get_localized_indicator_name(indicator) or fallback_name or indicator.name
    except Exception as e:
        current_app.logger.error(f"Error getting localized indicator bank name for ID {indicator_bank_id}: {e}")
        return fallback_name or "Unknown Indicator"


def _get_form_item_cached(form_item_id):
    """Return FormItem by id using a per-request cache stored in flask.g."""
    cache = g.get('_form_item_cache')
    if cache is None:
        g._form_item_cache = {}
        cache = g._form_item_cache
    if form_item_id not in cache:
        cache[form_item_id] = FormItem.query.get(form_item_id)
    return cache[form_item_id]


def get_localized_field_name_by_id(form_item_id, fallback_name=None):
    """Get localized field name by FormItem id for activity display."""
    if not form_item_id:
        return fallback_name or "Unknown Field"

    try:
        from flask_babel import get_locale
        from app.utils.forms.form_localization import get_translation_key, get_localized_indicator_name

        translation_key = get_translation_key()
        locale_code = (str(get_locale()) if get_locale() else 'en').split('_', 1)[0]

        form_item = _get_form_item_cached(form_item_id)
        if not form_item:
            return fallback_name or "Deleted Field"

        # For indicators with indicator_bank, use the proper localization function
        if form_item.is_indicator and form_item.indicator_bank:
            return get_localized_indicator_name(form_item.indicator_bank)

        # For other item types, read label_translations directly
        raw_trans = getattr(form_item, 'label_translations', None)
        translations_dict = {}
        if isinstance(raw_trans, dict):
            translations_dict = raw_trans
        elif isinstance(raw_trans, str):
            try:
                translations_dict = json.loads(raw_trans) or {}
            except json.JSONDecodeError:
                translations_dict = {}

        if translations_dict:
            for key in [locale_code, translation_key, 'en']:
                val = translations_dict.get(key)
                if isinstance(val, str) and val.strip():
                    return val

        return fallback_name or form_item.label

    except Exception as e:
        current_app.logger.error(f"Error getting localized field name for ID {form_item_id}: {e}")
        return fallback_name or "Unknown Field"

def _activity_title_variable_context(assignment_id):
    """Assignment-scoped variable values for form-item titles, cached per request."""
    cache = getattr(g, '_activity_title_variable_context', None)
    if cache is None:
        cache = {}
        g._activity_title_variable_context = cache
    try:
        key = int(assignment_id)
    except (TypeError, ValueError):
        return None
    if key not in cache:
        cache[key] = _load_activity_title_variable_context(key)
    return cache[key]


def _load_activity_title_variable_context(assignment_id):
    from app.models.forms import FormTemplateVersion
    from app.services.forms.variable_resolution_service import VariableResolutionService

    empty = {'resolved': {}, 'configs': {}, 'aes': None, 'bank_cache': {}}
    try:
        aes = AssignmentEntityStatus.query.get(assignment_id)
        if aes is None:
            return empty
        template = getattr(getattr(aes, 'assigned_form', None), 'template', None)
        published_id = getattr(template, 'published_version_id', None) if template else None
        version = FormTemplateVersion.query.get(published_id) if published_id else None
        resolved = VariableResolutionService.resolve_variables(version, aes) or {}
        configs = getattr(version, 'variables', None) or {}
        if not isinstance(configs, dict):
            configs = {}
        try:
            from app.services.forms.section_binding import resolve_section_variables
            for name, value in (resolve_section_variables(aes) or {}).items():
                if value:
                    resolved[name] = value
        except Exception as exc:
            current_app.logger.debug(
                "Section variable resolution skipped for activity title: %s", exc
            )
        return {
            'resolved': resolved,
            'configs': configs,
            'aes': aes,
            'bank_cache': {},
        }
    except Exception as exc:
        current_app.logger.debug("Activity title variable context failed: %s", exc)
        return empty


def _resolve_form_item_title_variables(label, assignment_id, form_item=None):
    """Replace [variable] tokens in a form-item title using the assignment context."""
    if not label or not assignment_id or '[' not in str(label):
        return label
    context = _activity_title_variable_context(assignment_id)
    if not context:
        return label
    resolved = context.get('resolved') or {}
    configs = context.get('configs') or {}
    if not resolved and not configs:
        return label

    vars_for_text = resolved
    if form_item is not None and configs:
        from app.services.forms.variable_resolution_service import VariableResolutionService

        names = VariableResolutionService._VAR_PATTERN.findall(str(label))
        merged = None
        for var_name in names:
            cfg = configs.get(var_name)
            if not (isinstance(cfg, dict) and cfg.get('match_by_indicator_bank')):
                continue
            value = VariableResolutionService.resolve_variable_by_indicator_bank(
                cfg,
                context.get('aes'),
                form_item,
                cache=context.get('bank_cache'),
            )
            if merged is None:
                merged = dict(resolved)
            merged[var_name] = value
        if merged is not None:
            vars_for_text = merged

    if not vars_for_text:
        return label
    try:
        from app.services.forms.variable_resolution_service import VariableResolutionService
        return VariableResolutionService.replace_variables_in_text(
            str(label), vars_for_text, configs
        )
    except Exception as exc:
        current_app.logger.debug("Form item title variable replacement failed: %s", exc)
        return label


@bp.app_template_global()
def localized_field_name(field_id, fallback_name=None, field_id_kind=None, assignment_id=None):
    """Jinja helper to resolve localized field names in templates.

    Handles both:
    - FormItem ids (normal sections)
    - IndicatorBank ids (dynamic indicator sections), where the UI uses the IndicatorBank id
      as the DOM field id/anchor ("field-<id>").

    If field_id_kind is not provided, we try to disambiguate using assignment_id (when available).
    Titles that contain template variables (for example ``[assignment_year]``) are resolved
    for the assignment, matching the entry form.
    """
    try:
        if not field_id:
            return fallback_name or ""

        kind = (str(field_id_kind).lower().strip() if field_id_kind is not None else "")
        form_item = None
        if kind in ("indicator_bank", "indicatorbank", "indicator_bank_id"):
            label = _get_localized_indicator_bank_name_by_id(field_id, fallback_name=fallback_name)
        elif kind in ("form_item", "formitem", "form_item_id"):
            label = get_localized_field_name_by_id(field_id, fallback_name)
            form_item = (getattr(g, '_form_item_cache', None) or {}).get(field_id)
        else:
            label = None
            # No explicit kind: disambiguate using assignment/template when possible.
            if assignment_id:
                with suppress(Exception):
                    aes = AssignmentEntityStatus.query.get(assignment_id)
                    assigned_template_id = (
                        aes.assigned_form.template_id
                        if aes and getattr(aes, "assigned_form", None)
                        else None
                    )
                    if assigned_template_id:
                        fi = FormItem.query.get(field_id)
                        # If the FormItem exists but belongs to a different template, treat this id as an IndicatorBank id.
                        if not fi or (getattr(fi, "template_id", None) not in (None, assigned_template_id)):
                            label = _get_localized_indicator_bank_name_by_id(
                                field_id, fallback_name=fallback_name
                            )
                        else:
                            form_item = fi
            if label is None:
                label = get_localized_field_name_by_id(field_id, fallback_name)
                if form_item is None:
                    form_item = (getattr(g, '_form_item_cache', None) or {}).get(field_id)

        return _resolve_form_item_title_variables(label, assignment_id, form_item)
    except Exception as e:
        current_app.logger.debug("get_localized_field_name failed: %s", e)
        return fallback_name or ""

# EntityService is now registered as a template global in app/__init__.py

@bp.app_template_global()
def format_activity_value(value, form_item_id=None, compare_value=None):
    """Format activity values (including disaggregations) for template display.

    If compare_value is provided, returns formatted value only if it differs from compare_value.
    Returns empty string if values are the same.

    SECURITY: Output is HTML-escaped since templates use |safe filter on this function.
    """
    from markupsafe import escape as html_escape

    try:
        formatted_value = _normalize_value_for_summary_display(_parse_field_value_for_display(value, form_item_id=form_item_id))

        # If compare_value is provided, compare the formatted values
        if compare_value is not None:
            with suppress(Exception):
                formatted_compare = _normalize_value_for_summary_display(_parse_field_value_for_display(compare_value, form_item_id=form_item_id))
                # If values are the same, return empty string
                if formatted_value == formatted_compare:
                    return ""

        # SECURITY: Escape HTML to prevent XSS when used with |safe filter
        return html_escape(str(formatted_value)) if formatted_value else ""
    except Exception as e:
        current_app.logger.debug("format_answer_value failed: %s", e)
        try:
            formatted_value = str(value)
            # If compare_value is provided, compare
            if compare_value is not None:
                with suppress(Exception):
                    formatted_compare = str(compare_value)
                    if formatted_value == formatted_compare:
                        return ""
            # SECURITY: Escape HTML to prevent XSS when used with |safe filter
            return html_escape(formatted_value)
        except Exception as e2:
            current_app.logger.debug("format_answer_value fallback failed: %s", e2)
            return ""

@bp.app_template_global()
def get_localized_template_name(template):
    """Jinja helper to get localized template name in templates."""
    try:
        return _get_localized_template_name(template)
    except Exception as e:
        current_app.logger.debug("get_template_name failed: %s", e)
        return template.name if template else _("Unknown Template")

def _assignment_entity_status_value(assignment_entity_status) -> str:
    status = assignment_entity_status.status
    if hasattr(status, 'value'):
        return status.value
    return str(status).strip().lower().replace(' ', '_')


@bp.app_template_global()
def assignment_status_workflow_steps(assignment_entity_status=None):
    """Ordered workflow steps for pipeline UI.

    - Omits ``sent_for_review`` unless delegation review is enabled on the assignment.
    - Shows ``requires_revision`` only when that is the current status (replaces ``in_progress``).
    """
    steps = [value for value, _label in AssignmentEntityStatusValue.choices()]
    steps = [
        step
        for step in steps
        if step != AssignmentEntityStatusValue.cancelled.value
    ]
    if assignment_entity_status is None:
        return steps

    from app.services.assignments.workflow_service import review_enabled

    current = _assignment_entity_status_value(assignment_entity_status)

    if not review_enabled(assignment_entity_status):
        steps = [
            step
            for step in steps
            if step != AssignmentEntityStatusValue.sent_for_review.value
        ]

    revision_value = AssignmentEntityStatusValue.requires_revision.value
    in_progress_value = AssignmentEntityStatusValue.in_progress.value

    if current == revision_value:
        steps = [step for step in steps if step != in_progress_value]
    else:
        steps = [step for step in steps if step != revision_value]

    return steps


@bp.app_template_global()
def assignment_status_step_description(status):
    """Jinja helper: short explanation of each assignment workflow step for the pipeline tooltip."""
    if not status:
        return ''

    if hasattr(status, 'value'):
        status = status.value

    status_lower = str(status).strip().casefold().replace(' ', '_')

    description_map = {
        'pending': _(
            'The assignment is available but data entry has not started yet.'
        ),
        'in_progress': _(
            'Data entry is underway. You can save drafts and continue completing the form.'
        ),
        'requires_revision': _(
            'Changes were requested. Update the form and submit again when ready.'
        ),
        'sent_for_review': _(
            'The form was sent for delegation review before final submission.'
        ),
        'submitted': _(
            'The form was submitted and is awaiting validation by an administrator.'
        ),
        'approved': _(
            'The submission was validated and approved. Data entry is complete.'
        ),
        'cancelled': _(
            'This assignment was cancelled and is no longer required for submission.'
        ),
        'rejected': _('This submission was rejected.'),
        'closed': _('This assignment is closed and no further changes are expected.'),
    }

    return description_map.get(status_lower, '')


@bp.app_template_global()
def localize_status(status):
    """Jinja helper to localize assignment status strings."""
    if not status:
        return status

    if hasattr(status, 'value'):
        status = status.value

    status_lower = str(status).strip().casefold().replace(' ', '_')

    # Map canonical snake_case values to translation keys
    status_map = {
        'pending': _('Pending'),
        'upcoming': _('Upcoming'),
        'in_progress': _('In Progress'),
        'submitted': _('Submitted'),
        'approved': _('Approved'),
        'requires_revision': _('Requires Revision'),
        'sent_for_review': _('Sent for Review'),
        'cancelled': _('Cancelled'),
        'not_started': _('Not Started'),
        'rejected': _('Rejected'),
        'closed': _('Closed'),
    }

    return status_map.get(status_lower, status)


@bp.app_template_global()
def assignment_display_status(assignment_entity_status):
    """Jinja helper: Upcoming for a project cycle whose window has not opened."""
    from app.services.projects.service import assignment_display_status as _display

    return _display(assignment_entity_status)


@bp.app_template_global()
def get_localized_national_society_name(country):
    """Jinja helper to get localized National Society name in templates."""
    try:
        return _get_localized_national_society_name(country)
    except Exception as e:
        current_app.logger.debug("get_national_society_name failed: %s", e)
        return country.name if country else _("Unknown")

@bp.app_template_global()
def join_localized_entity_phrase(prefix, entity_name, locale=None):
    """Jinja helper for locale-aware prefix + entity labels (dashboard headings)."""
    from app.utils.forms.form_localization import join_localized_entity_phrase as _join
    return _join(prefix, entity_name, locale)

@bp.app_template_global()
def render_activity_summary(activity):
    from flask_babel import _ as babel_
    from flask_babel import ngettext as babel_ngettext
    from flask_babel import get_locale

    current_locale = str(get_locale()) if get_locale() else 'en'

    # Extract context
    ctx = {}
    try:
        raw = getattr(activity, 'summary_params', None)
        if isinstance(raw, dict):
            params = raw.copy()  # Make a copy to avoid modifying original
        else:
            params = {}
    except Exception as e:
        current_app.logger.debug("params parse failed: %s", e)
        params = {}

    key = getattr(activity, 'summary_key', None)

    assignment_title = str(params.get('assignment_title') or '').strip()
    if assignment_title:
        params['template'] = assignment_title

    # Get field_id for matrix formatting
    field_id = params.get('field_id')

    # Parse complex field values for better display
    if 'old' in params:
        params['old'] = _normalize_value_for_summary_display(_parse_field_value_for_display(params['old'], form_item_id=field_id))
    if 'new' in params:
        params['new'] = _normalize_value_for_summary_display(_parse_field_value_for_display(params['new'], form_item_id=field_id))

    # Get localized field name for single field updates
    if 'field_id' in params and 'field' in params:
        params['field'] = localized_field_name(
            params.get('field_id'),
            fallback_name=params.get('field'),
            field_id_kind=params.get('field_id_kind'),
            assignment_id=getattr(activity, 'assignment_id', None)
        )

    # Determine specialized formatting for data change activities
    change_type = (params.get('change_type') or 'updated').lower()

    if key == 'activity.form_data_updated.single':
        # Neutral text without the verb; verb shown as a colored badge in the template
        if change_type == 'added':
            template_str = babel_("%(field)s: %(new)s")
        elif change_type == 'removed':
            template_str = babel_("%(field)s: %(old)s")
        else:
            template_str = babel_("%(field)s: %(old)s → %(new)s")
        try:
            return template_str % params
        except Exception as e:
            current_app.logger.error(f"render_activity_summary: Error formatting single-change message: {e}")
            return template_str

    if key == 'activity.form_data_updated.multiple':
        # Simplified approach - just use the dominant change type
        # IMPORTANT: pluralization must be handled via ngettext so languages like Arabic
        # don't end up with "حقلs" (appending English 's').
        try:
            count = int(params.get('count') or 0)
        except Exception as e:
            current_app.logger.debug("count parse failed: %s", e)
            count = 0
        params['count'] = count
        # Template name used in the summary text
        template_name = params.get('template', '')

        if change_type == 'added':
            template_str = babel_ngettext(
                "Added %(count)d field in %(template)s",
                "Added %(count)d fields in %(template)s",
                count,
                count=count,
                template=template_name
            )
        elif change_type == 'removed':
            template_str = babel_ngettext(
                "Removed %(count)d field in %(template)s",
                "Removed %(count)d fields in %(template)s",
                count,
                count=count,
                template=template_name
            )
        else:
            template_str = babel_ngettext(
                "Updated %(count)d field in %(template)s",
                "Updated %(count)d fields in %(template)s",
                count,
                count=count,
                template=template_name
            )

        return template_str

    messages = {
        'activity.assignment_created': babel_("Assignment created: %(template)s"),
        'activity.assignment_submitted': babel_("Assignment submitted: %(template)s"),
        'activity.assignment_sent_for_review': babel_("Assignment sent for review: %(template)s"),
        'activity.assignment_returned_for_revision': babel_("Assignment returned for revision: %(template)s"),
        'activity.assignment_approved': babel_("Assignment approved: %(template)s"),
        'activity.assignment_reopened': babel_("Assignment reopened: %(template)s"),
        'activity.document_uploaded': babel_("Document uploaded: %(document)s"),
        'activity.discussion_comment_added': babel_("Comment added by %(user)s"),
        'activity.discussion_comment_edited': babel_("Comment edited by %(user)s"),
        'activity.discussion_comment_deleted': babel_("Comment deleted by %(user)s"),
        'activity.self_report_created': babel_("Self-report created: %(template)s"),
        'activity.audit_user_activity': babel_("User %(action)s"),
        'activity.audit_admin_action': babel_("Admin %(action)s %(target)s"),
        'activity.legacy_removed': babel_("Activity"),
        'activity.excel_import': babel_("Excel imported: %(count)s values loaded"),
        'activity.upr_excel_import': babel_("UPR Country Reporting Excel imported: %(count)s values staged"),
    }

    if key in messages:
        try:
            return messages[key] % params
        except Exception as e:
            current_app.logger.error(f"render_activity_summary: Error formatting message for key '{key}': {e}")
            return messages[key]

    return ""


_DASHBOARD_DONE_STATUSES = frozenset(
    {"submitted", "approved", "requires_revision", "sent_for_review", "cancelled"}
)


def _dashboard_reporting_period_sort_key(period: str):
    m = re.match(r"^Y(\d+)Q(\d+)$", (period or "").strip())
    if m:
        return (0, int(m.group(1)), int(m.group(2)), "")
    if (period or "").casefold() == "final":
        return (1, 0, 0, period or "")
    return (2, 0, 0, period or "")


def dashboard_assignment_is_overdue(item: dict, current_date) -> bool:
    if item.get("type") != "assigned":
        return False
    date_info = item.get("date_info")
    if not date_info:
        return False
    try:
        due = date_info.date() if hasattr(date_info, "date") else date_info
    except (AttributeError, TypeError, ValueError):
        return False
    if due >= current_date:
        return False
    return item.get("status") not in _DASHBOARD_DONE_STATUSES


def _dashboard_cycle_due_date(cycle):
    """Due date (date) of a dashboard cycle item, or None."""
    date_info = cycle.get("date_info")
    if not date_info:
        return None
    try:
        return date_info.date() if hasattr(date_info, "date") else date_info
    except (AttributeError, TypeError, ValueError):
        return None


def _dashboard_cycle_sort_key(cycle):
    """Chronological order: by due date (undated last), then period name."""
    import datetime as _dt

    due = _dashboard_cycle_due_date(cycle)
    af = getattr(cycle.get("item_object"), "assigned_form", None)
    period = af.period_name if af else ""
    return (due is None, due or _dt.date.max, _dashboard_reporting_period_sort_key(period))


def _pick_project_dashboard_cycle_index(cycles, current_date) -> int:
    """Active round = the cycle with the next due date on/after today.

    Cycles must be sorted by due date. If every cycle is past due, the latest one is active.
    """
    if not cycles:
        return 0
    for i, cycle in enumerate(cycles):
        due = _dashboard_cycle_due_date(cycle)
        if due is not None and due >= current_date:
            return i
    for i in range(len(cycles) - 1, -1, -1):
        if _dashboard_cycle_due_date(cycles[i]) is not None:
            return i
    return len(cycles) - 1


def _dashboard_item_is_project_assignment(item: dict) -> bool:
    if item.get("type") != "assigned":
        return False
    aes = item.get("item_object")
    return bool(aes and getattr(aes, "entity_type", None) == EntityType.project.value)


def dashboard_assignment_entity_filter(entity_type: str, entity_id: int):
    """Assignments shown for one dashboard entity.

    A country dashboard also includes project-entity rows for projects in that
    country. Those rows are collapsed into one project card per project.
    """
    from sqlalchemy import and_, or_

    from app import db

    clause = and_(
        AssignmentEntityStatus.entity_type == entity_type,
        AssignmentEntityStatus.entity_id == entity_id,
    )
    if entity_type != EntityType.country.value:
        return clause
    try:
        from app.models.projects import Project

        project_ids = [
            pid
            for (pid,) in db.session.query(Project.id)
            .filter(Project.country_id == entity_id)
            .all()
        ]
    except Exception as e:
        current_app.logger.debug("Project dashboard filter skipped: %s", e)
        return clause
    if not project_ids:
        return clause
    return or_(
        clause,
        and_(
            AssignmentEntityStatus.entity_type == EntityType.project.value,
            AssignmentEntityStatus.entity_id.in_(project_ids),
        ),
    )


def dashboard_cycle_label(period_name: str, reference: str = "") -> str:
    """Cycle text on a project card.

    Stored period names are ``<project code> · <slot>``. The cycle line keeps
    the slot only (``Y2Q3``, ``2026-01``).
    """
    raw = (period_name or "").strip()
    if not raw:
        return raw
    from app.services.projects.service import CYCLE_PERIOD_SEP

    prefix = f"{(reference or '').strip()}{CYCLE_PERIOD_SEP}"
    if (reference or "").strip() and raw.startswith(prefix):
        return raw[len(prefix):].strip() or raw
    return raw


def dashboard_project_card_heading(portfolio, fund, reference, title) -> tuple[str, str]:
    """Title and subtitle for one project assignment card.

    An Emergency Operations card title is the fund, the appeal code, and the disaster name.
    A portfolio still stored as DREF uses the same layout. Every other project card uses
    the project name as the title and leaves the subtitle empty.
    """
    ref = (reference or "").strip()
    name = (title or "").strip()
    portfolio_name = (portfolio or "").strip()
    if portfolio_name in {"DREF", "Emergency Operations"}:
        fallback = "DREF" if portfolio_name == "DREF" else "Emergency Operations"
        label = (fund or "").strip() or fallback
        heading = f"{label} {ref}".strip()
        if name and name != ref:
            heading = f"{heading} — {name}"
        return heading, ""
    return (name or ref), ""


def group_dashboard_project_assignments(items, current_date):
    """Collapse project entity AES rows into one dashboard card with cycle dropdown."""
    from collections import defaultdict

    from app.models.projects import Project

    by_project = defaultdict(list)
    for item in items or []:
        if _dashboard_item_is_project_assignment(item):
            by_project[item["item_object"].entity_id].append(item)
    if not by_project:
        return items

    projects = {
        p.id: p for p in Project.query.filter(Project.id.in_(list(by_project.keys()))).all()
    }
    groups = {}
    for pid, cycle_items in by_project.items():
        cycle_items.sort(key=_dashboard_cycle_sort_key)
        proj = projects.get(pid)
        active = _pick_project_dashboard_cycle_index(cycle_items, current_date)
        reference = proj.reference if proj else f"#{pid}"
        title = (proj.title or "") if proj else ""
        portfolio = (proj.portfolio or "") if proj else ""
        card_title, card_subtitle = dashboard_project_card_heading(
            portfolio,
            proj.fund if proj else "",
            reference,
            title,
        )
        for cycle in cycle_items:
            aes = cycle.get("item_object")
            form = getattr(aes, "assigned_form", None) if aes is not None else None
            cycle["cycle_label"] = dashboard_cycle_label(
                form.period_name if form is not None else "",
                reference,
            )
        groups[pid] = {
            "type": "project_group",
            "project_id": pid,
            "project_reference": reference,
            "project_title": title,
            "project_card_title": card_title,
            "project_card_subtitle": card_subtitle,
            "project_status": (proj.status or "") if proj else "",
            "project_closed": bool(proj and not proj.is_open),
            "cycles": cycle_items,
            "active_cycle_index": active,
            "is_public": False,
            "any_overdue": (not (proj and not proj.is_open))
            and any(dashboard_assignment_is_overdue(c, current_date) for c in cycle_items),
        }

    seen = set()
    grouped = []
    for item in items:
        if _dashboard_item_is_project_assignment(item):
            pid = item["item_object"].entity_id
            if pid in seen:
                continue
            seen.add(pid)
            grouped.append(groups[pid])
        else:
            grouped.append(item)
    return grouped


def dashboard_assigned_item(aes, completion_metrics, page_progress=None, last_modified_user=None, contributors=None):
    """The dashboard card entry for one assignment row."""
    template = aes.assigned_form.template
    return {
        'type': 'assigned',
        'name': f"{aes.assigned_form.period_name} - {template.name if template else 'Template Missing'}",
        'status': aes.status,
        'status_timestamp': aes.status_timestamp,
        'date_info': aes.due_date,
        'completion_rate': completion_metrics.completion_rate,
        'completion_filled_items': completion_metrics.filled_items,
        'completion_total_items': completion_metrics.total_items,
        'item_object': aes,
        'is_public': False,
        'last_modified_user': last_modified_user,
        'contributors': contributors or [],
        'submitted_by_user': aes.submitted_by_user,
        'approved_by_user': aes.approved_by_user,
        'submitted_at': aes.submitted_at,
        'sent_for_review_by_user': aes.sent_for_review_by_user,
        'sent_for_review_at': aes.sent_for_review_at,
        'page_progress': page_progress or {'enabled': False, 'submitted': 0, 'total': 0},
    }


def dashboard_assigned_item_is_current(item, now) -> bool:
    """Whether an assigned item goes under current assignments (otherwise past).

    Closed rounds and cancelled reports are past (unless the entity was reopened). Approved reports stay current for
    ``PAST_ASSIGNMENT_DAYS``, pending and in-progress ones for a year; reports with the reviewer stay current.
    """
    from datetime import timedelta, timezone

    from app.utils.api.api_helpers import PAST_ASSIGNMENT_DAYS

    try:
        aes = item['item_object']
        if aes and aes.is_round_closed_for_entity():
            return False
    except (AttributeError, TypeError):
        pass
    status = item['status']
    if status in ('requires_revision', 'sent_for_review', 'submitted'):
        return True
    if status == 'cancelled':
        return False
    if status not in ('approved', 'pending', 'in_progress'):
        return True
    status_ts = item.get('status_timestamp')
    if status_ts is None:
        try:
            status_ts = item['item_object'].assigned_form.assigned_at
        except Exception as e:
            current_app.logger.debug("status_ts lookup failed: %s", e)
            status_ts = None
    if status_ts and status_ts.tzinfo is None:
        status_ts = status_ts.replace(tzinfo=timezone.utc)
    if not status_ts:
        return True
    if status == 'approved':
        return status_ts >= now - timedelta(days=PAST_ASSIGNMENT_DAYS)
    return status_ts >= now - timedelta(days=365)


def build_my_project_activities(user, limit=10):
    """Latest activity on the user's projects (reports saved, handed in, approved, reopened), newest first.

    Same rows and wording as the country activity list; reports the user may not open are left out.
    """
    from sqlalchemy import desc

    from app.models import EntityActivityLog
    from app.models.enums import EntityType
    from app.services.notification.core import enhance_activity_with_audit_data
    from app.services.projects.dashboard_cards import my_project_ids

    project_ids = my_project_ids(user)
    if not project_ids:
        return []
    rows = (
        EntityActivityLog.query.filter(
            EntityActivityLog.entity_type == EntityType.project.value,
            EntityActivityLog.entity_id.in_(project_ids),
        )
        .order_by(desc(EntityActivityLog.timestamp))
        .limit(limit * 4)
        .all()
    )
    activities = filter_dashboard_assignment_activities([enhance_activity_with_audit_data(a, [], []) for a in rows])[:limit]
    try:
        enrich_dashboard_recent_activities(activities)
    except Exception as exc:
        current_app.logger.debug("Could not enrich project activities: %s", exc)
    return activities


def build_my_project_contacts(groups, user):
    """The people on the user's projects, like the country focal points: National Society focal points and IFRC
    project managers, one row per person with the projects they are on. The user themself is left out."""
    from app.models import Project

    ids = [g["project_id"] for g in groups or []]
    if not ids:
        return {"focal": [], "managers": []}
    me = (getattr(user, "email", "") or "").strip().casefold()
    out = {"focal": {}, "managers": {}}
    for p in Project.query.filter(Project.id.in_(ids)).all():
        title = p.title or p.reference
        for key, name, email in (("focal", p.focal_name, p.focal_email), ("managers", p.manager_name, p.manager_email)):
            email = (email or "").strip()
            if not email or email.casefold() == me:
                continue
            entry = out[key].setdefault(email.casefold(), {"name": (name or "").strip() or email, "email": email, "projects": []})
            entry["projects"].append(title)
    return {k: sorted(v.values(), key=lambda e: e["name"].casefold()) for k, v in out.items()}


def build_my_project_groups(user, current_date):
    """One project card per project that names ``user`` as manager or focal person, in every country.

    Returns ``(groups, aes_rows)``: the cards (current reports only, the same rules as the country list) and the
    report rows behind them, for the plugin badges. Reports the user cannot open are left out.
    """
    from sqlalchemy.orm import joinedload

    from app import db
    from app.models import AssignedForm
    from app.models.enums import AssignmentScope
    from app.services.assignments.access_service import apply_assignment_access
    from app.services.assignments.completion_service import AssignmentCompletionService
    from app.services.assignments.page_submission_service import prefetch_page_progress
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.projects.dashboard_cards import card_sort_key, my_project_ids
    from app.utils.common.datetime_helpers import utc_sort_key, utcnow

    project_ids = my_project_ids(user)
    if not project_ids:
        return [], []
    rows = (
        apply_assignment_access(
            AssignmentEntityStatus.query.join(
                AssignedForm, AssignedForm.id == AssignmentEntityStatus.assigned_form_id
            ),
            user,
            AssignmentEntityStatus.assigned_form_id,
        )
        .options(
            joinedload(AssignmentEntityStatus.assigned_form).joinedload(AssignedForm.template),
            joinedload(AssignmentEntityStatus.submitted_by_user),
            joinedload(AssignmentEntityStatus.approved_by_user),
            joinedload(AssignmentEntityStatus.sent_for_review_by_user),
        )
        .filter(
            AssignmentEntityStatus.entity_type == EntityType.project.value,
            AssignmentEntityStatus.entity_id.in_(project_ids),
            AssignedForm.scope == AssignmentScope.project_cycle.value,
            AssignedForm.is_active.is_(True),
        )
        .all()
    )
    # load the projects once, so the per-project access check below reads them from the session
    from app.models.projects import Project

    Project.query.filter(Project.id.in_(project_ids)).all()
    allowed = {}
    aes_rows = []
    for aes in rows:
        if aes.entity_id not in allowed:
            allowed[aes.entity_id] = AuthorizationService.user_can_access_entity(user, 'project', aes.entity_id)
        if allowed[aes.entity_id]:
            aes_rows.append(aes)
    if not aes_rows:
        return [], []
    template_ids = {a.assigned_form.template.id for a in aes_rows if a.assigned_form and a.assigned_form.template}
    completion = AssignmentCompletionService.prefetch(template_ids, [a.id for a in aes_rows])
    page_progress = prefetch_page_progress(aes_rows)
    now = utcnow()
    items = []
    for aes in aes_rows:
        template = aes.assigned_form.template
        item = dashboard_assigned_item(
            aes, completion.metrics_for(aes.id, template.id if template else None), page_progress.get(aes.id)
        )
        if dashboard_assigned_item_is_current(item, now):
            items.append(item)
    items.sort(key=lambda x: utc_sort_key(x['date_info'], empty="max"))
    groups = [g for g in group_dashboard_project_assignments(items, current_date) if g.get('type') == 'project_group']
    from app.services.projects.dashboard_cards import enrich_project_groups

    enrich_project_groups(groups, current_date, [a.id for a in aes_rows])
    groups.sort(key=card_sort_key)
    return groups, aes_rows


def dashboard_item_reporting_periods(item) -> list:
    """Period names for slicers (project groups expose all cycles)."""
    if item.get("type") == "project_group":
        periods = []
        for cycle in item.get("cycles") or []:
            aes = cycle.get("item_object")
            if aes and aes.assigned_form and aes.assigned_form.period_name:
                periods.append(aes.assigned_form.period_name)
        return periods
    if item.get("type") == "assigned":
        aes = item.get("item_object")
        if aes and aes.assigned_form and aes.assigned_form.period_name:
            return [aes.assigned_form.period_name]
    if item.get("period"):
        return [item["period"]]
    return []
