# ========== API Pagination Utilities ==========
"""
Pagination and query building functions for API routes.
Extracted from routes/api.py for better organization and reusability.
"""

from datetime import datetime
from flask import request, current_app
from sqlalchemy import desc, asc, literal, func, select
from app import db
from app.models import FormData, PublicSubmission
from app.utils.api.api_helpers import MAX_PER_PAGE, DEFAULT_PER_PAGE, DEFAULT_PAGE

# SQL Server allows at most 2100 bound parameters per query; keep IN batches below that.
SQL_IN_BATCH_SIZE = 2000

# Safety cap for the user-auth (unpaginated) path.  If a session-authenticated
# caller does not provide explicit pagination, we return at most this many rows to
# avoid runaway memory usage.  API-key callers are unaffected (they always paginate).
MAX_USER_AUTH_ROWS = 50_000

# Session (browser) callers of the list endpoints that do not ask for a page get this many rows at most;
# `total_items` stays the real count and the response carries `truncated: true` when rows were cut.
SESSION_UNPAGINATED_MAX_ROWS = 1000


def wants_pagination(request_args) -> bool:
    """True when the caller explicitly sent `page` or `per_page` (session callers may opt in)."""
    return 'page' in request_args or 'per_page' in request_args


def session_row_cap() -> int:
    """Row ceiling for the unpaginated session path (config `API_SESSION_MAX_ROWS`, never above `MAX_USER_AUTH_ROWS`)."""
    try:
        configured = int(current_app.config.get('API_SESSION_MAX_ROWS') or SESSION_UNPAGINATED_MAX_ROWS)
    except (TypeError, ValueError):
        configured = SESSION_UNPAGINATED_MAX_ROWS
    return max(1, min(configured, MAX_USER_AUTH_ROWS))


def query_filter_in_batches(base_query, column, ids, batch_size=SQL_IN_BATCH_SIZE):
    """Run base_query.filter(column.in_(batch)) in chunks to avoid DB parameter limits."""
    if not ids:
        return []
    unique_ids = list(dict.fromkeys(ids))
    rows = []
    for offset in range(0, len(unique_ids), batch_size):
        batch = unique_ids[offset:offset + batch_size]
        rows.extend(base_query.filter(column.in_(batch)).all())
    return rows


def validate_pagination_params(request_args, default_per_page=None, max_per_page=None):
    """
    Validate and sanitize pagination parameters.

    SECURITY: Prevents DoS attacks via large pagination requests.
    Ensures page >= 1 and per_page is within reasonable limits.

    :param request_args: Flask request.args or similar dict-like object
    :param default_per_page: Override default per_page (default: DEFAULT_PER_PAGE)
    :param max_per_page: Override max per_page cap (default: MAX_PER_PAGE). Use 100 for admin UI.
    """
    _default = default_per_page if default_per_page is not None else DEFAULT_PER_PAGE
    _max = max_per_page if max_per_page is not None else MAX_PER_PAGE
    try:
        page = request_args.get('page', DEFAULT_PAGE, type=int)
        if page is None or page < 1:
            page = DEFAULT_PAGE
        page = max(1, int(page))
    except (ValueError, TypeError):
        page = DEFAULT_PAGE

    try:
        per_page = request_args.get('per_page', _default, type=int)
        if per_page is None or per_page < 1:
            per_page = _default
        per_page = min(max(1, int(per_page)), _max)
    except (ValueError, TypeError):
        per_page = _default

    return page, per_page


def parse_date_range(request_args):
    """
    Parse and validate date range parameters.

    SECURITY: Validates date formats to prevent injection and malformed requests.
    Returns None for invalid dates instead of raising exceptions.
    """
    date_from = None
    date_to = None

    date_from_str = request_args.get('date_from', type=str)
    date_to_str = request_args.get('date_to', type=str)

    # Validate string length to prevent DoS
    MAX_DATE_STRING_LENGTH = 50

    if date_from_str:
        # Sanitize input length
        if len(date_from_str) > MAX_DATE_STRING_LENGTH:
            current_app.logger.warning(f"date_from parameter too long: {len(date_from_str)} chars")
            date_from = None
        else:
            try:
                # Support ISO format: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS
                if 'T' in date_from_str:
                    date_from = datetime.fromisoformat(date_from_str.replace('Z', '+00:00'))
                else:
                    date_from = datetime.strptime(date_from_str, '%Y-%m-%d')
                    # Set to start of day
                    date_from = date_from.replace(hour=0, minute=0, second=0, microsecond=0)
            except (ValueError, TypeError) as e:
                current_app.logger.warning(f"Invalid date_from format: {date_from_str}, error: {e}")
                date_from = None

    if date_to_str:
        # Sanitize input length
        if len(date_to_str) > MAX_DATE_STRING_LENGTH:
            current_app.logger.warning(f"date_to parameter too long: {len(date_to_str)} chars")
            date_to = None
        else:
            try:
                # Support ISO format: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS
                if 'T' in date_to_str:
                    date_to = datetime.fromisoformat(date_to_str.replace('Z', '+00:00'))
                else:
                    date_to = datetime.strptime(date_to_str, '%Y-%m-%d')
                    # Set to end of day
                    date_to = date_to.replace(hour=23, minute=59, second=59, microsecond=999999)
            except (ValueError, TypeError) as e:
                current_app.logger.warning(f"Invalid date_to format: {date_to_str}, error: {e}")
                date_to = None

    # Validate date range makes sense
    if date_from and date_to and date_from > date_to:
        current_app.logger.warning(f"Invalid date range: date_from ({date_from}) > date_to ({date_to})")
        return None, None

    return date_from, date_to


