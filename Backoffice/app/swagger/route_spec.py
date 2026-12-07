"""
Build OpenAPI operations from the live Flask url map.

Paths, methods, path parameters, and authentication come from registered
``/api/v1`` routes and the ``_ep_auth`` / ``_ep_capability`` markers set by
``app.utils.auth``. Hand-written overlays (query parameters, response schemas)
are merged on top so new routes show up without a manual spec edit.

The same scanner builds the ``/api/mobile/v1`` document (``build_paths(...,
prefix=MOBILE_API_PREFIX)``): mobile views carry ``_ep_auth`` of ``user`` / ``rbac``
(set by ``mobile_auth_required``) and are public when the marker is absent.
"""
from __future__ import annotations

import inspect
import re
from typing import Any, Dict, Iterable, List, Optional

_SKIP_METHODS = frozenset({"HEAD", "OPTIONS"})
_API_PREFIX = "/api/v1"
MOBILE_API_PREFIX = "/api/mobile/v1"
_CONVERTER = re.compile(r"<(?:([^:>]+):)?([^>]+)>")
_AUTH_MENTION = re.compile(r"authentication|no auth|intentionally public|public read", re.I)

_CONVERTER_SCHEMA = {
    "int": {"type": "integer"},
    "float": {"type": "number"},
    "uuid": {"type": "string", "format": "uuid"},
    "path": {"type": "string"},
    "string": {"type": "string"},
}

# Longer OpenAPI path prefixes win over the first-segment map below.
# ``/public`` used to be one tag; split it by what the route actually returns.
_TAG_BY_PREFIX = (
    (
        "/public/documents",
        (
            "AI",
            "Public AI knowledge-base documents: search, catalog, metadata, file download, and neighboring chunk context.",
        ),
    ),
    (
        "/public/reports",
        (
            "Reports",
            "One-country report data and the HTML skeleton used to render it.",
        ),
    ),
    (
        "/public",
        (
            "Public data",
            "Unauthenticated lookups for public figures: global indicator totals, submission coverage, and resolving an indicator or country name.",
        ),
    ),
)

# First URL segment -> (tag name, tag description).
_TAG_BY_SEGMENT = {
    "countrymap": ("Countries", "Countries, national societies, and reporting periods."),
    "periods": ("Countries", "Countries, national societies, and reporting periods."),
    "nationalsocietymap": ("Countries", "Countries, national societies, and reporting periods."),
    "countries": ("Countries", "Countries, national societies, and reporting periods."),
    "indicator-bank": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "indicator-suggestions": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "sectors": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "subsectors": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "sectors-subsectors": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "common-words": ("Indicator bank", "Indicator bank, suggestions, sectors, subsectors, and common words."),
    "templates": ("Templates", "Form templates, form items, and lookup lists."),
    "form-items": ("Templates", "Form templates, form items, and lookup lists."),
    "lookup-lists": ("Templates", "Form templates, form items, and lookup lists."),
    "data": ("Data", "Submitted form data."),
    "submissions": ("Submissions", "Assigned and public form submissions."),
    "assigned-forms": ("Assignments", "Assigned forms visible to an API key."),
    "resources": ("Resources", "Published resources."),
    "embed-content": ("Resources", "Published resources."),
    "submitted-documents": ("Documents", "Submitted documents."),
    "fdrs": ("FDRS", "Published FDRS figures for a public website."),
    "nsd-funds": ("NSD funds", "NSD fund deadlines, projects, and implementation KPIs."),
    "nskeydata": ("NS key data", "Approved National Society key indicators by country and year."),
    "upr": ("UPR", "Unified Plan and Report extracts, plus the public document catalogue."),
}


def _unwrap_attr(view, name):
    seen = 0
    while view is not None and seen < 20:
        value = getattr(view, name, None)
        if value is not None:
            return value
        view = getattr(view, "__wrapped__", None)
        seen += 1
    return None


def _wrapped_functions(view) -> Iterable[Any]:
    seen = 0
    while view is not None and seen < 20:
        yield view
        view = getattr(view, "__wrapped__", None)
        seen += 1


def _has_login_required(view) -> bool:
    """True when Flask-Login's login_required (or fresh_login_required) wraps the view.

    functools.wraps copies the wrapped function's __qualname__ onto the wrapper,
    so the decorator name is not visible there. The wrapper's code object still
    lives in flask_login.
    """
    for fn in _wrapped_functions(view):
        code = getattr(fn, "__code__", None)
        if code is None:
            continue
        filename = (code.co_filename or "").replace("\\", "/")
        if code.co_name == "decorated_view" and "flask_login" in filename:
            return True
    return False


# First-party app routes. They stay on the server and out of this document:
# session helpers, browser telemetry, the form editor, and retired paths.
_OMITTED_PREFIXES = (
    "/csrf-token",
    "/platform-error",
    "/client-error",
    "/dashboard",
    "/matrix",
    "/variables",
    "/validation-questions",
    "/quiz",
    "/users",
    "/user",
    "/uploads",
    "/data/tables",
)


