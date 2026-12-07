# Backoffice/app/routes/api/mobile/public_data.py
"""Public data routes: country map, sectors, indicator bank, FDRS overview, quiz.

Auth policy:
  - Truly public (no login required): countrymap, sectors-subsectors, indicator-bank,
    indicator-suggestions, data/periods, data/fdrs-overview, data/fdrs-reach-indicators, data/country-profile/<iso3>,
    data/country-profile/<iso3>/go-documents, data/go-documents, data/country-profile/<iso3>/operations,
    data/country-profile/<iso3>/international, data/country-profile/<iso3>/projects,
    data/offline-home, data/offline-countries,
    data/region-profile/<slug>, data/region-profile/<slug>/operations,
    data/disaggregation-overview
    (global/regional for anonymous; country breakdown for authenticated org users), data/resources,
    data/unified-planning-config (appeals URL + unified planning type IDs for the mobile app),
    data/unified-planning-documents (IFRC PublicSiteAppeals proxy; credentials stay on the server),
    data/unified-planning-thumbnail (JPEG first page — server-rendered; IFRC URL allowlist;
    prefer POST JSON ``{"url_b64": "<base64url>"}`` so Azure WAF does not inspect raw IFRC URLs).
    Rate-limited to prevent abuse.
  - Auth-required: quiz/leaderboard, quiz/submit-score (scores are tied to authenticated users).
"""

from flask import request, current_app
from flask_login import current_user

from app.utils.api.api_pagination import validate_pagination_params
from app.utils.mobile.idempotency import claim_idempotency
from app.utils.mobile.mobile_auth import mobile_auth_required, mobile_public
from app.utils.mobile.mobile_validation import json_object, validation_errors_as_mobile
from app.utils.security.rate_limiting import mobile_rate_limit
from app import db
from app.utils.mobile.mobile_responses import (
    mobile_ok,
    mobile_bad_request,
    mobile_server_error,
    mobile_paginated,
    mobile_not_found,
    mobile_created,
    mobile_error,
)
from app.utils.database.transactions import request_transaction_rollback
from app.utils.database.sql_utils import safe_ilike_pattern
from app.utils.branding.sector_logo_urls import country_ns_logo_url, sector_logo_url
from app.routes.api.mobile import mobile_bp
# Handlers for plugin-owned routes come from BasePlugin.get_mobile_handlers().


def _plugin_mobile_call(name, *args, **kwargs):
    """Call mobile handler ``name`` offered by an active plugin (``BasePlugin.get_mobile_handlers``).

    Returns None when no active plugin provides it.
    """
    manager = getattr(current_app, 'plugin_manager', None)
    handler = manager.get_mobile_handler(name) if manager is not None else None
    if handler is None:
        return None
    return handler(*args, **kwargs)


def _plugin_mobile_response(name, *args, **kwargs):
    """Response of plugin mobile handler ``name``, or 404 while the owning plugin is inactive."""
    manager = getattr(current_app, 'plugin_manager', None)
    handler = manager.get_mobile_handler(name) if manager is not None else None
    if handler is None:
        return mobile_not_found('This data is not available.')
    return handler(*args, **kwargs)


