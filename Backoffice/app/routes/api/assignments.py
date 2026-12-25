# Backoffice/app/routes/api/assignments.py
"""
Assignment and Matrix API endpoints.
Part of the /api/v1 blueprint.
"""

from collections import defaultdict

from flask import request, current_app
from flask_login import login_required, current_user
import uuid
from sqlalchemy import literal, select

# Import the API blueprint from parent
from app.routes.api import api_bp
from app.utils.database.sql_utils import safe_ilike_pattern

# Import models
from app.models import AssignedForm, Country, FormData, FormItem
from app.models.assignments import AssignmentEntityStatus
from app.models.enums import AssignmentEntityStatusValue
from app.services.projects.service import assignment_display_status
from app.services.organization.authorization_service import AuthorizationService
from app.utils.auth.auth import api_capability, require_api_key
from app.services.security.api_key_permissions import SUBMISSIONS_READ
from app.utils.security.rate_limiting import api_rate_limit

# Import utility functions
from app.utils.api.api_helpers import json_response, api_error, get_json_safe
from app.utils.api.api_responses import require_json_keys
from app.services.security.api_authentication import (
    api_key_max_per_page,
    authenticate_api_request,
    get_api_key_data_scope,
    get_user_allowed_template_ids,
    redact_request_params,
    _get_user_allowed_country_ids,
)
from app.utils.api.api_pagination import session_row_cap, validate_pagination_params, wants_pagination
from app.utils.http.request_validation import enforce_csrf_json
from app import db
from app.services.assignments.access_service import apply_assignment_access


