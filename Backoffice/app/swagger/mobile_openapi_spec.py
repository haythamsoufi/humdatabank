"""
OpenAPI 3.0 specification for the Flutter-facing ``/api/mobile/v1`` API.

Paths, methods, path parameters and the auth mode come from the live url map via the
shared scanner in ``route_spec`` (``build_paths(..., prefix=MOBILE_API_PREFIX)``), so a new
``@mobile_bp.route`` shows up here without a manual edit. A mobile view is:

* **authenticated** when ``mobile_auth_required`` marked it (``_ep_auth`` of ``user`` or ``rbac``).
  That decorator accepts a Bearer mobile JWT *or* a logged-in session cookie.
* **public** otherwise (public reference data, plus the token-minting routes that carry their own
  credentials in the body).

The error envelope, pagination meta and 429 + ``Retry-After`` behaviour are documented in
``components``.
"""
from __future__ import annotations

from typing import Dict

from app.swagger.openapi_spec import (
    RESPONSE_ENVELOPES_NOTE,
    VERSIONING_NOTE,
    _components,
    _contact,
    _org_name,
    too_many_requests,
    with_shared_headers,
)
from app.swagger.route_spec import MOBILE_API_PREFIX, build_paths

_REF = "#/components/"

# First path segment (or first two for /admin) -> (tag, description).
_MOBILE_TAGS = (
    ("/admin/users", ("Admin: users", "User management (RBAC `admin.users.*`).")),
    ("/admin/access-requests", ("Admin: access requests", "Country access requests (RBAC `admin.access_requests.*`).")),
    ("/admin/analytics", ("Admin: analytics", "Dashboard stats, login/session logs, audit trail (RBAC `admin.analytics.view`, `admin.audit.view`).")),
    ("/admin/notifications", ("Admin: analytics", "Dashboard stats, login/session logs, audit trail (RBAC `admin.analytics.view`, `admin.audit.view`).")),
    ("/admin/content", ("Admin: content", "Templates, assignments, documents, resources, indicator bank and translations management.")),
    ("/admin/org", ("Admin: organization", "Organizational structure lookups (RBAC `admin.organization.manage`).")),
    ("/auth", ("Auth", "Token issue/refresh, session exchange, OAuth code exchange, logout, password and profile.")),
    ("/notifications", ("Notifications", "In-app notifications and preferences for the signed-in user.")),
    ("/devices", ("Devices", "Push device registration and heartbeat.")),
    ("/diagnostics", ("Diagnostics", "Audit-only client error reports.")),
    ("/analytics", ("Analytics", "Client analytics events (screen views).")),
    ("/data", ("Public data", "Reference and country data. Most routes are public and rate-limited; quiz routes require sign-in.")),
    ("/templates", ("Templates", "Template structure and field resolution for form entry.")),
    ("/user/dashboard", ("User dashboard", "Home dashboard, activities and offline entities for the signed-in user.")),
    ("/user/entity-documents", ("Entity documents", "Documents attached to the user's entities.")),
)


def mobile_tag_for(path: str) -> str:
    for prefix, (name, _description) in _MOBILE_TAGS:
        if path == prefix or path.startswith(prefix + "/"):
            return name
    return "Mobile"


def _tag_definitions(used) -> list:
    descriptions = {"Mobile": "Mobile API routes."}
    for _prefix, (name, description) in _MOBILE_TAGS:
        descriptions.setdefault(name, description)
    return [{"name": name, "description": descriptions.get(name) or f"{name} endpoints."} for name in sorted(set(used))]


# Routes that are public in the url map (no ``mobile_auth_required``) but are not free-for-all.
_SELF_AUTH_NOTES: Dict[str, str] = {
    "POST /auth/token": "Credentials are in the body (email + password); returns an access/refresh token pair.",
    "POST /auth/refresh": "Authenticated by the refresh token in the body, not by a Bearer header.",
    "POST /auth/logout": "Takes the refresh token in the body; works without a Bearer header.",
    "POST /auth/oauth/exchange": "Trades a one-time OAuth/PKCE authorization code (and verifier) for a token pair.",
}