def get_sort_params(request_args, default_sort='submitted_at', default_order='desc'):
    """
    Parse and validate sort parameters.

    Args:
        request_args: Request arguments
        default_sort: Default sort field
        default_order: Default sort order ('asc' or 'desc')

    Returns:
        tuple: (sort_field: str, sort_order: str, sort_column: SQLAlchemy column or None)
    """
    sort_field = request_args.get('sort', default_sort, type=str).strip().lower()
    sort_order = request_args.get('order', default_order, type=str).strip().lower()

    # Validate sort order
    if sort_order not in ['asc', 'desc']:
        sort_order = default_order

    # Map sort fields to SQLAlchemy columns
    # Note: These will be applied in the query building functions
    valid_sort_fields = {
        'submitted_at': 'submitted_at',
        'template_id': 'template_id',
        'country_id': 'country_id',
        'period_name': 'period_name',
        'created_at': 'created_at',
        'updated_at': 'updated_at',
    }

    if sort_field not in valid_sort_fields:
        sort_field = default_sort

    return sort_field, sort_order, valid_sort_fields.get(sort_field)


def validate_data_endpoint_params(request_args, max_per_page=None):
    """
    Validate and sanitize query parameters for data endpoints.

    SECURITY: Validates all input parameters to prevent injection and DoS attacks.

    ``max_per_page`` overrides the global ``MAX_PER_PAGE`` for this call. GET /api/v1/data
    uses a higher ceiling when the request is scoped to a template or assignment.
    """
    page_cap = MAX_PER_PAGE if max_per_page is None else max(1, int(max_per_page))
    # Validate pagination with error handling
    try:
        page = request_args.get('page', 1, type=int)
        if page is None or page < 1:
            page = 1
        page = max(1, int(page))
    except (ValueError, TypeError):
        page = 1

    try:
        per_page = request_args.get('per_page', 20, type=int)
        if per_page is None or per_page < 1:
            per_page = 20
        per_page = min(max(1, int(per_page)), page_cap)
    except (ValueError, TypeError):
        per_page = 20

    # Validate include_full_info parameter (default False for performance with large datasets)
    full_info_param = request_args.get('include_full_info', default=None, type=str)
    include_full_info = False
    if full_info_param is not None:
        full_info_str = str(full_info_param).strip().lower()
        include_full_info = full_info_str in ['1', 'true', 'yes', 'y']

    return {
        'page': page,
        'per_page': per_page,
        'include_full_info': include_full_info
    }


def build_pagination_queries(assigned_form_data_query, public_form_data_query, submission_type=None):
    """Build lightweight pagination queries for UNION.

    Args:
        assigned_form_data_query: Query for assigned form data
        public_form_data_query: Query for public form data
        submission_type: Filter by submission type ('assigned', 'public', or None for both)

    Returns:
        tuple: (assigned_ids_q, public_ids_q) - Queries for pagination, may be None
    """
    assigned_ids_q = None
    public_ids_q = None

    # If submission_type is None, include both types (default behavior)
    if submission_type is None or submission_type != 'public':
        assigned_ids_q = assigned_form_data_query.with_entities(
            FormData.id.label('id'),
            FormData.submitted_at.label('submitted_at'),
            literal('assigned').label('submission_type')
        )

    if submission_type is None or submission_type != 'assigned':
        public_ids_q = public_form_data_query.with_entities(
            FormData.id.label('id'),
            PublicSubmission.submitted_at.label('submitted_at'),
            literal('public').label('submission_type')
        )

    return assigned_ids_q, public_ids_q


