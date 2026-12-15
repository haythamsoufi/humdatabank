from flask import Blueprint, request, current_app, render_template
from flask_login import login_required
import base64
import contextvars
import requests
import logging
import json
from contextlib import contextmanager
from app.plugins.template_utils import render_plugin_template
from app.plugins.plugin_utils import (
    BasePluginRoutes,
    audit_plugin_settings_change,
    load_plugin_config,
    plugin_route_wrapper,
    plugin_admin_route_wrapper,
    measure_performance,
    cache_plugin_result,
    clear_plugin_cache,
)
from app.utils.api.api_helpers import get_json_safe
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_bad_request, json_error, json_ok, json_server_error

from pathlib import Path
from typing import Optional

from .appeal_group import CACHE_SOURCE, format_operation_label
from .data_store import get_data_store, trigger_background_refresh
from .end_date_overrides import (
    apply_end_date_overrides,
    delete_override,
    list_overrides_with_source,
    source_end_dates_from_cache,
    upsert_override,
)

plugin_config = load_plugin_config(Path(__file__).parent, "emergency_operations")


def _appeals_feed_url() -> str:
    from .appeal_group import url_for_feed

    api = plugin_config.get_all_config().get('api') or {}
    return url_for_feed(api.get('feed'))

# Constants
MAX_LIMIT = 1000
CACHE_TTL_SECONDS = 300  # 5 minutes; clear_plugin_cache() is called on config changes

# Tracker pages ask for every country. Reuse one catalogue load for that request.
_DIRECT_CACHE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "emops_direct_cache",
    default=None,
)


@contextmanager
def reuse_emergency_operations_catalogue():
    """Load the appeals file once, then serve repeated country lookups from memory."""
    token = _DIRECT_CACHE.set({})
    try:
        yield
    finally:
        _DIRECT_CACHE.reset(token)


def _format_api_error(exc):
    """Convert API fetch exceptions to user-friendly messages."""
    import requests as req
    if isinstance(exc, req.exceptions.HTTPError):
        if exc.response is not None:
            code = exc.response.status_code
            if code == 404:
                return 'API endpoint not found (404). Check the GO API base URL in plugin settings.'
            if code >= 500:
                return f'API server error ({code}). Please try again later.'
            if code == 401:
                return 'API authentication required (401).'
            if code == 403:
                return 'API access forbidden (403).'
        return 'API request failed. Check the GO API base URL in plugin settings.'
    if isinstance(exc, req.exceptions.Timeout):
        return 'Request timed out. The API may be slow or unreachable.'
    if isinstance(exc, req.exceptions.ConnectionError):
        return 'Could not connect to the API. Check the URL and network.'
    return str(exc) if exc else 'Unknown API error'


def _cache_matches_feed(cached, url: str) -> bool:
    """Old GO appeal caches must not be served once the feed is appealgroupchild."""
    if not cached:
        return False
    if "appealgroupchild" in (url or ""):
        return cached.get("source") == CACHE_SOURCE
    return True


def _fetch_live_results(url: str, fetch_params: dict, timeout: int):
    if "appealgroupchild" in (url or ""):
        from .appeal_group import fetch_appeal_group_records
        return fetch_appeal_group_records(url, timeout=timeout)
    response = requests.get(url, params=fetch_params, timeout=timeout)
    response.raise_for_status()
    try:
        payload = response.json() or {}
    except Exception as exc:
        raise ValueError(f"Invalid JSON from appeals API: {exc}") from exc
    return payload.get("results") or []


def _load_appeal_results(store, *, use_file_cache: bool, timeout: int, fetch_params: dict):
    """Return (results, from_cache). Refetch when the on-disk cache is from the legacy feed."""
    url = _appeals_feed_url()
    cached = store.load_cached() if use_file_cache else None
    if _cache_matches_feed(cached, url):
        return cached.get("results") or [], True
    results = _fetch_live_results(url, fetch_params, timeout)
    if use_file_cache:
        source = CACHE_SOURCE if "appealgroupchild" in url else None
        store.save(results, fetch_params, source=source)
    return results, False


def _decode_query_b64_params():
    """Decode optional query_b64 GET param (WAF-safe wrapper for dates/filters JSON)."""
    query_b64 = request.args.get('query_b64')
    if not query_b64:
        return {}
    try:
        padded = query_b64 + '=' * (-len(query_b64) % 4)
        decoded = base64.b64decode(padded.encode('ascii')).decode('utf-8')
        if not decoded:
            return {}
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def _emops_query_arg(name, default=None, aliases=None):
    """Read EmOps GET param from plain query string, else from query_b64."""
    keys = aliases or [name]
    for key in keys:
        val = request.args.get(key)
        if val is not None and str(val).strip() != '':
            return val
    b64_params = _decode_query_b64_params()
    for key in keys:
        val = b64_params.get(key)
        if val is not None and str(val).strip() != '':
            return val
    return default


def _emops_filters_from_request():
    """Parse EmOps row filters from filters query param or query_b64."""
    filters_json = request.args.get('filters')
    if filters_json:
        try:
            parsed = json.loads(filters_json)
            return parsed if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []

    b64_filters = _decode_query_b64_params().get('filters')
    if isinstance(b64_filters, list):
        return b64_filters
    return []


def _index_by_country_iso(results):
    """Map each 2/3-letter ISO to its operations, in catalogue order."""
    index = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        isos = set()
        country = item.get('country')
        if isinstance(country, dict):
            isos.add((country.get('iso') or '').upper())
            isos.add((country.get('iso3') or '').upper())
        countries = item.get('countries')
        if isinstance(countries, list):
            for c in countries:
                if isinstance(c, dict):
                    isos.add((c.get('iso') or '').upper())
                    isos.add((c.get('iso3') or '').upper())
        isos.discard('')
        for iso in isos:
            index.setdefault(iso, []).append(item)
    return index


def _filter_by_country_iso(results, iso):
    """
    Filter operations by country ISO code (2 or 3 letter).

    Args:
        results: List of operation dictionaries from GO API
        iso: ISO code (2 or 3 letter) to filter by, already uppercased

    Returns:
        Filtered list of operations matching the ISO code
    """
    if not iso:
        return results

    iso = iso.upper()
    filtered = []

    for idx, item in enumerate(results):
        try:
            matched = False
            country = item.get('country')
            if isinstance(country, dict):
                iso2 = (country.get('iso') or '').upper()
                iso3 = (country.get('iso3') or '').upper()
                if iso2 == iso or iso3 == iso:
                    matched = True

            if not matched:
                countries = item.get('countries')
                if isinstance(countries, list):
                    for c in countries:
                        if not isinstance(c, dict):
                            continue
                        ciso2 = (c.get('iso') or '').upper()
                        ciso3 = (c.get('iso3') or '').upper()
                        if ciso2 == iso or ciso3 == iso:
                            matched = True
                            break

            if matched:
                filtered.append(item)
        except Exception as parse_err:
            current_app.logger.debug("Skipping item idx=%s due to parse error: %s", idx, parse_err)
            continue

    return filtered


def _validate_query_params(limit_str, end_date_str, max_limit=MAX_LIMIT):
    """
    Validate and sanitize query parameters.

    Args:
        limit_str: Limit parameter as string
        end_date_str: End date parameter as string (YYYY-MM-DD format)
        max_limit: Maximum allowed limit value

    Returns:
        Tuple of (validated_limit, validated_end_date) or (None, None) if invalid
    """
    from datetime import datetime

    # Validate limit
    try:
        limit = int(limit_str)
        if limit < 1 or limit > max_limit:
            current_app.logger.warning("Invalid limit value: %s, must be between 1 and %s", limit, max_limit)
            return None, None
    except (ValueError, TypeError):
        current_app.logger.warning("Invalid limit format: %s", limit_str)
        return None, None

    # Validate date format (YYYY-MM-DD)
    if end_date_str:
        try:
            datetime.strptime(end_date_str, '%Y-%m-%d')
        except (ValueError, TypeError):
            current_app.logger.warning("Invalid date format: %s, expected YYYY-MM-DD", end_date_str)
            return None, None

    return limit, end_date_str