@api_bp.route('/assigned-forms', methods=['GET'])
@api_capability(SUBMISSIONS_READ, scope_aware=True)
@api_rate_limit()
def get_assigned_forms():
    """
    API endpoint to retrieve assigned form IDs and their associated country IDs.
    Authentication (one of):
      - Authorization: Bearer YOUR_API_KEY with ``submissions:read`` (paginated response;
        limited to the key's templates/countries when scoped)
      - HTTP Basic auth or session (user-scoped access, no pagination)
    Power BI: use Bearer in Web.Contents Headers and set data source credential to Anonymous so the header is not overridden.
    Query Parameters:
        - template_id: Filter by template ID
        - period_name: Filter by period name
        - page: Page number (default: 1, only used with API key auth)
        - per_page: Items per page (default: 20, capped by API_KEY_MAX_PER_PAGE, only used with API key auth)
    """
    try:
        # Authenticate request
        auth_result = authenticate_api_request()
        if hasattr(auth_result, 'status_code'):
            return auth_result
        elevated_access, auth_user, api_key_record = auth_result

        # Key-authenticated callers (scoped or not) always get a bounded, paginated response
        # (session callers may opt in with page/per_page; otherwise they get a row-capped list)
        should_paginate = elevated_access or api_key_record is not None or wants_pagination(request.args)

        # Validate pagination parameters
        if should_paginate:
            page, per_page = validate_pagination_params(request.args, max_per_page=api_key_max_per_page())
        else:
            page = 1
            per_page = None

        current_app.logger.debug("Entering assigned forms API endpoint")

        # Get filter parameters
        template_id = request.args.get('template_id', type=int)
        assignment_id = request.args.get('assignment_id', type=int)
        if assignment_id is None:
            # Legacy alias
            assignment_id = request.args.get('assigned_form_id', type=int)
        period_name = request.args.get('period_name', default='', type=str).strip()

        # Build base query (campaign rounds only — project cycles live under Projects)
        from app.services.assignments.access_service import campaign_only

        query = campaign_only(AssignedForm.query)

        key_scope = get_api_key_data_scope() if api_key_record is not None else None
        key_country_ids = None
        session_country_ids = None
        if key_scope is not None:
            if not key_scope['template_ids'] and not key_scope['country_ids']:
                query = query.filter(literal(False))
            if key_scope['template_ids']:
                query = query.filter(AssignedForm.template_id.in_(key_scope['template_ids']))
            if key_scope['country_ids']:
                key_country_ids = set(key_scope['country_ids'])
                query = query.filter(
                    AssignedForm.id.in_(
                        select(AssignmentEntityStatus.assigned_form_id).where(
                            AssignmentEntityStatus.entity_type == 'country',
                            AssignmentEntityStatus.entity_id.in_(key_country_ids),
                        )
                    )
                )

        # Apply RBAC filtering for user auth
        if not elevated_access and auth_user is not None:
            allowed_template_ids = get_user_allowed_template_ids(auth_user.id)
            if not allowed_template_ids:
                # User has no access to any templates
                if should_paginate:
                    return json_response({
                        'assigned_forms': [],
                        'total_items': 0,
                        'total_pages': 0,
                        'current_page': page,
                        'per_page': per_page,
                        'template_id_filter': template_id,
                        'assignment_id_filter': assignment_id,
                        'period_name_filter': period_name
                    })
                else:
                    return json_response({
                        'assigned_forms': [],
                        'total_items': 0,
                        'total_pages': None,
                        'current_page': None,
                        'per_page': None,
                        'template_id_filter': template_id,
                        'assignment_id_filter': assignment_id,
                        'period_name_filter': period_name
                    })
            query = query.filter(AssignedForm.template_id.in_(allowed_template_ids))
            query = apply_assignment_access(query, auth_user, AssignedForm.id)
            session_country_ids = _get_user_allowed_country_ids(auth_user)

        # Apply filters
        if assignment_id:
            query = query.filter(AssignedForm.id == assignment_id)
        if template_id:
            query = query.filter(AssignedForm.template_id == template_id)
        if period_name:
            query = query.filter(AssignedForm.period_name.ilike(safe_ilike_pattern(period_name)))

        # Order by assigned_at (newest first)
        query = query.order_by(AssignedForm.assigned_at.desc())

        if should_paginate:
            # API key auth: paginate
            paginated_forms = query.paginate(page=page, per_page=per_page, error_out=False)
            forms = paginated_forms.items
            total_items = paginated_forms.total
            total_pages = paginated_forms.pages
        else:
            # Session auth without paging params: bounded list (the real total stays in `total_items`)
            cap = session_row_cap()
            forms = query.limit(cap + 1).all()
            truncated = len(forms) > cap
            forms = forms[:cap]
            total_items = query.order_by(None).count() if truncated else len(forms)
            total_pages = None

        visible_country_ids = key_country_ids if key_country_ids is not None else session_country_ids
        form_ids = [assigned_form.id for assigned_form in forms]
        statuses_by_form = defaultdict(list)
        if form_ids:
            status_rows = (
                AssignmentEntityStatus.query.filter(
                    AssignmentEntityStatus.assigned_form_id.in_(form_ids),
                    AssignmentEntityStatus.entity_type == 'country',
                )
                .all()
            )
            country_ids = {row.entity_id for row in status_rows}
            countries_by_id = {}
            if country_ids:
                countries_by_id = {
                    country.id: country
                    for country in Country.query.filter(Country.id.in_(country_ids)).all()
                }
            for status in status_rows:
                statuses_by_form[status.assigned_form_id].append((status, countries_by_id.get(status.entity_id)))

        # Serialize assigned form data
        forms_data = []
        for assigned_form in forms:
            country_assignments = []
            for status, country in statuses_by_form.get(assigned_form.id, []):
                country_id = status.entity_id
                if visible_country_ids is not None and country_id not in visible_country_ids:
                    continue
                country_assignments.append({
                    'assignment_entity_status_id': status.id,
                    'country_id': country_id,
                    'iso3': country.iso3 if country else None,
                    'status': assignment_display_status(status),
                    'status_timestamp': status.status_timestamp.isoformat() if status.status_timestamp else None,
                    'due_date': status.due_date.isoformat() if status.due_date else None
                })

            # Sort by country_id for consistent ordering
            country_assignments.sort(key=lambda x: x['country_id'])

            # Get template information
            template = assigned_form.template
            version = template.published_version if template and template.published_version else (template.versions.order_by('created_at').first() if template else None)
            template_info = {
                'id': template.id if template else None,
                'name': template.name if template else None
            }

            forms_data.append({
                'id': assigned_form.id,
                'template_id': assigned_form.template_id,
                'template': template_info,
                'period_name': assigned_form.period_name,
                'assigned_at': assigned_form.assigned_at.isoformat() if assigned_form.assigned_at else None,
                'country_assignments': country_assignments,
                'countries_count': len(country_assignments)
            })

        current_app.logger.debug(f"Assigned forms API returning {len(forms_data)} items")

        if should_paginate:
            return json_response({
                'assigned_forms': forms_data,
                'total_items': total_items,
                'total_pages': total_pages,
                'current_page': page,
                'per_page': per_page,
                'template_id_filter': template_id,
                'assignment_id_filter': assignment_id,
                'period_name_filter': period_name
            })
        else:
            return json_response({
                'assigned_forms': forms_data,
                'total_items': total_items,
                'total_pages': None,
                'current_page': None,
                'per_page': None,
                'truncated': truncated,
                'template_id_filter': template_id,
                'assignment_id_filter': assignment_id,
                'period_name_filter': period_name
            })

    except Exception as e:
        error_id = str(uuid.uuid4())
        current_app.logger.error(
            f"API Error [ID: {error_id}] fetching assigned forms: {e}",
            exc_info=True,
            extra={'endpoint': '/assigned-forms', 'params': redact_request_params()}
        )
        return api_error("Could not fetch assigned forms", 500, error_id, None)