@mobile_bp.route('/data/countrymap', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def countrymap():
    """Country map data for the mobile shell.

    Intentionally public and rate-limited. ``GET /api/v1/countrymap`` stays behind
    an API key or session because that prefix is the integration API.
    """
    from app.services import CountryService

    locale = request.args.get('locale', 'en')
    countries = CountryService.get_all_with_national_societies(ordered=True).all()

    items = []
    for c in countries:
        name = c.name
        if locale != 'en' and hasattr(c, f'name_{locale}'):
            name = getattr(c, f'name_{locale}', None) or c.name
        ns = c.primary_national_society
        items.append({
            'id': c.id,
            'name': name,
            'iso2': getattr(c, 'iso2', None),
            'iso3': getattr(c, 'iso3', None),
            'region': getattr(c, 'region', None),
            'national_society_name': ns.name if ns else None,
            'logo_url': country_ns_logo_url(ns, getattr(c, 'iso3', None)),
        })

    return mobile_ok(data={'countries': items}, meta={'total': len(items)})


@mobile_bp.route('/data/sectors-subsectors', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def sectors_subsectors():
    """List sectors and nested subsectors (same shape as /api/v1/sectors-subsectors)."""
    from app.models import Sector, SubSector

    sectors = Sector.query.filter_by(is_active=True).order_by(
        Sector.display_order, Sector.name
    ).all()

    sector_ids = [s.id for s in sectors]
    all_subsectors = (
        SubSector.query
        .filter(SubSector.sector_id.in_(sector_ids), SubSector.is_active == True)  # noqa: E712
        .order_by(SubSector.display_order, SubSector.name)
        .all()
    ) if sector_ids else []
    subsectors_by_sector: dict = {}
    for ss in all_subsectors:
        subsectors_by_sector.setdefault(ss.sector_id, []).append(ss)

    sectors_data = []
    for sector in sectors:
        subsectors = subsectors_by_sector.get(sector.id, [])

        subsectors_data = []
        for subsector in subsectors:
            multilingual_subsector_names = (
                subsector.name_translations
                if isinstance(getattr(subsector, 'name_translations', None), dict)
                else {}
            )
            subsectors_data.append({
                'id': subsector.id,
                'name': subsector.name,
                'description': subsector.description,
                'display_order': subsector.display_order,
                'multilingual_names': multilingual_subsector_names,
                'sector_id': subsector.sector_id,
            })

        multilingual_sector_names = (
            sector.name_translations
            if isinstance(getattr(sector, 'name_translations', None), dict)
            else {}
        )

        sectors_data.append({
            'id': sector.id,
            'name': sector.name,
            'description': sector.description,
            'display_order': sector.display_order,
            'logo_url': sector_logo_url(sector, external=True, via_api=True),
            'icon_class': sector.icon_class,
            'multilingual_names': multilingual_sector_names,
            'subsectors': subsectors_data,
        })

    return mobile_ok(data={'sectors': sectors_data})


@mobile_bp.route('/data/indicator-bank', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def public_indicator_bank():
    """Public indicator bank listing (mirrors /api/v1/indicator-bank)."""
    from app.services.indicators.bank_service import IndicatorBankFilters, get_indicator_list

    page, per_page = validate_pagination_params(
        request.args, default_per_page=500, max_per_page=2000
    )
    filters = IndicatorBankFilters(
        search=request.args.get('search', default='', type=str).strip(),
        indicator_type=request.args.get('type', default='', type=str).strip(),
        sector=request.args.get('sector', default='', type=str).strip(),
        sub_sector=request.args.get('sub_sector', default='', type=str).strip(),
        emergency=request.args.get('emergency', default='', type=str).strip(),
        archived=request.args.get('archived', default=None),
        sector_id=request.args.get('sector_id', type=int),
    )
    items, total, page_out, per_page_out = get_indicator_list(
        filters, page=page, per_page=per_page
    )
    result = mobile_paginated(
        items=items,
        total=total,
        page=page_out or page,
        per_page=per_page_out or per_page,
    )
    # Large, rarely-changing public payload: ETag + Cache-Control (304 when the client copy is current).
    from app.utils.api.api_helpers import public_cacheable

    response = result[0] if isinstance(result, tuple) else result
    return public_cacheable(response, max_age=300, stale_while_revalidate=60)


@mobile_bp.route('/data/indicator-bank/<int:indicator_id>', methods=['GET'])
@mobile_rate_limit(requests_per_minute=120)
@mobile_public
def public_indicator_detail(indicator_id):
    """Single indicator detail (public) — fully localized."""
    from app.models import IndicatorBank
    from app.services.indicators.bank_service import serialize_indicator_list

    indicator = IndicatorBank.query.get(indicator_id)
    if not indicator:
        return mobile_not_found('Indicator not found')

    indicator_data = serialize_indicator_list([indicator])[0]
    return mobile_ok(data={'indicator': indicator_data})


@mobile_bp.route('/data/indicator-suggestions', methods=['POST'])
@mobile_rate_limit(requests_per_minute=5, shared=True)
@validation_errors_as_mobile
@mobile_public
def submit_indicator_suggestion():
    """Submit an indicator suggestion (same JSON body as POST /api/v1/indicator-suggestions).

    Anonymous by design (the app offers it before login), so abuse controls are layered:
    shared-store rate limit, strict payload validation and size caps, DB-backed per-email and
    global caps, and an optional reCAPTCHA token (``token``) when
    ``MOBILE_SUGGESTION_REQUIRE_CAPTCHA`` is enabled.
    """
    from app.services.indicators.suggestion_service import persist_suggestion
    from app.utils.indicators.suggestion_intake import (
        SuggestionValidationError,
        suggestion_throttle_error,
        validate_suggestion_payload,
    )

    # Malformed / non-object JSON -> 400 INVALID_JSON (never treated as an empty body).
    data = json_object()

    # A retried submit (flaky network) must not create the suggestion and send the mails twice.
    claim = claim_idempotency('indicator-suggestion')
    if claim.replay is not None:
        return claim.replay

    try:
        if current_app.config.get('MOBILE_SUGGESTION_REQUIRE_CAPTCHA'):
            from app.routes.api.indicator_bank_compat import _verify_recaptcha

            token = data.get('token')
            if not isinstance(token, str) or not _verify_recaptcha(token):
                claim.release()
                return mobile_bad_request('reCAPTCHA validation failed')

        try:
            values = validate_suggestion_payload(data)
        except SuggestionValidationError as validation_error:
            claim.release()
            return mobile_bad_request(validation_error.public_message)

        throttle_message = suggestion_throttle_error(values['submitter_email'])
        if throttle_message:
            claim.release()
            return mobile_error(throttle_message, 429, error_code='RATE_LIMIT_EXCEEDED', retry_after=3600)

        # Row + notification mails live in the shared service (also used by POST /api/v1/indicator-suggestions).
        suggestion = persist_suggestion(values)

        return claim.finish(mobile_created(
            data={'suggestion_id': suggestion.id},
            message='Suggestion submitted successfully',
        ))
    except Exception as e:
        claim.release()
        current_app.logger.error('submit_indicator_suggestion: %s', e, exc_info=True)
        request_transaction_rollback()
        return mobile_server_error()


def _mobile_require_json_keys(data, keys):
    """Like require_json_keys for mobile: return mobile_bad_request or None."""
    if not isinstance(data, dict):
        return mobile_bad_request('Invalid request body.')
    missing = [k for k in keys if k not in data or data[k] is None]
    if missing:
        return mobile_bad_request(f"Missing required: {', '.join(missing)}")
    return None


@mobile_bp.route('/data/quiz/leaderboard', methods=['GET'])
@mobile_auth_required
@mobile_rate_limit(requests_per_minute=60)
def quiz_leaderboard():
    """Quiz leaderboard (mirrors /api/v1/quiz/leaderboard).

    Scores are stored on ``User.quiz_score`` (additive total per user), not a
    separate per-attempt table.
    """
    from app.services.public.quiz_service import clamp_leaderboard_limit, get_leaderboard

    items = get_leaderboard(clamp_leaderboard_limit(request.args.get('limit')))

    return mobile_ok(data={'leaderboard': items}, meta={'total': len(items)})


@mobile_bp.route('/data/periods', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_periods():
    """Distinct FDRS period names, newest first (mobile replacement for /api/v1/periods).

    Query params:
      - template_id (optional, default 21 — FDRS): scope to a specific form template
      - country_id (optional): scope to one country's assignments/submissions
    """
    from app.utils.indicators.data_quality_constants import FDRS_TEMPLATE_ID

    template_id = request.args.get('template_id', FDRS_TEMPLATE_ID, type=int)
    country_id = request.args.get('country_id', type=int)

    try:
        names = _plugin_mobile_call('campaign_period_names', template_id, country_id)
        return mobile_ok(data={'periods': names or []})
    except Exception as e:
        current_app.logger.error('mobile_periods: %s', e, exc_info=True)
        return mobile_ok(data={'periods': []})


@mobile_bp.route('/data/fdrs-overview', methods=['GET'])
@mobile_rate_limit(requests_per_minute=30)
@mobile_public
def mobile_fdrs_overview():
    """Pre-aggregated FDRS indicator totals per country (mobile-optimised)."""
    return _plugin_mobile_response('fdrs_overview')


@mobile_bp.route('/data/fdrs-reach-indicators', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_fdrs_reach_indicators():
    """People-reached indicators grouped by sector (home map chips)."""
    return _plugin_mobile_response('reach_indicators')


@mobile_bp.route('/data/offline-home', methods=['GET'])
@mobile_rate_limit(requests_per_minute=6)
@mobile_public
def mobile_offline_home():
    """All home-map indicators and periods, for the offline cache."""
    return _plugin_mobile_response('offline_home')


@mobile_bp.route('/data/offline-countries', methods=['GET'])
@mobile_rate_limit(requests_per_minute=4)
@mobile_public
def mobile_offline_countries():
    """Country list, every country profile, and active operations, for the offline cache."""
    return _plugin_mobile_response('offline_countries')


@mobile_bp.route('/data/country-profile/<iso3>', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_country_profile(iso3):
    """Public country profile (key figures, indicator series, cover images, documents)."""
    return _plugin_mobile_response('country_profile', iso3)


@mobile_bp.route('/data/go-documents', methods=['GET'])
@mobile_rate_limit(requests_per_minute=4)
@mobile_public
def mobile_go_documents_all():
    """GO document lists for every country, one response."""
    return _plugin_mobile_response('go_documents_all')


@mobile_bp.route('/data/country-profile/<iso3>/go-documents', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_country_go_documents(iso3):
    """Public GO emergency appeals, operations updates and situation reports for one country."""
    return _plugin_mobile_response('country_go_documents', iso3)


@mobile_bp.route('/data/country-profile/<iso3>/operations', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_country_operations(iso3):
    """Active GO emergencies for one country (counts, funding, and operations)."""
    return _plugin_mobile_response('country_operations', iso3)


@mobile_bp.route('/data/country-profile/<iso3>/international', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_country_international(iso3):
    """International bilateral support for one country (PNS outbound or host inbound)."""
    return _plugin_mobile_response('country_international', iso3)


@mobile_bp.route('/data/country-profile/<iso3>/projects', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_country_projects(iso3):
    """Active projects for one country (NSD and other portfolios). Public fields only."""
    return _plugin_mobile_response('country_projects', iso3)


@mobile_bp.route('/data/region-profile/<slug>', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_region_profile(slug):
    """Public regional analysis (summed key indicators and top countries)."""
    return _plugin_mobile_response('region_profile', slug)


@mobile_bp.route('/data/region-profile/<slug>/operations', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def mobile_region_operations(slug):
    """Active GO operations for one region (counts, funding, and countries)."""
    return _plugin_mobile_response('region_operations', slug)


@mobile_bp.route('/data/disaggregation-overview', methods=['GET'])
@mobile_rate_limit(requests_per_minute=30)
@mobile_public
def mobile_disaggregation_overview():
    """Pre-aggregated sex/age/regional/country disaggregation breakdown for mobile analytics.

    Figures come from the published snapshot (never the live editable value) and only
    from form items marked privacy=public. Anonymous callers receive global + regional
    aggregates only. Authenticated organization users (IFRC staff, focal points with
    country access, data-explore RBAC) may receive per-country breakdowns scoped to
    their permitted countries.

    Query params:
      - indicator_bank_id (optional, default 729 — people reached)
      - template_id (optional, default 21 — FDRS)
      - period_name (optional): filter to one reporting period
      - country_id (optional, org users only): filter to one country
      - locale (optional, default 'en'): localized country names
    """
    return _plugin_mobile_response('disaggregation_overview')


def _serialize_public_resource(r, *, locale: str, base_url: str, storage) -> dict:
    """Build the public JSON object for one Resource row (mobile /data/resources)."""
    from app.utils.http.external_url_validation import is_youtube_url, safe_resource_external_url

    title = r.get_title(locale)
    description = r.get_description(locale)

    def _link_for(lang: str) -> str | None:
        tr = r.get_translation(lang)
        if tr is None:
            return None
        raw = getattr(tr, "external_url", None)
        if not isinstance(raw, str):
            return None
        return safe_resource_external_url(raw)

    def _resolve_locale(get_path_attr):
        """Return language code for the first lang with a real file."""
        for lang in ([locale] if locale == 'en' else [locale, 'en']):
            tr = r.get_translation(lang)
            if not tr:
                continue
            rel = getattr(tr, get_path_attr, None)
            if rel and storage.exists(storage.RESOURCES, rel):
                return lang
        return None

    locale_translation = r.get_translation(locale)
    locale_has_file = bool(
        locale_translation
        and locale_translation.file_relative_path
        and storage.exists(storage.RESOURCES, locale_translation.file_relative_path)
    )
    locale_link = _link_for(locale)
    # A video in the requested language is the thing to open. Do not fall back
    # to another language's PDF and hide the link.
    if locale_link and not locale_has_file:
        file_locale = None
        external_url = locale_link
    else:
        file_locale = _resolve_locale('file_relative_path')
        external_url = locale_link or (None if locale == 'en' else _link_for('en'))
    thumb_locale = _resolve_locale('thumbnail_relative_path')

    file_url = (
        f"{base_url}/resources/download/{r.id}/{file_locale}"
        if file_locale else None
    )
    thumbnail_url = (
        f"{base_url}/resources/thumbnail/{r.id}/{thumb_locale}"
        if thumb_locale else None
    )

    sub = r.resource_subcategory
    sub_payload = None
    if sub is not None:
        sub_payload = {
            'id': sub.id,
            'name': sub.name,
            'display_order': sub.display_order,
        }

    return {
        'id': r.id,
        'title': title,
        'description': description,
        'resource_type': r.resource_type,
        'publication_date': r.publication_date.isoformat() if r.publication_date else None,
        'created_at': r.created_at.isoformat() if r.created_at else None,
        'file_url': file_url,
        'external_url': external_url,
        'is_video': bool(external_url and not file_url and is_youtube_url(external_url)),
        'thumbnail_url': thumbnail_url,
        'available_languages': r.get_available_languages(),
        'file_languages': [
            t.language_code
            for t in r.translations
            if t.has_uploaded_document
        ],
        'subcategory': sub_payload,
    }


@mobile_bp.route('/data/resources', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def public_resources():
    """Paginated public resources/publications listing (no JWT required; rate-limited).

    Query params:
      - page, per_page: pagination (default 20, max 100)
      - search: filter by title
      - type: filter by resource_type ('publication' | 'resource' | 'document' | 'other')
      - locale: language code for title/description (default 'en')
      - grouped: when ``true`` and ``search`` is empty, return ``data.sections`` instead
        of a flat list — each section is a subgroup with its resources (global sort preserved).
        Response is capped (see ``meta.max_resources``) so the payload stays bounded.
    """
    from sqlalchemy.orm import joinedload
    from app.models.documents import Resource, ResourceSubcategory

    page, per_page = validate_pagination_params(
        request.args, default_per_page=20, max_per_page=100
    )
    search = request.args.get('search', '').strip()
    resource_type = request.args.get('type', '').strip()
    locale = (request.args.get('locale', 'en') or 'en').strip().lower()
    grouped_raw = (request.args.get('grouped', '') or '').strip().lower()
    grouped = grouped_raw in ('1', 'true', 'yes')

    filtered = Resource.query.options(joinedload(Resource.resource_subcategory))
    if search:
        filtered = filtered.filter(Resource.default_title.ilike(safe_ilike_pattern(search)))
    if resource_type:
        filtered = filtered.filter(Resource.resource_type == resource_type)

    sorted_q = filtered.order_by(
        Resource.publication_date.desc(),
        Resource.created_at.desc(),
    )

    base_url = request.host_url.rstrip('/')
    from app.services.platform import storage_service as storage

    if grouped and not search:
        max_resources = 400
        total_in_db = filtered.count()
        rows = sorted_q.limit(max_resources).all()
        subcategories = (
            ResourceSubcategory.query.order_by(
                ResourceSubcategory.display_order.asc(),
                ResourceSubcategory.name.asc(),
            ).all()
        )
        known_ids = {s.id for s in subcategories}
        buckets = {sid: [] for sid in known_ids}
        uncategorized: list = []

        for r in rows:
            item = _serialize_public_resource(r, locale=locale, base_url=base_url, storage=storage)
            sid = r.resource_subcategory_id
            if sid and sid in known_ids:
                buckets[sid].append(item)
            else:
                uncategorized.append(item)

        sections = []
        for s in subcategories:
            items = buckets.get(s.id) or []
            if not items:
                continue
            sections.append({
                'subcategory': {
                    'id': s.id,
                    'name': s.name,
                    'display_order': s.display_order,
                },
                'resources': items,
            })
        if uncategorized:
            sections.append({
                'subcategory': None,
                'resources': uncategorized,
            })

        return mobile_ok(
            data={'sections': sections},
            meta={
                'mode': 'grouped',
                'total_resources': total_in_db,
                'returned_resources': len(rows),
                'max_resources': max_resources,
                'capped': len(rows) >= max_resources and total_in_db > len(rows),
            },
        )

    paginated = sorted_q.paginate(page=page, per_page=per_page, error_out=False)
    items = [
        _serialize_public_resource(r, locale=locale, base_url=base_url, storage=storage)
        for r in paginated.items
    ]

    return mobile_paginated(
        items=items,
        total=paginated.total,
        page=paginated.page,
        per_page=paginated.per_page,
    )


@mobile_bp.route('/data/unified-planning-config', methods=['GET'])
@mobile_rate_limit(requests_per_minute=60)
@mobile_public
def unified_planning_config():
    """Public config for unified planning documents: appeals API URL and type IDs."""
    return _plugin_mobile_response('unified_planning_config')


@mobile_bp.route('/data/unified-planning-documents', methods=['GET'])
@mobile_rate_limit(requests_per_minute=10)
@mobile_public
def unified_planning_documents():
    """Visible IFRC PublicSiteAppeals rows (Plan, Mid-Year Report, Annual Report).

    Query: ``typeLabels`` (repeatable and/or comma-separated ids or labels). Default: all three
    types. Credentials stay on the server. 10 requests/min per client.
    """
    from app.services.content import ifrc_appeals_proxy as proxy
    from app.utils.api.api_helpers import public_cacheable

    try:
        type_ids = proxy.parse_type_ids(request.args.getlist('typeLabels'))
        documents = proxy.fetch_appeal_documents(type_ids)
    except proxy.AppealsProxyError as exc:
        return mobile_error(exc.public_message, exc.status, error_code=exc.code)

    result = mobile_ok(data={'documents': documents})
    response = result[0] if isinstance(result, tuple) else result
    return public_cacheable(response, max_age=300, stale_while_revalidate=60)


@mobile_bp.record_once
def _alias_unified_planning_documents_endpoint(state):
    """Tests and scanners look up ``mobile.unified_planning_documents`` (blueprint is ``mobile_api``)."""
    view = state.app.view_functions.get(f'{state.blueprint.name}.unified_planning_documents')
    if view is not None:
        state.app.view_functions.setdefault('mobile.unified_planning_documents', view)


@mobile_bp.route('/data/unified-planning-thumbnail', methods=['GET', 'POST'])
@mobile_rate_limit(requests_per_minute=120)
@mobile_public
def unified_planning_thumbnail():
    """Return a small JPEG of the PDF first page for unified-planning grid tiles."""
    return _plugin_mobile_response('unified_planning_thumbnail')


@mobile_bp.route('/data/quiz/submit-score', methods=['POST'])
@mobile_rate_limit(requests_per_minute=10)
@mobile_auth_required
@validation_errors_as_mobile
def submit_quiz_score():
    """Submit a quiz score (mirrors /api/v1/quiz/submit-score).

    Points are added to the authenticated user's ``User.quiz_score`` (same shared service as
    the session-based v1 endpoint). The client should send only ``score`` (an integer 0-100,
    ``bool`` rejected; at most ``QUIZ_MAX_SUBMISSIONS_PER_DAY`` submissions a day); identity comes
    from the JWT. Send an ``Idempotency-Key`` header so a retried request is not counted twice.
    """
    from app.services.public.quiz_service import QuizScoreError, add_quiz_points, validate_quiz_score

    data = json_object()
    score = data.get('score')
    try:
        validate_quiz_score(score)
    except QuizScoreError as exc:
        return mobile_error(exc.public_message, exc.status, error_code=exc.code)

    claim = claim_idempotency('quiz-score')
    if claim.replay is not None:
        return claim.replay

    try:
        user = current_user
        try:
            result = add_quiz_points(user, score)
        except QuizScoreError as exc:
            claim.release()
            return mobile_error(exc.public_message, exc.status, error_code=exc.code)
        return claim.finish(mobile_ok(message='Score submitted', data=result))
    except Exception as e:
        claim.release()
        current_app.logger.error("submit_quiz_score: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()