# Routes under an omitted prefix that nevertheless accept an API key (``_ep_auth`` of
# api_key / api_key_or_session). They serve the first-party dashboard and are deliberately
# not part of the integration contract. Every key-accepting ``/api/v1`` route must either
# be in the generated spec or be listed here (guarded by tests/api/test_api_contracts.py).
KEY_ROUTES_OMITTED_FROM_SPEC = frozenset({
    "/users",
    "/users/{user_id}",
    "/quiz/leaderboard",
})


def is_omitted_from_spec(path: str) -> bool:
    """True when a live route is not part of the public integration contract."""
    for prefix in _OMITTED_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def flask_rule_to_openapi(rule: str, prefix: str = _API_PREFIX) -> str:
    """``/api/v1/indicator-bank/<int:indicator_id>`` -> ``/indicator-bank/{indicator_id}``."""
    path = rule
    if path.startswith(prefix):
        path = path[len(prefix):] or "/"
    path = _CONVERTER.sub(lambda match: "{" + match.group(2) + "}", path)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def _path_parameters(rule: str) -> List[dict]:
    params = []
    for match in _CONVERTER.finditer(rule):
        converter, name = match.group(1), match.group(2)
        schema = dict(_CONVERTER_SCHEMA.get(converter) or {"type": "string"})
        params.append({
            "name": name,
            "in": "path",
            "required": True,
            "schema": schema,
        })
    return params


def _auth_mode(view) -> str:
    auth = _unwrap_attr(view, "_ep_auth")
    # Explicit public wins over other wrappers (e.g. login_required around a marked view).
    if auth == "public":
        return "public"
    if auth in ("api_key", "api_key_or_session"):
        return auth
    if auth == "rbac":
        return "mobile_rbac"
    if auth == "user":
        return "mobile_user"
    if _has_login_required(view):
        return "session"
    return "public"


def _security_for(mode: str) -> List[dict]:
    if mode == "api_key":
        return [{"BearerAuth": []}, {"ApiKeyAuth": []}]
    if mode == "api_key_or_session":
        return [{"BearerAuth": []}, {"ApiKeyAuth": []}, {"SessionAuth": []}]
    if mode == "session":
        return [{"SessionAuth": []}]
    if mode in ("mobile_user", "mobile_rbac"):
        # Bearer mobile JWT, or (see mobile_auth_required) a session cookie.
        return [{"MobileBearerAuth": []}, {"SessionAuth": []}]
    return []


def _auth_blurb(view, mode: str, method: str) -> str:
    capability = _unwrap_attr(view, "_ep_capability")
    scope_aware = bool(_unwrap_attr(view, "_ep_scope_aware"))
    if mode == "api_key":
        text = "Authentication: API key via `Authorization: Bearer` or the `X-API-Key` header."
    elif mode == "api_key_or_session":
        text = (
            "Authentication: API key (`Authorization: Bearer` or `X-API-Key`) or a logged-in session. "
            "Try it out on this page sends an API key only."
        )
    elif mode == "session":
        text = (
            "Authentication: logged-in session cookie. An API key is not accepted, "
            "so Try it out on this page cannot call this route."
        )
    elif mode in ("mobile_user", "mobile_rbac"):
        text = (
            "Authentication: `Authorization: Bearer <mobile access token>` from `POST /auth/token`, "
            "or a logged-in session cookie (`mobile_auth_required` accepts both). "
            "An API key is not accepted."
        )
        permissions = _unwrap_attr(view, "_ep_permissions")
        if permissions:
            codes = ", ".join(f"`{code}`" for code in permissions)
            text += f" Requires RBAC permission: {codes}" + (" (any one of these)." if len(permissions) > 1 else ".")
        if method not in ("get", "head"):
            text += " Session-cookie writes also need `X-Mobile-Auth` or a CSRF token; Bearer requests skip CSRF."
        return text
    else:
        text = "Authentication: none. This route is public."
    if capability:
        text += f" Requires capability `{capability}`."
    if scope_aware:
        text += " Data-scoped keys only see the templates and countries on the key."
    if mode in ("session", "api_key_or_session") and method not in ("get", "head"):
        text += " Browser session writes also send `X-CSRFToken` from `GET /csrf-token`."
    return text


def _summary(doc: str, method: str, path: str) -> str:
    line = ""
    for raw in (doc or "").splitlines():
        stripped = raw.strip()
        if stripped:
            line = stripped
            break
    if not line:
        return f"{method.upper()} {path}"
    if len(line) > 140:
        line = line[:137].rstrip() + "..."
    return line


def _tag_for(path: str) -> str:
    for prefix, (name, _description) in _TAG_BY_PREFIX:
        if path == prefix or path.startswith(prefix + "/"):
            return name
    segment = path.strip("/").split("/", 1)[0] if path.strip("/") else "api"
    name, _description = _TAG_BY_SEGMENT.get(segment, (segment.replace("-", " ").title(), f"Routes under /{segment}."))
    return name