@api_bp.route('/matrix/auto-load-entities', methods=['POST'])
@login_required
def get_matrix_auto_load_entities():
    """
    API endpoint to fetch saved matrix data and extract entity IDs for auto-loading.

    Request body:
        {
            "source_template_id": int,
            "source_assignment_period": str,
            "source_form_item_id": int,
            "assignment_entity_status_id": int  # Current assignment context for access control
        }

    Returns:
        {
            "entities": [
                {"entity_id": int, "entity_type": str},
                ...
            ],
            "entity_type": str  # From _table field
        }
    """
    try:
        csrf_error = enforce_csrf_json()
        if csrf_error:
            return csrf_error

        data = get_json_safe()
        err = require_json_keys(data, [
            'source_template_id', 'source_assignment_period',
            'source_form_item_id', 'assignment_entity_status_id'
        ])
        if err:
            return err

        source_template_id = data.get('source_template_id')
        source_assignment_period = data.get('source_assignment_period')
        source_form_item_id = data.get('source_form_item_id')
        assignment_entity_status_id = data.get('assignment_entity_status_id')

        # Check access to current assignment
        from app.services import AssignmentService
        assignment_entity_status = AssignmentService.get_assignment_entity_status_by_id(assignment_entity_status_id)
        if not assignment_entity_status:
            return api_error('Assignment entity status not found', 404)

        if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
            return api_error('Access denied', 403)

        from app.utils.forms.form_authorization import assignment_allows_live_matrix_lookups
        if not assignment_allows_live_matrix_lookups(assignment_entity_status):
            return json_response({
                'entities': [],
                'entity_type': None,
                'reason': 'assignment_locked',
            })

        # Find the source assignment
        source_assigned_form = AssignmentService.get_assigned_forms_by_template(source_template_id).filter_by(
            period_name=source_assignment_period
        ).first()

        if not source_assigned_form:
            return json_response({
                'entities': [],
                'entity_type': None,
                'reason': 'no_source_assignment',
                'detail': f'No assignment found for template {source_template_id} and period "{source_assignment_period}". '
                          'Verify the variable\'s source assignment period exists and is spelled exactly as in the assignment.'
            })

        # Get the current assignment's entity to filter source data
        # Only load entities from source assignments that match the current assignment's entity
        current_entity_id = assignment_entity_status.entity_id
        current_entity_type = assignment_entity_status.entity_type

        # Filter source entity statuses to only include those matching the current assignment's entity
        matching_source_entity_statuses = [
            aes for aes in source_assigned_form.entity_statuses
            if aes.entity_id == current_entity_id and aes.entity_type == current_entity_type
        ]

        if not matching_source_entity_statuses:
            return json_response({
                'entities': [],
                'entity_type': None,
                'reason': 'no_matching_entity_in_source',
                'detail': f'This entity is not assigned in the source period "{source_assignment_period}". '
                          'Auto-load only uses data from the same entity in another assignment.'
            })

        # Get FormData entries for the source form item, but only from entity statuses
        # that match the current assignment's entity
        form_data_entries = FormData.query.filter(
            FormData.assignment_entity_status_id.in_(
                [aes.id for aes in matching_source_entity_statuses]
            ),
            FormData.form_item_id == source_form_item_id
        ).all()

        # Extract unique entity IDs from matrix data
        entity_set = set()
        entity_type = None  # Store most common entity type for backward compatibility

        source_assignment_entity_status_ids = [aes.id for aes in matching_source_entity_statuses]

        if not form_data_entries:
            return json_response({
                'entities': [],
                'entity_type': None,
                'reason': 'no_form_data',
                'detail': f'No saved data for the source matrix (field id {source_form_item_id}) in period '
                          f'"{source_assignment_period}" for this entity. Save the source matrix first.',
                'debug_info': {
                    'current_assignment_entity_status_id': assignment_entity_status_id,
                    'source_assignment_entity_status_ids_queried': source_assignment_entity_status_ids,
                    'source_template_id': source_template_id,
                    'source_assignment_period': source_assignment_period,
                    'source_form_item_id': source_form_item_id,
                }
            })

        # Get optional tick column filter from request
        require_tick_value_1 = data.get('require_tick_value_1', False)
        tick_column_names = data.get('tick_column_names', [])  # Optional list of tick column names to check

        # Track entities with their entity types and tick status
        # entity_id -> {entity_type: str, has_tick: bool}
        entity_info = {}

        for entry in form_data_entries:
            if not entry.disagg_data or not isinstance(entry.disagg_data, dict):
                continue

            # Get entity type from _table field for this entry
            entry_entity_type = entry.disagg_data.get('_table')
            if entry_entity_type:
                # Store entity type for backward compatibility (use most common or first)
                if not entity_type:
                    entity_type = entry_entity_type

            # Extract entity IDs from keys like "61_SP1", "62_SP2", etc.
            # Format: "{entity_id}_{column_name}"
            for key in entry.disagg_data.keys():
                if key == '_table':
                    continue

                # Extract entity ID (first part before underscore)
                if '_' in key:
                    entity_id_str = key.split('_')[0]
                    try:
                        entity_id = int(entity_id_str)

                        # Initialize entity tracking if not exists
                        if entity_id not in entity_info:
                            entity_info[entity_id] = {
                                'entity_type': entry_entity_type,  # Store entity type from this entry's _table
                                'has_tick': False
                            }

                        # Check if this is a tick column with value = 1 (if filtering enabled)
                        if require_tick_value_1 and tick_column_names:
                            column_name = '_'.join(key.split('_')[1:])  # Get column name (rest after first underscore)
                            if column_name in tick_column_names:
                                cell_value = entry.disagg_data.get(key)
                                # Use effective value (modified if present, else original) for variable-column format
                                if isinstance(cell_value, dict) and ('modified' in cell_value or 'original' in cell_value):
                                    cell_value = cell_value.get('modified') if cell_value.get('modified') is not None else cell_value.get('original')
                                # Check if value is 1 (ticked)
                                if cell_value == 1 or cell_value == '1' or cell_value is True:
                                    entity_info[entity_id]['has_tick'] = True
                        elif not require_tick_value_1:
                            # If filtering is disabled, mark entity as valid (will be added later)
                            entity_info[entity_id]['has_tick'] = True
                    except (ValueError, TypeError):
                        continue

        # If disagg_data had no _table, entity_type is None and we would add no entities.
        # Fallback: get entity type from the form item's matrix config (lookup_list_id).
        if entity_type is None and entity_info:
            form_item = FormItem.query.get(source_form_item_id)
            if form_item and form_item.config:
                mc = form_item.config.get('matrix_config') or form_item.config
                entity_type = mc.get('lookup_list_id') or getattr(form_item, 'lookup_list_id', None)
        if not entity_info:
            return json_response({
                'entities': [],
                'entity_type': None,
                'reason': 'no_entity_keys_in_data',
                'detail': 'Source matrix data has no row keys. Ensure the source field is a matrix with '
                          'entity rows and data has been saved.'
            })

        # Add entities to set based on filtering requirements
        for entity_id, info in entity_info.items():
            entity_type_for_entity = info['entity_type'] or entity_type  # Use entry-specific type or fallback to global

            if not require_tick_value_1:
                # No filtering: add all entities
                if entity_type_for_entity:
                    entity_set.add((entity_id, entity_type_for_entity))
            else:
                # Filtering enabled: only add entities with at least one ticked box
                if info['has_tick'] and entity_type_for_entity:
                    entity_set.add((entity_id, entity_type_for_entity))
                else:
                    pass  # Entity filtered out by tick column requirement

        # Convert to list of dicts
        entities = [{'entity_id': eid, 'entity_type': etype} for eid, etype in entity_set]

        response_payload = {
            'entities': entities,
            'entity_type': entity_type
        }
        if len(entities) == 0 and require_tick_value_1 and entity_info:
            response_payload['reason'] = 'all_filtered_by_tick'
            response_payload['detail'] = (
                f'No rows had a tick in the required columns ({tick_column_names}). '
                'Auto-load only includes rows where at least one of these tick columns is checked.'
            )
        return json_response(response_payload)

    except Exception as e:
        error_id = str(uuid.uuid4())
        current_app.logger.error(
            f"API Error [ID: {error_id}] fetching matrix auto-load entities: {e}",
            exc_info=True,
            extra={'endpoint': '/matrix/auto-load-entities', 'data': data if 'data' in locals() else None}
        )
        return api_error("Could not fetch matrix entities", 500, error_id, None)