# Additive writes that honour ``Idempotency-Key`` (app/utils/mobile/idempotency.py):
# operation -> (success status, what a duplicate would have done).
_IDEMPOTENT_WRITES: Dict[str, tuple] = {
    "POST /data/quiz/submit-score": ("200", "add the quiz points twice"),
    "POST /data/indicator-suggestions": ("201", "create the suggestion and send its notification mails twice"),
    "POST /admin/notifications/send": ("200", "notify every recipient twice"),
}


def _idempotency_overlay(success_status: str, duplicate_effect: str) -> dict:
    return {
        "parameters": [{"$ref": f"{_REF}parameters/IdempotencyKey"}],
        "responses": {
            success_status: {
                "description": "Success. A replay of an earlier request with the same `Idempotency-Key` returns the stored response with `Idempotency-Replayed: true`.",
                "headers": {"Idempotency-Replayed": {"$ref": f"{_REF}headers/IdempotencyReplayed"}},
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/MobileSuccess"}}},
            },
            "409": {"$ref": f"{_REF}responses/IdempotencyInProgress"},
        },
        "description_extra": (
            "Idempotency: send a stable `Idempotency-Key` (generate it once per user action and reuse it on every retry) "
            f"so a retry after a lost response does not {duplicate_effect}. Keys are per user and per operation and kept "
            "for 24 hours. A duplicate of a finished request gets the stored response (`Idempotency-Replayed: true`); a "
            "duplicate while the first is still running gets `409 IDEMPOTENCY_IN_PROGRESS` (retry shortly); a first "
            "request that failed releases the key. The header is optional."
        ),
    }


def _error_responses(*statuses: str) -> dict:
    refs = {
        "401": "Unauthorized",
        "403": "Forbidden",
        "404": "NotFound",
        "429": "TooManyRequests",
        "500": "ServerError",
    }
    return {status: {"$ref": f"{_REF}responses/{refs[status]}"} for status in statuses}


def _gone_translation_id_overlay() -> dict:
    return {
        "deprecated": True,
        "summary": "Update a translation by id (removed, use the msgid endpoint)",
        "x-replace-responses": True,
        "responses": {
            "410": {
                "description": "Always. Catalog strings have no numeric id; `error_code` is `USE_MSGID_ENDPOINT`.",
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/Error"}}},
            },
            **_error_responses("401", "403", "429", "500"),
        },
        "description_extra": (
            "Retired. Use `POST|PUT /admin/content/translations` with `{\"msgid\": \"...\", \"translations\": {\"<lang>\": \"...\"}}`."
        ),
    }


def _translation_update_overlay() -> dict:
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/TranslationUpdateRequest"}}},
        },
        "responses": {
            "200": {
                "description": "Updated (or `No changes` when every text was already stored).",
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/TranslationUpdateResponse"}}},
            },
            "404": {"$ref": f"{_REF}responses/NotFound"},
        },
        "description_extra": (
            "Keyed by `msgid` (gettext source text; never trimmed). `translations` maps a language code to the new text. "
            "The source language `en` is read-only and ignored. Placeholders (`%(name)s`, `{0}`) must match the source "
            "string, otherwise 400. Unknown language, over-long text (msgid 2000, text 5000 characters) or an empty "
            "`translations` object is 400; an unknown msgid is 404. Single-language shorthand: `{\"msgid\", \"locale\", \"msgstr\"}`."
        ),
    }