def tag_definitions(used: Iterable[str]) -> List[dict]:
    used_set = set(used)
    descriptions = {}
    for name, description in _TAG_BY_SEGMENT.values():
        descriptions.setdefault(name, description)
    for _prefix, (name, description) in _TAG_BY_PREFIX:
        descriptions[name] = description
    tags = []
    for name in sorted(used_set):
        tags.append({
            "name": name,
            "description": descriptions.get(name) or f"{name} endpoints.",
        })
    return tags


def _operation_id(name: str, method: str, multi: bool, used: set) -> str:
    candidate = f"{name}_{method}" if multi else name
    if candidate in used:
        candidate = f"{name}_{method}"
    suffix = 2
    base = candidate
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _base_responses(mode: str) -> Dict[str, Any]:
    responses: Dict[str, Any] = {
        "200": {
            "description": "Success",
            "content": {"application/json": {"schema": {"type": "object"}}},
        },
        "400": {"$ref": "#/components/responses/BadRequest"},
        "429": {"$ref": "#/components/responses/TooManyRequests"},
        "500": {"$ref": "#/components/responses/ServerError"},
    }
    if mode != "public":
        responses["401"] = {"$ref": "#/components/responses/Unauthorized"}
    if mode in ("api_key", "api_key_or_session", "mobile_rbac"):
        responses["403"] = {"$ref": "#/components/responses/Forbidden"}
    return responses


def _auto_operation(view, rule: str, method: str, path: str, operation_id: str) -> dict:
    doc = inspect.getdoc(view) or ""
    mode = _auth_mode(view)
    description = doc.strip()
    blurb = _auth_blurb(view, mode, method)
    if mode.startswith("mobile_") or not _AUTH_MENTION.search(description):
        description = (description + "\n\n" + blurb).strip()
    elif _unwrap_attr(view, "_ep_capability") and f"`{_unwrap_attr(view, '_ep_capability')}`" not in description:
        description = (description + "\n\n" + blurb).strip()
    operation = {
        "tags": [_tag_for(path)],
        "summary": _summary(doc, method, path),
        "description": description or blurb,
        "operationId": operation_id,
        "parameters": _path_parameters(rule),
        "responses": _base_responses(mode),
        "security": _security_for(mode),
    }
    if not operation["parameters"]:
        operation.pop("parameters")
    return operation


def _param_key(param: dict):
    ref = param.get("$ref")
    if ref:
        return ("$ref", ref)
    return (param.get("in"), param.get("name"))


def _merge_parameters(auto_params: List[dict], overlay_params: List[dict]) -> List[dict]:
    merged = {_param_key(p): p for p in auto_params}
    order = [_param_key(p) for p in auto_params]
    for param in overlay_params:
        key = _param_key(param)
        if key not in merged:
            order.append(key)
        merged[key] = param
    return [merged[key] for key in order]


def _merge_operation(auto: dict, overlay: Optional[dict]) -> dict:
    if not overlay:
        return auto
    overlay = dict(overlay)
    extra = overlay.pop("description_extra", None)
    replace_responses = overlay.pop("x-replace-responses", False)
    merged = dict(auto)
    for key, value in overlay.items():
        if key == "parameters":
            merged["parameters"] = _merge_parameters(auto.get("parameters") or [], value)
        elif key == "responses":
            if replace_responses:
                merged["responses"] = dict(value)
            else:
                responses = dict(auto.get("responses") or {})
                responses.update(value)
                merged["responses"] = responses
        else:
            merged[key] = value
    if extra:
        merged["description"] = ((merged.get("description") or "") + "\n\n" + extra).strip()
    if not merged.get("parameters"):
        merged.pop("parameters", None)
    return merged


def iter_v1_rules(app, prefix: str = _API_PREFIX):
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith(prefix + "/") and rule.rule != prefix:
            continue
        methods = sorted(m.lower() for m in (rule.methods or set()) - _SKIP_METHODS)
        if not methods:
            continue
        view = app.view_functions.get(rule.endpoint)
        if view is None:
            continue
        yield rule, view, methods


def build_paths(
    app,
    overlays: Optional[Dict[str, dict]] = None,
    prefix: str = _API_PREFIX,
    tag_for=None,
) -> Dict[str, dict]:
    """OpenAPI paths for documented routes under ``prefix`` (``/api/v1`` by default)."""
    overlays = overlays or {}
    paths: Dict[str, dict] = {}
    used_ids: set = set()
    mobile = prefix == MOBILE_API_PREFIX

    for rule, view, methods in iter_v1_rules(app, prefix):
        path = flask_rule_to_openapi(rule.rule, prefix)
        if not mobile and is_omitted_from_spec(path):
            continue
        path_item = paths.setdefault(path, {})
        name = getattr(view, "__name__", None) or rule.endpoint.rsplit(".", 1)[-1]
        multi = len(methods) > 1
        for method in methods:
            operation_id = _operation_id(name, method, multi, used_ids)
            auto = _auto_operation(view, rule.rule, method, path, operation_id)
            if tag_for is not None:
                auto["tags"] = [tag_for(path)]
            key = f"{method.upper()} {path}"
            path_item[method] = _merge_operation(auto, overlays.get(key))
    return paths