def _resolve_auto_load_entities_inner(
    entity_id,
    entity_type,
    source_template_id,
    source_assignment_period,
    source_form_item_id,
    require_tick_value_1=False,
    tick_column_names=None,
    assignment_entity_status_id=None,
):
    """Core logic shared between the single and batch auto-load-entities endpoints.

    Assumes the caller has already verified access.
    Returns a plain dict that maps to the JSON response payload.
    """
    from app.services import AssignmentService

    tick_column_names = tick_column_names or []

    source_assigned_form = AssignmentService.get_assigned_forms_by_template(source_template_id).filter_by(
        period_name=source_assignment_period
    ).first()

    if not source_assigned_form:
        return {
            'entities': [],
            'entity_type': None,
            'reason': 'no_source_assignment',
            'detail': (
                f'No assignment found for template {source_template_id} and period '
                f'"{source_assignment_period}". Verify the variable\'s source assignment '
                'period exists and is spelled exactly as in the assignment.'
            ),
        }

    current_entity_id = entity_id
    current_entity_type = entity_type

    matching_source_entity_statuses = [
        aes for aes in source_assigned_form.entity_statuses
        if aes.entity_id == current_entity_id and aes.entity_type == current_entity_type
    ]

    if not matching_source_entity_statuses:
        return {
            'entities': [],
            'entity_type': None,
            'reason': 'no_matching_entity_in_source',
            'detail': (
                f'This entity is not assigned in the source period "{source_assignment_period}". '
                'Auto-load only uses data from the same entity in another assignment.'
            ),
        }

    form_data_entries = FormData.query.filter(
        FormData.assignment_entity_status_id.in_(
            [aes.id for aes in matching_source_entity_statuses]
        ),
        FormData.form_item_id == source_form_item_id
    ).all()

    source_assignment_entity_status_ids = [aes.id for aes in matching_source_entity_statuses]

    if not form_data_entries:
        return {
            'entities': [],
            'entity_type': None,
            'reason': 'no_form_data',
            'detail': (
                f'No saved data for the source matrix (field id {source_form_item_id}) in period '
                f'"{source_assignment_period}" for this entity. Save the source matrix first.'
            ),
            'debug_info': {
                'current_assignment_entity_status_id': assignment_entity_status_id,
                'source_assignment_entity_status_ids_queried': source_assignment_entity_status_ids,
                'source_template_id': source_template_id,
                'source_assignment_period': source_assignment_period,
                'source_form_item_id': source_form_item_id,
            },
        }

    entity_type = None
    entity_info = {}

    for entry in form_data_entries:
        if not entry.disagg_data or not isinstance(entry.disagg_data, dict):
            continue

        entry_entity_type = entry.disagg_data.get('_table')
        if entry_entity_type and not entity_type:
            entity_type = entry_entity_type

        for key in entry.disagg_data.keys():
            if key == '_table':
                continue
            if '_' in key:
                entity_id_str = key.split('_')[0]
                try:
                    entity_id = int(entity_id_str)
                    if entity_id not in entity_info:
                        entity_info[entity_id] = {'entity_type': entry_entity_type, 'has_tick': False}
                    if require_tick_value_1 and tick_column_names:
                        column_name = '_'.join(key.split('_')[1:])
                        if column_name in tick_column_names:
                            cell_value = entry.disagg_data.get(key)
                            if isinstance(cell_value, dict) and ('modified' in cell_value or 'original' in cell_value):
                                cell_value = cell_value.get('modified') if cell_value.get('modified') is not None else cell_value.get('original')
                            if cell_value == 1 or cell_value == '1' or cell_value is True:
                                entity_info[entity_id]['has_tick'] = True
                    elif not require_tick_value_1:
                        entity_info[entity_id]['has_tick'] = True
                except (ValueError, TypeError):
                    continue

    if entity_type is None and entity_info:
        form_item = FormItem.query.get(source_form_item_id)
        if form_item and form_item.config:
            mc = form_item.config.get('matrix_config') or form_item.config
            entity_type = mc.get('lookup_list_id') or getattr(form_item, 'lookup_list_id', None)

    if not entity_info:
        return {
            'entities': [],
            'entity_type': None,
            'reason': 'no_entity_keys_in_data',
            'detail': 'Source matrix data has no row keys. Ensure the source field is a matrix with entity rows and data has been saved.',
        }

    entity_set = set()
    for entity_id, info in entity_info.items():
        entity_type_for_entity = info['entity_type'] or entity_type
        if not require_tick_value_1:
            if entity_type_for_entity:
                entity_set.add((entity_id, entity_type_for_entity))
        else:
            if info['has_tick'] and entity_type_for_entity:
                entity_set.add((entity_id, entity_type_for_entity))

    entities = [{'entity_id': eid, 'entity_type': etype} for eid, etype in entity_set]

    payload = {'entities': entities, 'entity_type': entity_type}
    if len(entities) == 0 and require_tick_value_1 and entity_info:
        payload['reason'] = 'all_filtered_by_tick'
        payload['detail'] = (
            f'No rows had a tick in the required columns ({tick_column_names}). '
            'Auto-load only includes rows where at least one of these tick columns is checked.'
        )
    return payload