def _unified_planning_documents_overlay() -> dict:
    return {
        "parameters": [{
            "name": "typeLabels",
            "in": "query",
            "required": False,
            "style": "form",
            "explode": True,
            "description": (
                "Document types to return. Repeatable (`typeLabels=Plan&typeLabels=AR`) and/or comma-separated "
                "(`typeLabels=1851,10009`). Each entry is a numeric type id (`1851`, `10009`, `10011`) or a label "
                "(`Plan`, `Mid-Year Report`, `MYR`, `Annual Report`, `AR`). At most 10 entries; none means all three "
                "types. Anything else is 400."
            ),
            "schema": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 40}},
            "example": ["Plan", "AR"],
        }],
        "responses": {
            "200": {
                "description": "The visible IFRC appeal rows. Cached for 5 minutes (`Cache-Control`, `ETag`); a matching `If-None-Match` gets 304.",
                "headers": {
                    "ETag": {"description": "Content hash of the body.", "schema": {"type": "string"}},
                    "Cache-Control": {"description": "`public, max-age=300, stale-while-revalidate=60`.", "schema": {"type": "string"}},
                },
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/UnifiedPlanningDocuments"}}},
            },
            "304": {"description": "Not modified (the `If-None-Match` ETag matches). Empty body."},
            "502": {
                "description": "IFRC GO is unreachable, rejected the credentials or returned an invalid answer (`error_code: UPSTREAM_ERROR`). A stale copy (up to 1 hour) is served instead when one exists.",
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/Error"}}},
            },
            "503": {
                "description": "The backend has no `IFRC_API_USER` / `IFRC_API_PASSWORD` configured (`error_code: SERVICE_UNAVAILABLE`).",
                "content": {"application/json": {"schema": {"$ref": f"{_REF}schemas/Error"}}},
            },
        },
        "description_extra": (
            "The app holds no IFRC credentials: the backend calls IFRC GO (`PublicSiteAppeals`) with `IFRC_API_USER` / "
            "`IFRC_API_PASSWORD`, drops hidden rows and returns `{success, data: {documents: [...]}}`. Public, limited to "
            "10 requests per minute per client (429 with `Retry-After`)."
        ),
    }


def _overlays() -> dict:
    overlays: Dict[str, dict] = {key: {"description_extra": note} for key, note in _SELF_AUTH_NOTES.items()}
    for key, (status, effect) in _IDEMPOTENT_WRITES.items():
        overlays[key] = _idempotency_overlay(status, effect)
    update = _translation_update_overlay()
    overlays["POST /admin/content/translations"] = update
    overlays["PUT /admin/content/translations"] = update
    overlays["POST /admin/content/translations/{translation_id}"] = _gone_translation_id_overlay()
    overlays["GET /data/unified-planning-documents"] = _unified_planning_documents_overlay()
    return overlays