def get_paginated_data_ids(assigned_ids_q, public_ids_q, page, per_page, paginate=True, sort_field='submitted_at', sort_order='desc', max_rows=None):
    """Get paginated data IDs from UNION queries.

    Args:
        assigned_ids_q: Query for assigned submission IDs
        public_ids_q: Query for public submission IDs
        page: Page number (only used if paginate=True)
        per_page: Items per page (only used if paginate=True)
        paginate: If False, returns all rows without pagination
        sort_field: Field to sort by (default: 'submitted_at')
        sort_order: Sort order 'asc' or 'desc' (default: 'desc')

    Returns:
        tuple: (page_rows, total_items)
    """
    # Compute total count in a single query via UNION ALL subquery.
    # This replaces two separate COUNT queries with one round-trip:
    #   SELECT COUNT(*) FROM (assigned_q UNION ALL public_q) AS _count_subq
    _count_branches = [q for q in (assigned_ids_q, public_ids_q) if q is not None]
    if not _count_branches:
        total_items = 0
    elif len(_count_branches) == 1:
        total_items = _count_branches[0].order_by(None).count()
    else:
        _union_sq = _count_branches[0].union_all(_count_branches[1]).subquery()
        total_items = db.session.execute(
            select(func.count()).select_from(_union_sq)
        ).scalar() or 0

    # Determine sort column and order
    # For UNION queries, we can only sort by fields that exist in both queries
    # Default to submitted_at which is always available
    if sort_field == 'submitted_at':
        sort_column = 'submitted_at'
    else:
        # For other fields, we'd need to join, so default to submitted_at
        sort_column = 'submitted_at'
        current_app.logger.debug(f"Sort field '{sort_field}' not available in UNION, defaulting to submitted_at")

    order_func = desc if sort_order == 'desc' else asc

    if not paginate:
        # Return rows without explicit pagination, but apply max_rows as a safety cap.
        # When max_rows is set (user-auth path) we limit the query to avoid runaway
        # memory usage on large datasets.  API-key callers always use paginate=True.
        row_limit = max_rows  # may be None → no limit

        if assigned_ids_q is not None and public_ids_q is not None:
            combined = assigned_ids_q.union_all(public_ids_q).subquery()
            q = (
                db.session.query(
                    combined.c.id, combined.c.submitted_at, combined.c.submission_type
                )
                .order_by(order_func(getattr(combined.c, sort_column)))
            )
            page_rows = q.limit(row_limit).all() if row_limit else q.all()
        else:
            only_q = assigned_ids_q or public_ids_q
            if only_q is None:
                page_rows = []
            else:
                subq = only_q.subquery()
                q = (
                    db.session.query(subq.c.id, subq.c.submitted_at, subq.c.submission_type)
                    .order_by(order_func(getattr(subq.c, sort_column)))
                )
                page_rows = q.limit(row_limit).all() if row_limit else q.all()
        return page_rows, total_items

    # Build combined ordered page of ids
    offset = (page - 1) * per_page

    if assigned_ids_q is not None and public_ids_q is not None:
        combined = assigned_ids_q.union_all(public_ids_q).subquery()
        page_rows = (
            db.session.query(
                combined.c.id, combined.c.submitted_at, combined.c.submission_type
            )
            .order_by(order_func(getattr(combined.c, sort_column)))
            .offset(offset)
            .limit(per_page)
            .all()
        )
    else:
        only_q = assigned_ids_q or public_ids_q
        if only_q is None:
            page_rows = []
        else:
            subq = only_q.subquery()
            page_rows = (
                db.session.query(subq.c.id, subq.c.submitted_at, subq.c.submission_type)
                .order_by(order_func(getattr(subq.c, sort_column)))
                .offset(offset)
                .limit(per_page)
                .all()
            )

    return page_rows, total_items


def fetch_paginated_rows(assigned_form_data_query, public_form_data_query, page_rows):
    """Fetch full ORM objects for paginated IDs.

    Note: This function assumes eager loading is already applied to the queries
    (e.g., via query_form_data with preload=True). Adding additional eager loading
    here would cause loader strategy conflicts.
    """
    assigned_ids = [r.id for r in page_rows if r.submission_type == 'assigned']
    public_ids = [r.id for r in page_rows if r.submission_type == 'public']

    assigned_rows = []
    public_rows = []
    if assigned_ids:
        # Query already has eager loading from query_form_data; batch IDs for SQL Server limits.
        assigned_rows = query_filter_in_batches(
            assigned_form_data_query, FormData.id, assigned_ids
        )
    if public_ids:
        public_rows = query_filter_in_batches(
            public_form_data_query, FormData.id, public_ids
        )

    assigned_map = {row.id: row for row in assigned_rows}
    public_map = {row.id: row for row in public_rows}

    return assigned_map, public_map


def build_paginated_response(paginated_data, total_items, page, per_page):
    """Build standardized paginated response format.

    Args:
        paginated_data: List of serialized data items
        total_items: Total number of items across all pages
        page: Current page number
        per_page: Items per page

    Returns:
        dict: Paginated response with data, total_items, total_pages, current_page, per_page
    """
    return {
        'data': paginated_data,
        'total_items': total_items,
        'total_pages': (total_items + per_page - 1) // per_page if per_page else 1,
        'current_page': page,
        'per_page': per_page
    }