_OWN_ROWS_LOCKED_STATUSES = frozenset({
    AssignmentEntityStatusValue.submitted.value,
    AssignmentEntityStatusValue.approved.value,
    AssignmentEntityStatusValue.cancelled.value,
})


def _own_matrix_rows_spec(matrix_config):
    """``(template_id, form_item_id, period)`` from ``include_own_matrix_rows``, or None when off."""
    if not isinstance(matrix_config, dict):
        return None
    raw = matrix_config.get('include_own_matrix_rows')
    if not isinstance(raw, dict) or raw.get('enabled') is not True:
        return None
    try:
        template_id = int(raw.get('source_template_id'))
        item_id = int(raw.get('source_form_item_id'))
    except (TypeError, ValueError):
        return None
    period = str(raw.get('source_assignment_period') or '').strip()
    if not period:
        return None
    return template_id, item_id, period


def _resolve_own_matrix_row_entities(assignment_entity_status, matrix_config):
    """Rows this entity saved on the matrix named by ``include_own_matrix_rows``.

    Only widens the row list; cell values still come from the column lookups.
    Submitted, approved and cancelled assignments get no extra rows, so a locked
    form keeps showing what was saved. Period sentinels resolve against the
    assignment the same way template variables do.
    """
    spec = _own_matrix_rows_spec(matrix_config)
    if spec is None:
        return {'entities': [], 'entity_type': None, 'reason': 'disabled'}
    status = getattr(assignment_entity_status, 'status', None)
    status = getattr(status, 'value', status)
    if status in _OWN_ROWS_LOCKED_STATUSES:
        return {'entities': [], 'entity_type': None, 'reason': 'assignment_locked'}

    template_id, item_id, period = spec
    if period.startswith('__'):
        from app.services.forms.variable_resolution_service import VariableResolutionService

        resolved = VariableResolutionService._resolve_effective_period(
            period, template_id, assignment_entity_status
        )
        if not resolved:
            return {
                'entities': [],
                'entity_type': None,
                'reason': 'period_unresolved',
                'detail': f'Could not resolve period "{period}" on template {template_id} for this assignment.',
            }
        period = resolved

    return _resolve_auto_load_entities_inner(
        assignment_entity_status.entity_id,
        assignment_entity_status.entity_type,
        template_id,
        period,
        item_id,
        require_tick_value_1=False,
        assignment_entity_status_id=getattr(assignment_entity_status, 'id', None),
    )