def _mobile_components() -> dict:
    components = _components()
    components["securitySchemes"] = {
        "MobileBearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": (
                "Mobile access token from `POST /auth/token` (or `POST /auth/oauth/exchange`). "
                "On 401 use the refresh token (`POST /auth/refresh`)."
            ),
        },
        "SessionAuth": {
            "type": "apiKey",
            "in": "cookie",
            "name": "session",
            "description": (
                "`mobile_auth_required` also accepts a logged-in Flask session cookie (WebView, "
                "`POST /auth/exchange-session`). Session-cookie writes need `X-Mobile-Auth` or a CSRF token."
            ),
        },
    }
    schemas = components["schemas"]
    # The Error schema in this document is the mobile envelope, not the /api/v1 one.
    schemas["Error"] = {
        "type": "object",
        "description": (
            "The one mobile error envelope. `error` and `message` always carry the same text; clients read "
            "either. `error_code` is always a string. A 429 also sets a `Retry-After` header and repeats "
            "the value as `retry_after` in the body."
        ),
        "properties": {
            "success": {"type": "boolean", "example": False},
            "error": {"type": "string", "example": "Authentication required. Please log in."},
            "message": {"type": "string", "example": "Authentication required. Please log in."},
            "error_code": {
                "type": "string",
                "example": "AUTH_REQUIRED",
                "description": "e.g. AUTH_REQUIRED, FORBIDDEN, NOT_FOUND, VALIDATION_ERROR, RATE_LIMIT_EXCEEDED, APP_UPDATE_REQUIRED, SERVER_ERROR.",
            },
            "request_id": {"type": "string"},
            "retry_after": {"type": "integer", "description": "Seconds; present on 429."},
        },
        "required": ["success", "error", "error_code"],
    }
    schemas["MobileMeta"] = {
        "type": "object",
        "description": "Pagination `meta` on list responses (one shape on every paginated mobile route).",
        "properties": {
            "total": {"type": "integer"},
            "page": {"type": "integer"},
            "per_page": {"type": "integer"},
            "total_pages": {"type": "integer"},
        },
    }
    schemas["MobileSuccess"] = {
        "type": "object",
        "description": "Success envelope: `{success: true, data?, meta?, message?}` plus route-specific extra keys.",
        "properties": {
            "success": {"type": "boolean", "example": True},
            "data": {},
            "meta": {"$ref": "#/components/schemas/MobileMeta"},
            "message": {"type": "string"},
        },
        "required": ["success"],
    }
    # Per-resource v1 schemas (Country, Indicator, ...) do not describe mobile payloads.
    for name in ("Country", "Indicator", "Template", "Submission", "Pagination"):
        schemas.pop(name, None)
    components["parameters"] = {
        "PageParam": components["parameters"]["PageParam"],
        "PerPageParam": {
            "name": "per_page",
            "in": "query",
            "description": "Page size. Default 20, hard cap 100 on mobile list routes.",
            "required": False,
            "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
        },
    }
    components["responses"]["Unauthorized"]["description"] = (
        "Missing, invalid or expired Bearer token and no session cookie (`error_code: AUTH_REQUIRED`). "
        "Use the refresh token."
    )
    components["responses"]["Forbidden"]["description"] = "Signed in, but the RBAC permission is missing (`error_code: FORBIDDEN`)."
    components["responses"]["TooManyRequests"] = too_many_requests("#/components/schemas/Error")
    components["responses"]["UpgradeRequired"] = {
        "description": (
            "The `X-App-Version` header is below the configured minimum (`error_code: APP_UPDATE_REQUIRED`), or "
            "missing while the server requires it (`APP_VERSION_REQUIRED`). The app must be updated."
        ),
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
    }
    components["responses"]["IdempotencyInProgress"] = {
        "description": (
            "A request with this `Idempotency-Key` is still being processed (`error_code: IDEMPOTENCY_IN_PROGRESS`). "
            "Retry shortly with the same key."
        ),
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
    }
    components["parameters"]["IdempotencyKey"] = {
        "name": "Idempotency-Key",
        "in": "header",
        "required": False,
        "description": (
            "Opaque client token, 8-128 characters of letters, digits and `. _ : -` (a UUID works). Generate it once "
            "per user action and reuse it on retries. Another format is 400 `INVALID_IDEMPOTENCY_KEY`."
        ),
        "schema": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9._:\\-]{8,128}$"},
    }
    components["parameters"]["AppVersion"] = {
        "name": "X-App-Version",
        "in": "header",
        "required": False,
        "description": (
            "The app's version (`1.4.2` or Flutter's `1.4.2+37`). Below the configured minimum the server answers "
            "426 `APP_UPDATE_REQUIRED`; a missing or unparsable value is allowed unless the server sets "
            "`MOBILE_REQUIRE_APP_VERSION_HEADER` (then 426 `APP_VERSION_REQUIRED`)."
        ),
        "schema": {"type": "string", "example": "1.4.2+37"},
    }
    with_shared_headers(components)
    components["headers"]["IdempotencyReplayed"] = {
        "description": "`true` when the response is the stored result of an earlier request with the same `Idempotency-Key`.",
        "schema": {"type": "string", "example": "true"},
    }
    schemas["TranslationUpdateRequest"] = {
        "type": "object",
        "required": ["msgid"],
        "properties": {
            "msgid": {"type": "string", "maxLength": 2000, "description": "The source text, exactly as listed by `GET /admin/content/translations` (not trimmed)."},
            "translations": {
                "type": "object",
                "additionalProperties": {"type": "string", "maxLength": 5000},
                "example": {"fr": "Bonjour", "ar": "مرحبا"},
                "description": "Language code -> translated text. `en` is read-only.",
            },
            "locale": {"type": "string", "description": "Single-language shorthand, together with `msgstr`."},
            "msgstr": {"type": "string", "maxLength": 5000},
        },
    }
    schemas["TranslationUpdateResponse"] = {
        "type": "object",
        "properties": {
            "success": {"type": "boolean", "example": True},
            "message": {"type": "string", "example": "Translation updated"},
            "data": {
                "type": "object",
                "properties": {
                    "msgid": {"type": "string"},
                    "updated_count": {"type": "integer"},
                    "updated_languages": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    }
    schemas["UnifiedPlanningDocuments"] = {
        "type": "object",
        "properties": {
            "success": {"type": "boolean", "example": True},
            "data": {
                "type": "object",
                "properties": {
                    "documents": {
                        "type": "array",
                        "description": "IFRC appeal rows as IFRC returns them (`BaseDirectory`, `BaseFileName`, `AppealsName`, `AppealsTypeId`, ...); hidden rows are removed.",
                        "items": {"type": "object", "additionalProperties": True},
                    },
                },
            },
        },
    }
    return components


def _success_schema_for_ok(paths: dict) -> None:
    for item in paths.values():
        for operation in item.values():
            if not isinstance(operation, dict):
                continue
            ok = (operation.get("responses") or {}).get("200")
            if ok and ok.get("content", {}).get("application/json", {}).get("schema") == {"type": "object"}:
                ok["content"]["application/json"]["schema"] = {"$ref": "#/components/schemas/MobileSuccess"}


def _apply_client_contract(paths: dict) -> None:
    """Every operation accepts ``X-App-Version`` and can answer 426; a documented 201 replaces the generic 200."""
    for item in paths.values():
        for method, operation in item.items():
            if not isinstance(operation, dict) or method not in {"get", "post", "put", "patch", "delete"}:
                continue
            parameters = operation.setdefault("parameters", [])
            version_ref = {"$ref": f"{_REF}parameters/AppVersion"}
            if version_ref not in parameters:
                parameters.append(version_ref)
            responses = operation.setdefault("responses", {})
            responses.setdefault("426", {"$ref": f"{_REF}responses/UpgradeRequired"})
            if "201" in responses and (responses.get("200") or {}).get("description") == "Success":
                del responses["200"]


def get_mobile_api_paths() -> dict:
    """OpenAPI paths relative to ``/api/mobile/v1``. Empty when there is no app context."""
    from flask import current_app, has_app_context

    if not has_app_context():
        return {}
    paths = build_paths(
        current_app._get_current_object(),
        _overlays(),
        prefix=MOBILE_API_PREFIX,
        tag_for=mobile_tag_for,
    )
    _success_schema_for_ok(paths)
    _apply_client_contract(paths)
    return paths


def _servers() -> list:
    try:
        from flask import has_request_context, request

        if has_request_context():
            origin = (request.host_url or "").rstrip("/")
            if origin:
                return [{"url": f"{origin}{MOBILE_API_PREFIX}", "description": "The server that served this page."}]
    except Exception:
        pass
    return [{"url": f"http://localhost:5000{MOBILE_API_PREFIX}", "description": "Local development"}]


def get_mobile_openapi_spec() -> dict:
    """OpenAPI 3.0 document for the routes registered on ``/api/mobile/v1``."""
    org_name = _org_name()
    paths = get_mobile_api_paths()
    used_tags = []
    for item in paths.values():
        for operation in item.values():
            if isinstance(operation, dict):
                used_tags.extend(operation.get("tags") or [])

    return {
        "openapi": "3.0.3",
        "info": {
            "title": f"{org_name} Mobile API",
            "description": (
                f"Backend API of the {org_name} Flutter app (`/api/mobile/v1`). "
                "Authenticated routes accept `Authorization: Bearer <mobile JWT>` or a logged-in session cookie; "
                "an API key is not accepted. Public data routes need no sign-in but are rate limited. "
                "Success bodies are `{success: true, data, meta?}`; errors are "
                "`{success: false, error, message, error_code}` (both `error` and `message` carry the text). "
                "Every operation can return 429 with a `Retry-After` header (and `retry_after` in the body). "
                "Clients should send `X-App-Version`; a version below the configured minimum gets 426 "
                "(`APP_UPDATE_REQUIRED`). Additive writes (quiz score, indicator suggestion, admin push) accept an "
                "`Idempotency-Key` header so retries are safe. "
                f"{RESPONSE_ENVELOPES_NOTE} {VERSIONING_NOTE} "
                "The integration API (`/api/v1`) is documented at `/api-docs/openapi.json`."
            ),
            "version": "1.0.0",
            "contact": _contact(org_name),
            "license": {"name": "Proprietary"},
        },
        "servers": _servers(),
        "tags": _tag_definitions(used_tags),
        "components": _mobile_components(),
        "paths": paths,
    }


build_mobile_openapi_spec = get_mobile_openapi_spec