def create_blueprint():
    import os
    template_folder = os.path.join(os.path.dirname(__file__), 'templates')
    # Use a unique blueprint name to avoid collisions
    bp = Blueprint('emergency_operations_plugin', __name__, url_prefix='/admin/plugins/emergency_operations', template_folder=template_folder)

    @bp.route('/settings')
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def emergency_operations_settings():
        """Settings page with the hardcoded appeal-feed choices."""
        from app.plugins.plugin_utils import settings_plugin_info
        from .appeal_group import APPEAL_FEEDS

        return render_plugin_template(
            'emergency_operations',
            'settings.html',
            plugin_info=settings_plugin_info('emergency_operations'),
            appeal_feeds=APPEAL_FEEDS,
        )

    # Use the base plugin routes utility
    plugin_routes = BasePluginRoutes('emergency_operations', 'Emergency Operations Plugin', plugin_config)
    plugin_routes.create_standard_routes(bp, render_plugin_template)

    # Custom route for section mapping (override default)
    @bp.route('/api/config/<section>', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def update_config_section_custom(section):
        """Update specific configuration section with section mapping."""
        from app.plugins.plugin_utils import _plugin_config_payload

        payload = _plugin_config_payload()
        mapping = {
            'api': 'api',
            'query': 'query_defaults',
            'display': 'display_defaults',
            'caching': 'caching',
        }
        target = mapping.get(section)
        if not target:
            return json_bad_request(f'Unknown section {section}', success=False)

        before_config = plugin_config.get_all_config()
        success = plugin_config.update_section(target, payload)
        if not success:
            return json_server_error('Failed to save configuration', success=False)
        audit_plugin_settings_change(
            'emergency_operations', before_config, plugin_config.get_all_config(), source=f'/api/config/{section}'
        )

        # Clear plugin cache after settings change
        cleared_count = clear_plugin_cache('emergency_operations')
        current_app.logger.info("Emergency Operations: Cleared %s cached entries after settings update", cleared_count)

        return json_ok(success=True, cache_cleared=cleared_count)

    @bp.route('/api/cache/clear', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def clear_cache():
        """Clear plugin cache manually."""
        try:
            cleared_count = clear_plugin_cache('emergency_operations')
            current_app.logger.info("Emergency Operations: Manually cleared %s cached entries", cleared_count)
            return json_ok(success=True, cleared_count=cleared_count, message=f'Cleared {cleared_count} cached entries')
        except Exception as e:
            current_app.logger.error("Error clearing cache: %s", e)
            return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE)

    @bp.route('/api/stats', methods=['GET'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')  # settings-page only: cross-template counts (PL-21)
    def get_stats():
        """Get plugin usage statistics."""
        try:
            from app.models import FormItem, FormTemplate

            # Count total EO fields (form items with item_type 'emergency_operations' or 'plugin_emergency_operations*')
            total_eo_fields = FormItem.query.filter(
                (FormItem.item_type == 'emergency_operations') |
                (FormItem.item_type.like('plugin_emergency_operations%'))
            ).count()

            # Count published forms (templates with a published version) that use EO fields
            active_forms = FormTemplate.query.join(FormItem).filter(
                ((FormItem.item_type == 'emergency_operations') |
                 (FormItem.item_type.like('plugin_emergency_operations%'))),
                FormTemplate.published_version_id.isnot(None)
            ).distinct().count()

            stats = {
                'total_eo_fields': total_eo_fields,
                'active_forms': active_forms,
            }

            return json_ok(success=True, stats=stats)

        except Exception as e:
            current_app.logger.error("Error getting emergency operations stats: %s", e, exc_info=True)
            return json_server_error('Failed to load statistics', success=False)

    @bp.route('/api/list-data', methods=['GET'])
    @plugin_route_wrapper('Emergency Operations Plugin')
    @measure_performance('Emergency Operations Plugin', 'get_list_data')
    @cache_plugin_result(ttl_seconds=CACHE_TTL_SECONDS, plugin_name='emergency_operations')
    def get_list_data():
        """Provide emergency operations data for form builder list selection.
        Query params: iso=AF|AFG, limit, end_date__gte (inclusive >=), filters
        """
        iso = (request.args.get('iso') or '').strip().upper()
        # Defaults from config
        cfg = plugin_config.get_all_config()
        query_defaults = cfg.get('query_defaults', {})
        limit_default = str(query_defaults.get('limit', 1000))
        end_date_default = query_defaults.get('end_date_gt', '2022-12-31')
        limit_str = _emops_query_arg('limit', default=limit_default)
        # Accept both end_date__gt and end_date__gte for backward compatibility, but use gte for inclusive filtering
        end_date_gt = _emops_query_arg(
            'end_date__gte',
            default=end_date_default,
            aliases=['end_date__gte', 'end_date__gt'],
        )

        # Validate query parameters
        limit, end_date_gt = _validate_query_params(limit_str, end_date_gt, MAX_LIMIT)
        if limit is None:
            return json_bad_request('Invalid query parameters', success=False)

        # Parse filters from request (plain filters param or WAF-safe query_b64)
        filters = _emops_filters_from_request()
        if filters:
            current_app.logger.debug("[EmOps List] Parsed filters: %s", filters)

        try:
            current_app.logger.debug("[EmOps List] Incoming /api/list-data iso=%s end_date__gte=%s limit=%s", iso, end_date_gt, limit)
            timeout_sec = cfg.get('api', {}).get('timeout', 10)
            use_file_cache = cfg.get('data_cache', {}).get('use_file_cache', True)

            # Try file cache first (unless live API mode); fall back to live GO API.
            # load_cached() uses a process-level memory cache keyed by file mtime so
            # repeated requests within a process never re-parse the JSON file.
            store = get_data_store()
            fetch_params = {
                'format': 'json',
            }
            try:
                results, from_cache = _load_appeal_results(
                    store,
                    use_file_cache=use_file_cache,
                    timeout=timeout_sec,
                    fetch_params=fetch_params,
                )
            except Exception as fetch_err:
                current_app.logger.error("[EmOps List] appeals fetch failed: %s", fetch_err, exc_info=True)
                return json_error(_format_api_error(fetch_err), 502, success=False)
            if from_cache:
                current_app.logger.debug("[EmOps List] Serving from file cache (%s records)", len(results))
                schedule = cfg.get('data_cache', {}).get('schedule', 'off')
                cached = store.load_cached()
                if cached and store.is_refresh_due(schedule, cached.get('fetched_at')):
                    current_app.logger.info('[EmOps List] Scheduled refresh due — triggering background update')
                    trigger_background_refresh(_appeals_feed_url(), fetch_params, timeout=timeout_sec)
            current_app.logger.debug("[EmOps List] appeals results total: %s", len(results))

            # Tentative end-date overrides (before filters so extended appeals stay visible).
            results = apply_end_date_overrides(results)

            # Apply country + date filters on raw GO rows (required when serving from file
            # cache — cache is stored with admin default dates, not per-request query_b64).
            start_date_gte = _emops_query_arg('start_date__gte', default=None)
            before_filter_count = len(results)
            results = _apply_filters(
                results,
                iso=iso,
                end_date_gt=end_date_gt,
                start_date_gte=start_date_gte,
            )
            current_app.logger.info(
                "[EmOps List] After country/date filters (iso=%s end_date__gte=%s start_date__gte=%s): %s → %s results",
                iso or '(all)',
                end_date_gt,
                start_date_gte,
                before_filter_count,
                len(results),
            )

            # Transform data for form builder list format
            list_data = []
            for item in results:
                # Extract country name(s)
                country_names = []
                country = item.get('country')
                if isinstance(country, dict):
                    country_names.append(country.get('name', ''))

                countries = item.get('countries', [])
                if isinstance(countries, list):
                    for c in countries:
                        if isinstance(c, dict) and c.get('name'):
                            country_names.append(c.get('name'))

                country_str = ', '.join(filter(None, country_names)) if country_names else 'Unknown'

                # Build combined name with code field
                operation_name = item.get('name', 'Unnamed Operation')
                operation_code = item.get('code', '')
                name_with_code = format_operation_label(
                    operation_name, operation_code, item.get('part_of')
                )

                list_data.append({
                    'id': operation_code,
                    '_id': operation_code,
                    'name': operation_name,
                    'code': operation_code,
                    'name_with_code': name_with_code,
                    'type': item.get('atype_display', 'Unknown Type'),
                    'status': item.get('status_display', 'Unknown Status'),
                    'part_of': (item.get('part_of') or ''),
                    'country': country_str,
                    'end_date': str(item.get('end_date') or '')[:10] or None,
                    'end_date_overridden': bool(item.get('end_date_overridden')),
                    'source_end_date': (
                        str(item.get('source_end_date') or '')[:10] or None
                        if item.get('end_date_overridden') else None
                    ),
                    'requested_amount': item.get('amount_requested', 0),
                    'funded_amount': item.get('amount_funded', 0)
                })

            # Apply filters if any
            if filters:
                current_app.logger.debug("[EmOps List] Applying %s filters to %s operations", len(filters), len(list_data))
                current_app.logger.info(
                    "[EmOps List] Filter payload: %s | types before filter: %s",
                    filters,
                    sorted({op.get('type', '?') for op in list_data}),
                )
                filtered_data = []

                for operation in list_data:
                    include_operation = True

                    for filter_obj in filters:
                        if not isinstance(filter_obj, dict):
                            continue

                        field = filter_obj.get('field')
                        op = filter_obj.get('op')
                        value = filter_obj.get('value')

                        if not field or not op:
                            continue

                        # Get the field value from the operation
                        field_value = operation.get(field, '')

                        # Apply the filter
                        if op == 'eq' and field_value != value:
                            include_operation = False
                            break
                        elif op == 'ne' and field_value == value:
                            include_operation = False
                            break
                        elif op == 'contains' and value not in str(field_value).lower():
                            include_operation = False
                            break
                        elif op == 'startswith' and not str(field_value).lower().startswith(str(value).lower()):
                            include_operation = False
                            break
                        elif op == 'gt' and not (isinstance(field_value, (int, float)) and isinstance(value, (int, float)) and field_value > value):
                            include_operation = False
                            break
                        elif op == 'gte' and not (isinstance(field_value, (int, float)) and isinstance(value, (int, float)) and field_value >= value):
                            include_operation = False
                            break
                        elif op == 'lt' and not (isinstance(field_value, (int, float)) and isinstance(value, (int, float)) and field_value < value):
                            include_operation = False
                            break
                        elif op == 'lte' and not (isinstance(field_value, (int, float)) and isinstance(value, (int, float)) and field_value <= value):
                            include_operation = False
                            break

                    if include_operation:
                        filtered_data.append(operation)

                list_data = filtered_data
                current_app.logger.debug("[EmOps List] After filtering: %s operations remain", len(list_data))
                current_app.logger.info(
                    "[EmOps List] Types after filter: %s",
                    sorted({op.get('type', '?') for op in list_data}),
                )
            else:
                current_app.logger.info(
                    "[EmOps List] No row filters applied — returning all %s types: %s",
                    len(list_data),
                    sorted({op.get('type', '?') for op in list_data}),
                )

            resp = json_ok(success=True, count=len(list_data), data=list_data)
            # Allow the browser to cache this response for 5 minutes.  When the
            # data changes, the admin clears the plugin cache (clear_plugin_cache),
            # which also invalidates the @cache_plugin_result layer above.
            resp.headers['Cache-Control'] = 'private, max-age=300'
            return resp
        except Exception as e:
            current_app.logger.error("[EmOps List] error fetching GO data: %s", e, exc_info=True)
            return json_error(_format_api_error(e), 502, success=False)

    @bp.route('/api/operations', methods=['GET'])
    @plugin_route_wrapper('Emergency Operations Plugin')
    @measure_performance('Emergency Operations Plugin', 'get_operations')
    @cache_plugin_result(ttl_seconds=CACHE_TTL_SECONDS, plugin_name='emergency_operations')
    def get_operations():
        """Cached operations endpoint (query-param aware cache).
        Query params: iso=AF|AFG, limit, end_date__gte (inclusive >=), start_date__gte (inclusive >=)
        """
        return _get_operations_impl()

    @bp.route('/api/operations/live', methods=['GET'])
    @plugin_route_wrapper('Emergency Operations Plugin')
    @measure_performance('Emergency Operations Plugin', 'get_operations_live')
    def get_operations_live():
        """Live operations endpoint (no server cache).
        Used by the entry form to always try to refresh on load; callers can fall back to cached route.
        """
        return _get_operations_impl()

    def _get_operations_impl():
        """
        Shared implementation for /api/operations and /api/operations/live.

        Data source priority:
          1. Server-side file cache (storage ``emergency_operations/appeals_cache.json``) — always preferred.
             The full unfiltered dataset is stored; all filtering happens here.
          2. Live GO API call — used only when no cache file exists yet.
             The result is then saved to disk for future requests.

        If a refresh schedule is configured and the cache is overdue, a
        background thread is triggered (non-blocking) while the current
        request is served from the existing cache.
        """
        iso = (request.args.get('iso') or '').strip().upper()
        cfg = plugin_config.get_all_config()
        query_defaults = cfg.get('query_defaults', {})
        limit_default = str(query_defaults.get('limit', 1000))
        end_date_default = query_defaults.get('end_date_gt', '2022-12-31')
        limit_str = _emops_query_arg('limit', default=limit_default)
        end_date_gt = _emops_query_arg(
            'end_date__gte',
            default=end_date_default,
            aliases=['end_date__gte', 'end_date__gt'],
        )
        start_date_gte = _emops_query_arg('start_date__gte', default=None)

        limit, end_date_gt = _validate_query_params(limit_str, end_date_gt, MAX_LIMIT)
        if limit is None:
            return json_bad_request('Invalid query parameters', success=False)

        display_config = cfg.get('display_defaults', {})
        timeout_sec = cfg.get('api', {}).get('timeout', 10)
        data_cache_cfg = cfg.get('data_cache', {})
        use_file_cache = data_cache_cfg.get('use_file_cache', True)
        schedule = data_cache_cfg.get('schedule', 'off')

        store = get_data_store()
        fetch_params = {'format': 'json'}
        try:
            results, from_cache = _load_appeal_results(
                store,
                use_file_cache=use_file_cache,
                timeout=timeout_sec,
                fetch_params=fetch_params,
            )
        except Exception as e:
            current_app.logger.error("[EmOps] Live fetch failed: %s", e, exc_info=True)
            return json_error(_format_api_error(e), 502, success=False)
        if from_cache:
            cached = store.load_cached() or {}
            if store.is_refresh_due(schedule, cached.get('fetched_at')):
                current_app.logger.info('[EmOps] Scheduled refresh is overdue; starting background refresh')
                _bg_refresh(cfg, store, limit_default, end_date_default, timeout_sec)

        results = apply_end_date_overrides(results)

        # ── Apply all filters from request params ──────────────────────────────
        results = _apply_filters(results, iso=iso, end_date_gt=end_date_gt, start_date_gte=start_date_gte)
        current_app.logger.debug("[EmOps] After filters: %s results (iso=%s)", len(results), iso)

        return json_ok(
            success=True,
            count=len(results),
            results=results,
            display_config=display_config,
        )

    # ── Data-cache admin routes ────────────────────────────────────────────────

    @bp.route('/api/data-cache/status', methods=['GET'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')  # settings-page only: schedule/cache internals (PL-21)
    def data_cache_status():
        """Return current file-cache status and schedule config."""
        store = get_data_store()
        status = store.get_status()
        cfg = plugin_config.get_all_config()
        data_cache_cfg = cfg.get('data_cache', {})
        schedule = data_cache_cfg.get('schedule', 'off')
        use_file_cache = data_cache_cfg.get('use_file_cache', True)
        fetched_at = status.get('fetched_at')
        status['schedule'] = schedule
        status['use_file_cache'] = use_file_cache
        status['next_refresh'] = store.next_scheduled_refresh(schedule, fetched_at)
        return json_ok(success=True, status=status)

    @bp.route('/api/data-cache/refresh', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def data_cache_refresh():
        """Admin-triggered synchronous refresh from GO API."""
        cfg = plugin_config.get_all_config()
        query_defaults = cfg.get('query_defaults', {})
        end_date_default = query_defaults.get('end_date_gt', '2022-12-31')
        limit_default = str(query_defaults.get('limit', 1000))
        timeout_sec = cfg.get('api', {}).get('timeout', 15)

        fetch_params = {
            'end_date__gte': end_date_default,
            'format': 'json',
            'limit': limit_default,
        }
        store = get_data_store()
        result = store.refresh_from_api(_appeals_feed_url(), fetch_params, timeout=timeout_sec)
        if result['success']:
            status = store.get_status()
            return json_ok(
                success=True,
                record_count=result['record_count'],
                fetched_at=status.get('fetched_at'),
                fetched_at_display=status.get('fetched_at_display', ''),
            )
        return json_error(result.get('error', 'Unknown error'), 502, success=False)

    @bp.route('/api/data-cache/schedule', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def data_cache_schedule():
        """Save the auto-refresh schedule setting."""
        payload = get_json_safe()
        schedule = payload.get('schedule', 'off')
        valid = ('off', 'daily', 'weekly', 'monthly')
        if schedule not in valid:
            return json_bad_request(f'Invalid schedule; must be one of {valid}', success=False)
        before_config = plugin_config.get_all_config()
        ok = plugin_config.update_section('data_cache', {'schedule': schedule})
        if ok:
            audit_plugin_settings_change(
                'emergency_operations', before_config, plugin_config.get_all_config(), source='/api/data-cache/schedule'
            )
            return json_ok(success=True, schedule=schedule)
        return json_server_error('Failed to save schedule', success=False)

    @bp.route('/api/data-cache/source', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def data_cache_source():
        """Toggle between file cache and live API."""
        payload = get_json_safe()
        use_file_cache = payload.get('use_file_cache', True)
        if not isinstance(use_file_cache, bool):
            use_file_cache = str(use_file_cache).lower() in ('true', '1', 'yes')
        before_config = plugin_config.get_all_config()
        ok = plugin_config.update_section('data_cache', {'use_file_cache': use_file_cache})
        if ok:
            audit_plugin_settings_change(
                'emergency_operations', before_config, plugin_config.get_all_config(), source='/api/data-cache/source'
            )
            clear_plugin_cache('emergency_operations')
            return json_ok(success=True, use_file_cache=use_file_cache)
        return json_server_error('Failed to save data source setting', success=False)

    @bp.route('/api/data-cache/preview', methods=['GET'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def data_cache_preview():
        """Snapshot of emergencies from the appeals cache (all rows or paginated)."""
        store = get_data_store()
        cached = store.load_cached()
        status_meta = store.get_status()
        if not cached:
            return json_ok(
                success=True,
                exists=False,
                rows=[],
                total=0,
                page=1,
                per_page=50,
                pages=0,
                fetched_at=None,
                fetched_at_display='Never',
                source=None,
                record_count=0,
            )

        want_all = str(request.args.get('all') or '').strip().lower() in ('1', 'true', 'yes')
        q = (request.args.get('q') or '').strip().lower()
        status_filter = (request.args.get('status') or '').strip().lower()
        try:
            page = max(1, int(request.args.get('page') or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = int(request.args.get('per_page') or 50)
        except (TypeError, ValueError):
            per_page = 50
        per_page = min(100, max(10, per_page))

        country_lookup = _snapshot_country_lookup()
        preview_results = apply_end_date_overrides(cached.get('results') or [])
        rows = [
            _snapshot_preview_row(item, country_lookup=country_lookup)
            for item in preview_results
        ]
        if status_filter:
            rows = [r for r in rows if (r.get('status') or '').lower() == status_filter]
        if q:
            rows = [
                r for r in rows
                if q in ' '.join([
                    str(r.get('code') or ''),
                    str(r.get('name') or ''),
                    str(r.get('type') or ''),
                    str(r.get('status') or ''),
                    str(r.get('country') or ''),
                    str(r.get('region') or ''),
                    str(r.get('disaster_type') or ''),
                    str(r.get('part_of') or ''),
                ]).lower()
            ]

        total = len(rows)
        if want_all:
            page_rows = rows
            pages = 1 if total else 0
            page = 1
            per_page = total or per_page
        else:
            pages = (total + per_page - 1) // per_page if total else 0
            if pages and page > pages:
                page = pages
            start = (page - 1) * per_page
            page_rows = rows[start:start + per_page]

        return json_ok(
            success=True,
            exists=True,
            rows=page_rows,
            total=total,
            page=page,
            per_page=per_page,
            pages=pages,
            fetched_at=cached.get('fetched_at'),
            fetched_at_display=status_meta.get('fetched_at_display'),
            source=cached.get('source'),
            record_count=cached.get('record_count') or len(cached.get('results') or []),
        )

    # ── Manual end-date overrides (tentative ERP extensions) ─────────────────

    @bp.route('/api/end-date-overrides/appeals', methods=['GET'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def list_appeals_for_end_date_override():
        """Slim appeal list from cache for the override search-select."""
        store = get_data_store()
        cached = store.load_cached() or {}
        seen = set()
        appeals = []
        for item in cached.get('results') or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get('code') or '').strip().upper()
            if not code or code in seen:
                continue
            seen.add(code)
            name = item.get('name') or 'Unnamed Operation'
            appeals.append({
                'code': code,
                'name': name,
                'label': format_operation_label(name, code, item.get('part_of')),
                'end_date': str(item.get('end_date') or '')[:10] or None,
            })
        appeals.sort(key=lambda a: (a.get('label') or a['code']).lower())
        return json_ok(
            success=True,
            appeals=appeals,
            count=len(appeals),
            cache_fetched_at=cached.get('fetched_at'),
        )

    @bp.route('/api/end-date-overrides', methods=['GET'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def get_end_date_overrides():
        """List manual end-date overrides with source-sync status."""
        store = get_data_store()
        cached = store.load_cached() or {}
        source_map = source_end_dates_from_cache(cached.get('results') or [])
        rows = list_overrides_with_source(source_map)
        return json_ok(
            success=True,
            overrides=rows,
            count=len(rows),
            cache_fetched_at=cached.get('fetched_at'),
        )

    @bp.route('/api/end-date-overrides', methods=['POST'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def create_or_update_end_date_override():
        """Upsert a tentative end date for an appeal code."""
        payload = get_json_safe() or {}
        entry, err = upsert_override(
            payload.get('code'),
            payload.get('end_date'),
            note=payload.get('note') or '',
        )
        if err:
            return json_bad_request(err, success=False)
        cleared = clear_plugin_cache('emergency_operations')
        store = get_data_store()
        cached = store.load_cached() or {}
        source_map = source_end_dates_from_cache(cached.get('results') or [])
        enriched = next(
            (r for r in list_overrides_with_source(source_map) if r.get('code') == entry.get('code')),
            {**entry, 'source_end_date': source_map.get(entry.get('code')), 'source_matches': False,
             'source_covers': False, 'sync_status': 'pending', 'can_remove': False},
        )
        return json_ok(success=True, override=enriched, cache_cleared=cleared)

    @bp.route('/api/end-date-overrides/<code>', methods=['DELETE'])
    @plugin_admin_route_wrapper('Emergency Operations Plugin')
    def remove_end_date_override(code):
        """Delete a manual end-date override once the source system has caught up."""
        ok, err = delete_override(code)
        if not ok:
            status = 404 if err == 'Override not found' else 400
            return json_error(err or 'Failed to delete', status, success=False, error=err)
        cleared = clear_plugin_cache('emergency_operations')
        return json_ok(success=True, deleted=code.strip().upper(), cache_cleared=cleared)

    return bp


# ── Internal helpers ──────────────────────────────────────────────────────────

def _operation_country_iso(item: dict) -> str:
    """Best-effort ISO2 (or token) from a raw appeals catalogue row."""
    country = item.get('country')
    if isinstance(country, dict):
        iso = (country.get('iso') or country.get('iso2') or '').strip().upper()
        if iso:
            return iso
    countries = item.get('countries')
    if isinstance(countries, list):
        for c in countries:
            if isinstance(c, dict):
                iso = (c.get('iso') or c.get('iso2') or '').strip().upper()
                if iso:
                    return iso
    gec = (item.get('group_geographical_code') or '').strip().upper()
    if gec and len(gec) <= 3:
        return gec
    return ''


def _operation_country_label(item: dict) -> str:
    """Human-readable country label from a raw appeals catalogue row."""
    country_names = []
    country = item.get('country')
    if isinstance(country, dict):
        country_names.append(country.get('name') or country.get('iso') or '')
    countries = item.get('countries')
    if isinstance(countries, list):
        for c in countries:
            if isinstance(c, dict) and (c.get('name') or c.get('iso')):
                country_names.append(c.get('name') or c.get('iso'))
    gec = (item.get('group_geographical_code') or '').strip()
    if gec and not country_names:
        country_names.append(gec)
    return ', '.join(filter(None, country_names)) or '—'


def _snapshot_country_lookup() -> dict:
    """Map ISO2 → {name, region} from the Country table (best-effort)."""
    try:
        from app.models import Country
        rows = Country.query.with_entities(Country.iso2, Country.name, Country.region).all()
    except Exception:
        return {}
    out = {}
    for iso2, name, region in rows:
        if not iso2:
            continue
        out[str(iso2).strip().upper()] = {
            'name': name or '',
            'region': region or '',
        }
    return out


def _year_from_date(value) -> Optional[int]:
    text = str(value or '')[:4]
    if text.isdigit():
        year = int(text)
        if 1800 <= year <= 2200:
            return year
    return None


def _snapshot_preview_row(item: dict, country_lookup: Optional[dict] = None) -> dict:
    """Slim row for the settings Snapshot Preview table / AG Grid."""
    code = item.get('code') or ''
    name = item.get('name') or 'Unnamed Operation'
    iso = _operation_country_iso(item)
    meta = (country_lookup or {}).get(iso) or {}
    raw_country = _operation_country_label(item)
    country_name = meta.get('name') or raw_country
    region = meta.get('region') or ''
    start_date = str(item.get('start_date') or '')[:10] or None
    end_date = str(item.get('end_date') or '')[:10] or None
    source_end = str(item.get('source_end_date') or '')[:10] or None
    overridden = bool(item.get('end_date_overridden'))
    return {
        'code': code,
        'name': name,
        'label': format_operation_label(name, code, item.get('part_of')),
        'type': item.get('atype_display') or item.get('appeal_subtype') or '',
        'status': item.get('status_display') or item.get('status') or '',
        'country': country_name,
        'country_iso': iso,
        'region': region,
        'disaster_type': (item.get('disaster_type') or '').strip(),
        'part_of': item.get('part_of') or '',
        'start_date': start_date,
        'end_date': end_date,
        'source_end_date': source_end if overridden else None,
        'end_date_overridden': overridden,
        'start_year': _year_from_date(start_date),
        'end_year': _year_from_date(end_date),
        'amount_requested': item.get('amount_requested'),
        'amount_funded': item.get('amount_funded'),
    }


def _bg_refresh(cfg, store, limit_default, end_date_default, timeout_sec):
    """Kick off a non-blocking background refresh using the daemon thread helper."""
    fetch_params = {
        'end_date__gte': end_date_default,
        'format': 'json',
        'limit': limit_default,
    }
    trigger_background_refresh(_appeals_feed_url(), fetch_params, timeout=timeout_sec)


def _apply_filters(results, *, iso='', end_date_gt=None, start_date_gte=None):
    """Apply country ISO, start-date, and end-date filters to a raw results list."""
    from datetime import datetime

    if iso:
        results = _filter_by_country_iso(results, iso)

    if start_date_gte:
        try:
            start_dt = datetime.strptime(start_date_gte, '%Y-%m-%d')
            keep = []
            for item in results:
                raw = item.get('start_date') or item.get('opening_date') or item.get('created_at')
                if not raw:
                    keep.append(item)
                    continue
                try:
                    d = datetime.strptime(str(raw)[:10], '%Y-%m-%d')
                    if d >= start_dt:
                        keep.append(item)
                except (ValueError, TypeError):
                    keep.append(item)
            results = keep
        except (ValueError, TypeError):
            pass

    if end_date_gt:
        try:
            end_dt = datetime.strptime(end_date_gt, '%Y-%m-%d')
            keep = []
            for item in results:
                raw = item.get('end_date')
                if not raw:
                    keep.append(item)
                    continue
                try:
                    d = datetime.strptime(str(raw)[:10], '%Y-%m-%d')
                    if d >= end_dt:
                        keep.append(item)
                except (ValueError, TypeError):
                    keep.append(item)
            results = keep
        except (ValueError, TypeError):
            pass

    return results


def get_emergency_operations_lookup_list():
    """
    Get emergency operations lookup list configuration for form builder.
    This provides the structure needed for the form builder's dropdown lists.

    Returns:
        Dictionary containing lookup list configuration with handler function and config UI
    """
    return {
        'id': 'emergency_operations',
        'name': 'Emergency Operations',
        'columns_config': [
            {'name': 'name', 'label': 'Operation Name'},
            {'name': 'code', 'label': 'Operation Code'},
            {'name': 'name_with_code', 'label': 'Operation Code and Name'},
            {'name': 'type', 'label': 'Operation Type'},
            {'name': 'status', 'label': 'Status'},
            {'name': 'country', 'label': 'Country'},
            {'name': 'requested_amount', 'label': 'Requested Amount'},
            {'name': 'funded_amount', 'label': 'Funded Amount'},
            {'name': 'coverage', 'label': 'Coverage'}
        ],
        # Handler function that accepts optional parameters for filtering
        'get_options_handler': get_emergency_operations_options_handler,
        # Configuration UI handler for matrix item modal
        'get_config_ui_handler': get_emergency_operations_config_ui,
        # JavaScript handler function name for setting up config UI event listeners
        'config_ui_js_handler': 'setupEmergencyOperationsConfigUI',
        # Loaded by calculated-lists-runtime when a question uses this lookup.
        'calculated_list_adapter': '/plugins/static/emergency_operations/js/calculated_list_adapter.js',
    }


def get_emergency_operations_config_ui(config=None):
    """
    Generate configuration UI HTML for emergency operations.

    Used by both the matrix item modal and the question list-library config panel.
    Extra options beyond the matrix use-case (country source, assignment-period timeframe)
    are always rendered but are hidden/shown client-side via the JS handler.

    Args:
        config: Optional existing configuration dictionary

    Returns:
        HTML string for the configuration UI
    """
    if config is None:
        config = {}

    # Get default end_date_gt from plugin config if not in item config
    cfg = plugin_config.get_all_config()
    query_defaults = cfg.get('query_defaults', {})
    default_end_date = query_defaults.get('end_date_gt', '2022-12-31')

    def _cfg(emops_key, short_key=None, default=None):
        """Read a config value accepting both 'emops_key' and 'short_key' forms."""
        v = config.get(emops_key)
        if v is None and short_key:
            v = config.get(short_key)
        return v if v is not None else default

    def _bool_cfg(emops_key, short_key=None, default=True):
        """Read a boolean config value; handles True/False, '1', and checkbox arrays ['1']."""
        v = _cfg(emops_key, short_key, None)
        if v is None:
            return default
        if isinstance(v, bool):
            return v
        if isinstance(v, list):
            return len(v) > 0
        return str(v).lower() in ('1', 'true', 'yes', 'on')

    def _list_cfg(emops_key, short_key=None, default=None):
        """Read a list config value; handles both list and scalar forms."""
        v = _cfg(emops_key, short_key, None)
        if v is None:
            return default if default is not None else []
        if not isinstance(v, list):
            return [str(v)] if v else (default if default is not None else [])
        return v

    # Operation type / date defaults — accept both emops_* prefixed and short key forms
    show_closed_operations = _bool_cfg('emops_show_closed_operations', 'show_closed_operations', True)
    operation_types = _list_cfg('emops_operation_types', 'operation_types', ['All'])
    if not operation_types:
        operation_types = ['All']
    end_date_gt = _cfg('emops_end_date_gt', 'end_date_gt', default_end_date)
    start_date = _cfg('emops_start_date', 'start_date', '')

    # Country source: 'assigned' = use the entity's country (default), 'static' = fixed ISO
    country_source = _cfg('emops_country_source', default='assigned')
    static_country_iso = _cfg('emops_static_country_iso', default='')

    # Timeframe mode: 'static' = explicit dates (default), 'assignment_period' = derive from period
    timeframe_mode = _cfg('emops_timeframe_mode', default='static')

    html = """
    <div class="matrix-plugin-config emergency-operations-config mt-4 p-4 bg-gray-50 rounded-lg border border-gray-200">
        <button type="button"
                class="emops-config-toggle w-full flex items-center justify-between gap-2 text-left text-sm font-semibold text-gray-700 focus:outline-none"
                aria-expanded="false" aria-controls="emops-config-body">
            <span>Emergency Operations Configuration</span>
            <i class="fas fa-chevron-down emops-config-chevron text-xs text-gray-500 transition-transform duration-200 flex-shrink-0" aria-hidden="true"></i>
        </button>

        <div id="emops-config-body" class="hidden mt-3">

        <!-- Country -->
        <div class="mb-4">
            <label class="block text-sm font-medium text-gray-700 mb-2">Country</label>
            <div class="space-y-1">
                <label class="inline-flex items-center text-sm text-gray-700">
                    <input type="radio" name="emops_country_source" value="assigned"
                           class="form-radio h-4 w-4 text-blue-600 border-gray-300 focus:ring-blue-500"
                           {checked_country_assigned}>
                    <span class="ml-2">Use the country assigned to this submission <span class="text-xs text-gray-500">(recommended)</span></span>
                </label>
                <label class="inline-flex items-center text-sm text-gray-700">
                    <input type="radio" name="emops_country_source" value="static"
                           class="form-radio h-4 w-4 text-blue-600 border-gray-300 focus:ring-blue-500"
                           {checked_country_static}>
                    <span class="ml-2">Specific country (ISO code)</span>
                </label>
            </div>
            <div id="emops-static-country-wrapper" class="{static_country_hidden}mt-2 ml-6">
                <input type="text" name="emops_static_country_iso" value="{static_country_iso}"
                       placeholder="e.g. AFG or AF"
                       maxlength="3"
                       class="shadow-sm focus:ring-blue-500 focus:border-blue-500 text-sm border-gray-300 rounded-md px-2 py-1 w-28 uppercase">
                <p class="text-xs text-gray-500 mt-1">2 or 3-letter ISO country code</p>
            </div>
        </div>

        <!-- Timeframe -->
        <div class="mb-4">
            <label class="block text-sm font-medium text-gray-700 mb-2">Timeframe</label>
            <div class="space-y-1">
                <label class="inline-flex items-center text-sm text-gray-700">
                    <input type="radio" name="emops_timeframe_mode" value="static"
                           class="form-radio h-4 w-4 text-blue-600 border-gray-300 focus:ring-blue-500"
                           {checked_timeframe_static}>
                    <span class="ml-2">Static dates</span>
                </label>
                <label class="inline-flex items-center text-sm text-gray-700">
                    <input type="radio" name="emops_timeframe_mode" value="assignment_period"
                           class="form-radio h-4 w-4 text-blue-600 border-gray-300 focus:ring-blue-500"
                           {checked_timeframe_period}>
                    <span class="ml-2">Use assignment period <span class="text-xs text-gray-500">(dates derived from the period when the form is filled)</span></span>
                </label>
            </div>
            <div id="emops-static-dates-wrapper" class="{static_dates_hidden}grid grid-cols-1 md:grid-cols-2 gap-4 mt-3 ml-6">
                <div>
                    <label class="block text-sm font-medium text-gray-700 mb-1">Start date</label>
                    <input type="date" name="emops_start_date" value="{start_date}"
                           class="shadow-sm focus:ring-blue-500 focus:border-blue-500 block w-full text-sm border-gray-300 rounded-md">
                    <p class="text-xs text-gray-500 mt-1">Operations starting from this date (optional)</p>
                </div>
                <div>
                    <label class="block text-sm font-medium text-gray-700 mb-1">End date (active after)</label>
                    <input type="date" name="emops_end_date_gt" value="{end_date_gt}"
                           class="shadow-sm focus:ring-blue-500 focus:border-blue-500 block w-full text-sm border-gray-300 rounded-md">
                    <p class="text-xs text-gray-500 mt-1">Operations ending on or after this date (inclusive)</p>
                </div>
            </div>
        </div>

        <!-- Closed operations + operation types -->
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
                <label class="inline-flex items-center text-sm text-gray-700">
                    <input type="checkbox" name="emops_show_closed_operations" value="1"
                           class="form-checkbox h-4 w-4 text-blue-600 border-gray-300 rounded focus:ring-blue-500"
                           {checked_closed}>
                    <span class="ml-2">Show closed operations</span>
                </label>
            </div>
            <div>
                <label class="block text-sm font-medium text-gray-700 mb-2">Operation types</label>
                <div class="space-y-2">
                    <label class="inline-flex items-center text-sm text-gray-700">
                        <input type="checkbox" name="emops_operation_types" value="All"
                               class="form-checkbox h-4 w-4 text-blue-600 border-gray-300 rounded focus:ring-blue-500"
                               {checked_all}>
                        <span class="ml-2">All Types</span>
                    </label>
                    <label class="inline-flex items-center text-sm text-gray-700">
                        <input type="checkbox" name="emops_operation_types" value="Emergency Appeal"
                               class="form-checkbox h-4 w-4 text-blue-600 border-gray-300 rounded focus:ring-blue-500"
                               {checked_ea}>
                        <span class="ml-2">Emergency Appeal</span>
                    </label>
                    <label class="inline-flex items-center text-sm text-gray-700">
                        <input type="checkbox" name="emops_operation_types" value="DREF"
                               class="form-checkbox h-4 w-4 text-blue-600 border-gray-300 rounded focus:ring-blue-500"
                               {checked_dref}>
                        <span class="ml-2">DREF (Disaster Relief Emergency Fund)</span>
                    </label>
                </div>
            </div>
        </div>
        </div>
    </div>
    """

    html = html.replace('{start_date}', start_date)
    html = html.replace('{end_date_gt}', end_date_gt)
    html = html.replace('{static_country_iso}', static_country_iso)
    html = html.replace('{checked_closed}', 'checked' if show_closed_operations else '')
    html = html.replace('{checked_all}', 'checked' if 'All' in operation_types else '')
    html = html.replace('{checked_ea}', 'checked' if 'Emergency Appeal' in operation_types else '')
    html = html.replace('{checked_dref}', 'checked' if 'DREF' in operation_types else '')
    html = html.replace('{checked_country_assigned}', 'checked' if country_source == 'assigned' else '')
    html = html.replace('{checked_country_static}', 'checked' if country_source == 'static' else '')
    html = html.replace('{checked_timeframe_static}', 'checked' if timeframe_mode == 'static' else '')
    html = html.replace('{checked_timeframe_period}', 'checked' if timeframe_mode == 'assignment_period' else '')
    # Show/hide wrapper divs based on persisted state
    html = html.replace('{static_country_hidden}', '' if country_source == 'static' else 'hidden ')
    html = html.replace('{static_dates_hidden}', '' if timeframe_mode == 'static' else 'hidden ')

    return html


def _assignment_period_from_request():
    """Period name for the assignment that opened this lookup, when the request has one."""
    from flask import has_request_context, request

    if not has_request_context():
        return None
    payload = request.get_json(silent=True) or {}
    aes_id = payload.get('assignment_entity_status_id')
    if not aes_id:
        return None
    try:
        from app.extensions import db
        from app.models.assignments import AssignmentEntityStatus

        aes = db.session.get(AssignmentEntityStatus, int(aes_id))
    except (TypeError, ValueError):
        return None
    period = getattr(getattr(aes, 'assigned_form', None), 'period_name', None) if aes else None
    text = str(period).strip() if period else ''
    return text or None


def _end_date_gte_for_assignment_period(period_name):
    """Year from a period label, as the inclusive end-date cutoff the dropdown already uses."""
    import re

    match = re.search(r'\b(20\d{2})\b', str(period_name or ''))
    if not match:
        return None
    return f"{match.group(1)}-01-01"


def get_emergency_operations_options_handler(country_iso=None, config=None, **kwargs):
    """
    Handler function for getting emergency operations lookup list options.
    This is called by the app when fetching options for this lookup list.

    Args:
        country_iso: Optional ISO code (2 or 3 letter) to filter operations by country
        config: Optional configuration dictionary with filter settings.
                Accepts both prefixed (emops_*) and unprefixed field names for compatibility.
        **kwargs: Additional parameters that may be passed by the app (for future extensibility)

    Returns:
        JSON response with success flag and rows array
    """
    from flask import current_app

    try:
        # Normalize config field names (handle both prefixed and unprefixed)
        normalized_config = {}

        # Handle show_closed_operations
        show_closed = None
        if config:
            show_closed = config.get('show_closed_operations')
            if show_closed is None:
                show_closed = config.get('emops_show_closed_operations')
            # Also check for string '1' or 'true' values
            if show_closed is None:
                show_closed_str = config.get('emops_show_closed_operations')
                if isinstance(show_closed_str, str):
                    show_closed = show_closed_str in ('1', 'true', 'True')

        # Default to True if not specified
        if show_closed is None:
            normalized_config['show_closed_operations'] = True
        elif isinstance(show_closed, str):
            normalized_config['show_closed_operations'] = show_closed in ('1', 'true', 'True')
        else:
            normalized_config['show_closed_operations'] = bool(show_closed)

        # Handle operation_types - ensure it's always a list
        operation_types = None
        if config:
            # Try multiple possible keys (prefixed and unprefixed)
            operation_types = config.get('operation_types')
            if operation_types is None:
                operation_types = config.get('emops_operation_types')

            # If still None, check all config keys for operation types
            if operation_types is None and isinstance(config, dict):
                # Check for any key that might contain operation types
                for key in config.keys():
                    if 'operation' in key.lower() and 'type' in key.lower():
                        operation_types = config.get(key)
                        break

        # Ensure operation_types is always a list
        if operation_types is None:
            normalized_config['operation_types'] = ['All']
        elif not isinstance(operation_types, list):
            if isinstance(operation_types, str):
                normalized_config['operation_types'] = [operation_types]
            elif isinstance(operation_types, bool):
                # Legacy: if it's just true/false, default to All
                normalized_config['operation_types'] = ['All'] if operation_types else []
            else:
                normalized_config['operation_types'] = ['All']
        else:
            # Filter out empty strings and ensure we have at least one value
            filtered_types = [t for t in operation_types if t]
            if not filtered_types:
                normalized_config['operation_types'] = ['All']
            else:
                # If 'All' is in the list along with other types, remove 'All' since they're mutually exclusive
                if 'All' in filtered_types and len(filtered_types) > 1:
                    filtered_types = [t for t in filtered_types if t != 'All']
                normalized_config['operation_types'] = filtered_types

        # Handle start_date - get from config (optional)
        start_date = None
        if config:
            start_date = config.get('start_date')
            if start_date is None:
                start_date = config.get('emops_start_date')

        # Validate start_date format if provided
        if start_date:
            try:
                from datetime import datetime
                datetime.strptime(start_date, '%Y-%m-%d')
                normalized_config['start_date'] = start_date
            except (ValueError, TypeError):
                current_app.logger.warning("[EmOps Handler] Invalid start_date format: %s, ignoring", start_date)
                normalized_config['start_date'] = None
        else:
            normalized_config['start_date'] = None

        # Handle end_date_gt - get from config or use plugin default.
        # assignment_period overrides the static date, matching the repeat-group dropdown.
        end_date_gt = None
        timeframe_mode = None
        if config:
            end_date_gt = config.get('end_date_gt')
            if end_date_gt is None:
                end_date_gt = config.get('emops_end_date_gt')
            timeframe_mode = config.get('emops_timeframe_mode') or config.get('timeframe_mode')

        if timeframe_mode == 'assignment_period':
            period_end = _end_date_gte_for_assignment_period(_assignment_period_from_request())
            if period_end:
                end_date_gt = period_end

        # If not in config, get default from plugin config
        if not end_date_gt:
            cfg = plugin_config.get_all_config()
            query_defaults = cfg.get('query_defaults', {})
            end_date_gt = query_defaults.get('end_date_gt', '2022-12-31')

        # Validate end_date format
        if end_date_gt:
            try:
                from datetime import datetime
                datetime.strptime(end_date_gt, '%Y-%m-%d')
                normalized_config['end_date_gt'] = end_date_gt
            except (ValueError, TypeError):
                current_app.logger.warning("[EmOps Handler] Invalid end_date_gt format: %s, using default", end_date_gt)
                cfg = plugin_config.get_all_config()
                query_defaults = cfg.get('query_defaults', {})
                normalized_config['end_date_gt'] = query_defaults.get('end_date_gt', '2022-12-31')

        current_app.logger.debug("[EmOps Handler] Normalized config: %s", normalized_config)

        # Get emergency operations data (filtered by country if provided)
        operations_data = get_emergency_operations_data(country_iso=country_iso, config=normalized_config)

        current_app.logger.debug("[EmOps Handler] Returning %s operations after filtering", len(operations_data))

        # Convert to the format expected by the frontend
        rows_data = []
        for operation in operations_data:
            # Build combined name with code field
            operation_name = operation.get('name', '')
            operation_code = operation.get('code', '')
            name_with_code = format_operation_label(
                operation_name, operation_code, operation.get('part_of')
            )

            # Create a row dictionary with the expected structure
            row_dict = {
                'id': operation_code,
                '_id': operation_code,
                'name': operation_name,
                'code': operation_code,
                'name_with_code': name_with_code,
                'type': operation.get('atype_display', ''),
                'status': operation.get('status_display', ''),
                'part_of': operation.get('part_of') or '',
                'country': operation.get('country', {}).get('name', '') if isinstance(operation.get('country'), dict) else '',
                'requested_amount': operation.get('amount_requested', ''),
                'funded_amount': operation.get('amount_funded', ''),
                'coverage': operation.get('coverage', '')
            }
            rows_data.append(row_dict)

        current_app.logger.debug(
            "Returning %s emergency operations (filtered by country: %s)", len(rows_data), country_iso or "none"
        )

        return json_ok(success=True, rows=rows_data)

    except Exception as e:
        current_app.logger.error("Error getting emergency operations options: %s", e, exc_info=True)
        return json_server_error('Failed to fetch emergency operations data', success=False)


def get_emergency_operations_data(country_iso=None, config=None):
    """
    Get emergency operations data directly (for use by other parts of the system).
    This function extracts the core logic from the API endpoint for direct use.

    Args:
        country_iso: Optional country ISO code to filter by
        config: Optional configuration dictionary with filter settings:
            - show_closed_operations: bool (default True) - whether to include closed operations
            - operation_types: list (default ['All']) - list of operation types to include
            - start_date: str (optional) - minimum start date (YYYY-MM-DD format)
            - end_date_gt: str (default from plugin config, '2022-12-31') - minimum end date (YYYY-MM-DD format, inclusive: >=)

    Returns:
        List of emergency operations dictionaries
    """
    try:
        from flask import current_app
        from datetime import datetime

        if config is None:
            config = {}

        direct_cache = _DIRECT_CACHE.get()
        cache_key = None
        if direct_cache is not None:
            cache_key = (
                str(country_iso or ""),
                json.dumps(config, sort_keys=True, default=str),
            )
            cached_rows = direct_cache.get(cache_key)
            if cached_rows is not None:
                return cached_rows

        # Get configuration values
        show_closed_operations = config.get('show_closed_operations', True)
        operation_types = config.get('operation_types', ['All'])
        if not isinstance(operation_types, list):
            operation_types = ['All']

        # Get start_date (optional)
        start_date = config.get('start_date')

        catalogue = direct_cache.get("_catalogue") if direct_cache is not None else None
        if catalogue is None:
            cfg = plugin_config.get_all_config()
            query_defaults = cfg.get('query_defaults', {})
            end_date_default = query_defaults.get('end_date_gt', '2022-12-31')
            timeout_sec = cfg.get('api', {}).get('timeout', 10)
            use_file_cache = cfg.get('data_cache', {}).get('use_file_cache', True)
            store = get_data_store()
            results, from_cache = _load_appeal_results(
                store,
                use_file_cache=use_file_cache,
                timeout=timeout_sec,
                fetch_params={'format': 'json'},
            )
            catalogue = (results, end_date_default)
            if direct_cache is not None:
                direct_cache["_catalogue"] = catalogue
            current_app.logger.debug(
                "[EmOps Direct] %s records (%s)",
                len(results),
                "cache" if from_cache else "live",
            )
        raw_results, end_date_default = catalogue
        results = direct_cache.get("_overridden") if direct_cache is not None else None
        if results is None:
            results = apply_end_date_overrides(list(raw_results))
            if direct_cache is not None:
                direct_cache["_overridden"] = results

        # Use end_date_gt from config if provided, otherwise use plugin default
        end_date_gt = config.get('end_date_gt', end_date_default)

        current_app.logger.debug(
            "[EmOps Direct] Fetching operations for iso=%s, config=%s, start_date=%s, end_date_gt=%s",
            country_iso,
            config,
            start_date,
            end_date_gt,
        )

        current_app.logger.debug("[EmOps Direct] GO results total: %s", len(results))

        # Filter by country ISO if provided
        if country_iso:
            if direct_cache is not None:
                by_iso = direct_cache.get("_by_iso")
                if by_iso is None:
                    by_iso = _index_by_country_iso(results)
                    direct_cache["_by_iso"] = by_iso
                results = by_iso.get(str(country_iso).upper(), [])
            else:
                results = _filter_by_country_iso(results, country_iso)
            current_app.logger.debug("[EmOps Direct] Filtered by iso=%s: %s results", country_iso, len(results))

        if end_date_gt:
            before_end = len(results)
            results = _apply_filters(results, end_date_gt=end_date_gt)
            current_app.logger.debug(
                "[EmOps Direct] Filtered by end_date_gt %s: %s of %s remaining", end_date_gt, len(results), before_end
            )

        # Filter by start_date if provided (client-side filtering as backup)
        if start_date:
            try:
                start_date_obj = datetime.strptime(start_date, '%Y-%m-%d')
                original_count = len(results)
                filtered_results = []
                for item in results:
                    # Check various possible start date fields
                    item_start_date = None
                    if item.get('start_date'):
                        item_start_date = item.get('start_date')
                    elif item.get('opening_date'):
                        item_start_date = item.get('opening_date')
                    elif item.get('created_at'):
                        item_start_date = item.get('created_at')

                    # Parse the date if it's a string
                    if item_start_date:
                        item_start_date_obj = None
                        if isinstance(item_start_date, str):
                            # Try to parse date string (take first 10 chars for YYYY-MM-DD)
                            try:
                                item_start_date_obj = datetime.strptime(item_start_date[:10], '%Y-%m-%d')
                            except (ValueError, TypeError):
                                current_app.logger.debug("[EmOps Direct] Could not parse start_date: %s", item_start_date)
                        elif isinstance(item_start_date, datetime):
                            item_start_date_obj = item_start_date

                        # Include item if its start date is >= filter start date
                        if item_start_date_obj and item_start_date_obj >= start_date_obj:
                            filtered_results.append(item)
                    else:
                        # If no start date found, include the item (don't filter it out)
                        filtered_results.append(item)

                results = filtered_results
                current_app.logger.debug("[EmOps Direct] Filtered by start_date %s: %s of %s remaining", start_date, len(results), original_count)
            except (ValueError, TypeError) as e:
                current_app.logger.warning("[EmOps Direct] Error filtering by start_date %s: %s", start_date, e)

        # Filter by closed operations status
        if not show_closed_operations:
            original_count = len(results)
            results = [item for item in results if item.get('status') != 'Closed']
            current_app.logger.debug("[EmOps Direct] Filtered out closed operations: %s of %s remaining", len(results), original_count)

        # Filter by operation types
        # Only filter if 'All' is not in the list and we have specific types to filter by
        if operation_types and 'All' not in operation_types:
            original_count = len(results)
            filtered_results = []
            for item in results:
                operation_type = item.get('atype_display') or item.get('atype') or ''
                operation_type_lower = operation_type.lower() if operation_type else ''

                # Check if operation type matches any in the list
                # Use the same matching logic as the JavaScript field for consistency
                matches = False
                for op_type in operation_types:
                    op_type_lower = op_type.lower() if op_type else ''

                    # Match "Emergency Appeal" if operation type contains "emergency" or "appeal"
                    if op_type_lower == 'emergency appeal':
                        if 'emergency' in operation_type_lower or 'appeal' in operation_type_lower:
                            matches = True
                            break
                    # Match "DREF" if operation type contains "dref" or "disaster relief emergency fund"
                    elif op_type_lower == 'dref':
                        if 'dref' in operation_type_lower or 'disaster relief emergency fund' in operation_type_lower:
                            matches = True
                            break
                    # Fallback: simple substring match for other types
                    else:
                        if op_type_lower in operation_type_lower:
                            matches = True
                            break

                if matches:
                    filtered_results.append(item)

            results = filtered_results
            current_app.logger.debug("[EmOps Direct] Filtered by operation types %s: %s of %s remaining", operation_types, len(results), original_count)
        elif operation_types and 'All' in operation_types:
            current_app.logger.debug("[EmOps Direct] 'All' selected in operation_types, showing all types")

        if direct_cache is not None and cache_key is not None:
            direct_cache[cache_key] = results
        return results

    except Exception as e:
        current_app.logger.error("[EmOps Direct] error fetching GO data: %s", e, exc_info=True)
        raise Exception(_format_api_error(e))