@api_bp.route('/matrix/own-rows', methods=['POST'])
@login_required
def get_matrix_own_rows():
    """Rows to add to a matrix from its ``include_own_matrix_rows`` setting.

    Request body: ``form_item_id`` plus either ``assignment_entity_status_id`` or, for
    template preview (admins only), ``preview_entity_id`` + ``preview_entity_type`` and an
    optional ``preview_period_name``. The source matrix and period are read from the saved
    item config, never from the request.

    Response matches ``/matrix/auto-load-entities``: ``entities``, ``entity_type`` and a
    ``reason`` when no rows are returned.
    """
    try:
        csrf_error = enforce_csrf_json()
        if csrf_error:
            return csrf_error

        data = get_json_safe()
        try:
            form_item_id = int(data.get('form_item_id'))
        except (TypeError, ValueError):
            return api_error('form_item_id must be an integer', 400)
        form_item = db.session.get(FormItem, form_item_id)
        if form_item is None or form_item.item_type != 'matrix':
            return api_error('Matrix not found', 404)

        aes_id = data.get('assignment_entity_status_id')
        if aes_id:
            from app.services import AssignmentService

            assignment_entity_status = AssignmentService.get_assignment_entity_status_by_id(aes_id)
            if not assignment_entity_status:
                return api_error('Assignment entity status not found', 404)
            if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
                return api_error('Access denied', 403)
            assigned_form = getattr(assignment_entity_status, 'assigned_form', None)
            if assigned_form is None or assigned_form.template_id != form_item.template_id:
                return api_error('Matrix does not belong to this assignment', 400)
        elif data.get('preview_entity_id') and data.get('preview_entity_type'):
            if not AuthorizationService.is_admin(current_user):
                return api_error('Admin access required for preview mode', 403)
            from app.routes.api.variables import _PreviewEntityStatus

            try:
                assignment_entity_status = _PreviewEntityStatus(
                    entity_id=data.get('preview_entity_id'),
                    entity_type=data.get('preview_entity_type'),
                    period_name=data.get('preview_period_name') or '',
                )
            except (TypeError, ValueError):
                return api_error('preview_entity_id must be an integer', 400)
        else:
            return api_error(
                'Provide assignment_entity_status_id or preview_entity_id + preview_entity_type', 400
            )

        config = form_item.config if isinstance(form_item.config, dict) else {}
        matrix_config = config.get('matrix_config') if isinstance(config.get('matrix_config'), dict) else config
        return json_response(_resolve_own_matrix_row_entities(assignment_entity_status, matrix_config))

    except Exception as e:
        error_id = str(uuid.uuid4())
        current_app.logger.error(
            'API Error [ID: %s] matrix own-rows: %s', error_id, e, exc_info=True
        )
        return api_error('Could not fetch matrix rows', 500, error_id, None)


@api_bp.route('/matrix/auto-load-entities/batch', methods=['POST'])
@login_required
def get_matrix_auto_load_entities_batch():
    """Batch version of /matrix/auto-load-entities.

    Accepts a list of sub-requests and returns a list of results in the same
    order.  The access check and AES lookup run **once** (all sub-requests must
    share the same ``assignment_entity_status_id``), cutting 6 round-trips down
    to 1 when a matrix page loads with multiple variable columns.

    Request body::

        {
            "requests": [
                {
                    "source_template_id": int,
                    "source_assignment_period": str,
                    "source_form_item_id": int,
                    "assignment_entity_status_id": int,
                    "require_tick_value_1": bool,   (optional)
                    "tick_column_names": [str, ...]  (optional)
                },
                ...
            ]
        }

    Response::

        {
            "results": [
                {"entities": [...], "entity_type": "...", "reason": null},
                ...
            ]
        }
    """
    try:
        csrf_error = enforce_csrf_json()
        if csrf_error:
            return csrf_error

        data = get_json_safe()
        requests_list = data.get('requests')
        if not requests_list or not isinstance(requests_list, list):
            return api_error('requests must be a non-empty list', 400)

        if len(requests_list) > 50:
            return api_error('requests list too long (max 50)', 400)

        # All sub-requests must share the same entity context so the access check
        # and entity lookup happen exactly once.  Accepts either:
        #   • assignment_entity_status_id  (normal assignment mode)
        #   • preview_entity_id + preview_entity_type  (template preview, admin only)
        first_req = requests_list[0]
        first_aes_id = first_req.get('assignment_entity_status_id')
        preview_entity_id = first_req.get('preview_entity_id')
        preview_entity_type = first_req.get('preview_entity_type')

        if first_aes_id:
            try:
                first_aes_id = int(first_aes_id)
            except (TypeError, ValueError):
                return api_error('assignment_entity_status_id must be an integer', 400)
            from app.services import AssignmentService
            assignment_entity_status = AssignmentService.get_assignment_entity_status_by_id(first_aes_id)
            if not assignment_entity_status:
                return api_error('Assignment entity status not found', 404)
            if not AuthorizationService.can_access_assignment(assignment_entity_status, current_user):
                return api_error('Access denied', 403)
            from app.utils.forms.form_authorization import assignment_allows_live_matrix_lookups
            if not assignment_allows_live_matrix_lookups(assignment_entity_status):
                locked = {
                    'entities': [],
                    'entity_type': None,
                    'reason': 'assignment_locked',
                }
                return json_response({'results': [locked for _ in requests_list]})
            resolved_entity_id = assignment_entity_status.entity_id
            resolved_entity_type = assignment_entity_status.entity_type
        elif preview_entity_id and preview_entity_type:
            if not AuthorizationService.is_admin(current_user):
                return api_error('Admin access required for preview mode', 403)
            try:
                resolved_entity_id = int(preview_entity_id)
            except (TypeError, ValueError):
                return api_error('preview_entity_id must be an integer', 400)
            resolved_entity_type = str(preview_entity_type)
        else:
            return api_error(
                'Provide assignment_entity_status_id or preview_entity_id + preview_entity_type', 400
            )

        results = []
        for req in requests_list:
            try:
                source_template_id = req.get('source_template_id')
                source_assignment_period = req.get('source_assignment_period')
                source_form_item_id = req.get('source_form_item_id')
                if not all([source_template_id, source_assignment_period, source_form_item_id]):
                    results.append({'entities': [], 'entity_type': None, 'reason': 'missing_required_fields'})
                    continue

                result = _resolve_auto_load_entities_inner(
                    entity_id=resolved_entity_id,
                    entity_type=resolved_entity_type,
                    source_template_id=source_template_id,
                    source_assignment_period=source_assignment_period,
                    source_form_item_id=source_form_item_id,
                    require_tick_value_1=bool(req.get('require_tick_value_1', False)),
                    tick_column_names=req.get('tick_column_names') or [],
                    assignment_entity_status_id=first_aes_id,
                )
                results.append(result)
            except Exception as sub_exc:
                error_id = str(uuid.uuid4())
                current_app.logger.error(
                    'batch auto-load sub-request error [%s]: %s', error_id, sub_exc, exc_info=True
                )
                results.append({'entities': [], 'entity_type': None, 'reason': 'error', 'error_id': error_id})

        return json_response({'results': results})

    except Exception as e:
        error_id = str(uuid.uuid4())
        current_app.logger.error(
            'API Error [ID: %s] batch auto-load-entities: %s', error_id, e, exc_info=True
        )
        return api_error('Could not fetch matrix entities', 500, error_id, None)
