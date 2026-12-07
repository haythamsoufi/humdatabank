"""API contract tests (API-15, API-16, API-18, API-21, SEC-4): DB-free.

* both OpenAPI documents cover the live routes and document 429 + ``Retry-After`` + the error envelope;
* every key-callable ``/api/v1`` route is in the spec or on an explicit allow-list (API-16);
* ``AppConfig`` mobile endpoint constants match real ``mobile_bp`` url rules (API-21);
* every ``mobile_bp`` route answers an unauthenticated call with the mobile envelope (API-21);
* shared JSON fixtures (``MobileApp/test/fixtures``) match what the real response helpers produce, and the
  Dart test consumes the same file (API-21);
* Android cleartext / iOS ATS settings (SEC-4) and no client-side IFRC credentials (API-18).

Run (no database): ``python -m pytest tests/api/test_api_contracts.py --noconftest -q --no-cov -p no:cacheprovider``
with ``SECRET_KEY``, ``FLASK_CONFIG=testing`` and an unreachable ``DATABASE_URL`` set (see the
remediation agent rules). The tests build a bare Flask app that registers the real blueprints
(``tests/api/contract_app.py``); they never call ``create_app`` and never touch a database.
"""
from __future__ import annotations

import json
import plistlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.api.contract_app import build_contract_app

BACKOFFICE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKOFFICE_ROOT.parent
MOBILE_APP = REPO_ROOT / "MobileApp"

needs_mobile_app = pytest.mark.skipif(
    not MOBILE_APP.is_dir(), reason="MobileApp/ is not part of this checkout"
)

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
_SKIP_METHODS = {"HEAD", "OPTIONS"}


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def contract_app():
    return build_contract_app()


@pytest.fixture(scope="module")
def v1_spec(contract_app):
    from app.swagger.openapi_spec import get_openapi_spec

    with contract_app.app_context():
        return get_openapi_spec()


@pytest.fixture(scope="module")
def mobile_spec(contract_app):
    from app.swagger.mobile_openapi_spec import get_mobile_openapi_spec

    with contract_app.app_context():
        return get_mobile_openapi_spec()


def _rules(app, prefix):
    from app.swagger.route_spec import iter_v1_rules

    return list(iter_v1_rules(app, prefix))


# ---------------------------------------------------------------------------
# API-15: the mobile spec exists and covers every live mobile route
# ---------------------------------------------------------------------------
def test_mobile_spec_covers_every_mobile_route(contract_app, mobile_spec):
    from app.swagger.route_spec import MOBILE_API_PREFIX, flask_rule_to_openapi

    missing = []
    for rule, _view, methods in _rules(contract_app, MOBILE_API_PREFIX):
        path = flask_rule_to_openapi(rule.rule, MOBILE_API_PREFIX)
        item = mobile_spec["paths"].get(path, {})
        for method in methods:
            if method not in item:
                missing.append(f"{method.upper()} {path}")
    assert not missing, f"mobile routes missing from the mobile OpenAPI document: {missing}"
    assert len(mobile_spec["paths"]) > 50


def test_mobile_spec_routes_every_module_and_auth_distinction(mobile_spec):
    """analytics, templates, user dashboard, entity documents and OAuth exchange are documented, and
    public routes carry no security while authenticated ones accept a Bearer JWT or a session cookie."""
    paths = mobile_spec["paths"]
    for path, method in (
        ("/analytics/screen-view", "post"),
        ("/user/dashboard", "get"),
        ("/user/entity-documents", "get"),
        ("/auth/oauth/exchange", "post"),
        ("/data/countrymap", "get"),
    ):
        assert method in paths.get(path, {}), f"{method.upper()} {path} not documented"
    assert any(path.startswith("/admin/content/templates") for path in paths)

    public = paths["/data/countrymap"]["get"]
    assert not public.get("security")
    protected = paths["/user/dashboard"]["get"]
    schemes = {name for entry in protected["security"] for name in entry}
    assert schemes == {"MobileBearerAuth", "SessionAuth"}
    assert "OAuth" in json.dumps(paths["/auth/oauth/exchange"]["post"]) or "oauth" in json.dumps(
        paths["/auth/oauth/exchange"]["post"]
    ).lower()


def test_mobile_swagger_routes_are_served(contract_app):
    from app.swagger.routes import swagger_bp

    if "swagger" not in contract_app.blueprints:
        contract_app.register_blueprint(swagger_bp)
    client = contract_app.test_client()
    resp = client.get("/api-docs/mobile/openapi.json")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["openapi"].startswith("3.")
    assert "/user/dashboard" in body["paths"]
    # the integration spec stays on its own URL
    v1 = client.get("/api-docs/openapi.json")
    assert v1.status_code == 200
    assert "/user/dashboard" not in v1.get_json()["paths"]


# ---------------------------------------------------------------------------
# API-15: 429 + Retry-After and the error envelope are documented in BOTH specs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("spec_name", ["v1_spec", "mobile_spec"])
def test_specs_document_429_with_retry_after(spec_name, request):
    spec = request.getfixturevalue(spec_name)
    response = spec["components"]["responses"]["TooManyRequests"]
    assert "Retry-After" in response["headers"]
    missing = [
        f"{method.upper()} {path}"
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in HTTP_METHODS and "429" not in op.get("responses", {})
    ]
    assert not missing, f"operations without a documented 429: {missing[:10]}"


def test_error_envelope_schemas(v1_spec, mobile_spec):
    v1_error = v1_spec["components"]["schemas"]["Error"]
    assert "error" in v1_error["required"]
    for key in ("error", "error_code", "request_id"):
        assert key in v1_error["properties"], f"/api/v1 Error schema lacks {key}"

    mobile_error = mobile_spec["components"]["schemas"]["Error"]
    for key in ("success", "error", "message", "error_code", "request_id", "retry_after"):
        assert key in mobile_error["properties"], f"mobile Error schema lacks {key}"
    assert mobile_error["properties"]["error_code"]["type"] == "string"


# ---------------------------------------------------------------------------
# API-16: key-callable routes are documented or on the explicit allow-list
# ---------------------------------------------------------------------------
def test_every_key_route_is_in_the_spec_or_allow_listed(contract_app, v1_spec):
    from app.swagger.route_spec import (
        KEY_ROUTES_OMITTED_FROM_SPEC,
        _unwrap_attr,
        flask_rule_to_openapi,
    )

    key_paths = set()
    for rule, view, _methods in _rules(contract_app, "/api/v1"):
        if _unwrap_attr(view, "_ep_auth") in ("api_key", "api_key_or_session"):
            key_paths.add(flask_rule_to_openapi(rule.rule))

    assert key_paths, "found no key-callable routes: the markers changed or the blueprints did not register"

    undocumented = sorted(
        path for path in key_paths if path not in v1_spec["paths"] and path not in KEY_ROUTES_OMITTED_FROM_SPEC
    )
    assert not undocumented, (
        "These routes accept an API key but are neither in the OpenAPI document nor in "
        f"route_spec.KEY_ROUTES_OMITTED_FROM_SPEC: {undocumented}"
    )

    stale = sorted(path for path in KEY_ROUTES_OMITTED_FROM_SPEC if path not in key_paths)
    assert not stale, f"allow-list entries that are no longer key-callable routes: {stale}"
    leaked = sorted(path for path in KEY_ROUTES_OMITTED_FROM_SPEC if path in v1_spec["paths"])
    assert not leaked, f"allow-listed routes are documented after all, remove them from the list: {leaked}"


# ---------------------------------------------------------------------------
# API-21 (1): AppConfig mobile endpoint constants <-> mobile_bp url rules
# ---------------------------------------------------------------------------
_DART_CONST = re.compile(
    r"static\s+const\s+String\s+(?P<name>\w+)\s*=\s*'\$mobileApiPrefix(?P<path>/[^']*)'\s*;"
)
_DART_BUILDER = re.compile(
    r"static\s+String\s+(?P<name>\w+)\s*\([^)]*\)\s*=>\s*'\$mobileApiPrefix(?P<path>/[^']*)'\s*;"
)
_FLASK_CONVERTER = re.compile(r"<(?:[^:<>]+:)?[^<>]+>")
_DART_INTERPOLATION = re.compile(r"\$\{[^}]+\}|\$\w+")


def _dart_endpoint_constants() -> dict:
    text = (MOBILE_APP / "lib" / "config" / "app_config.dart").read_text(encoding="utf-8")
    found = {}
    for pattern in (_DART_CONST, _DART_BUILDER):
        for match in pattern.finditer(text):
            found[match.group("name")] = match.group("path")
    return found


def _rule_regex(rule: str) -> re.Pattern:
    body = rule.removeprefix("/api/mobile/v1").rstrip("/")
    pieces = [re.escape(piece) for piece in _FLASK_CONVERTER.split(body)]
    return re.compile("^" + "[^/]+".join(pieces) + "/?$")


@needs_mobile_app
def test_app_config_mobile_endpoints_match_mobile_url_rules(contract_app):
    from app.swagger.route_spec import MOBILE_API_PREFIX

    constants = _dart_endpoint_constants()
    assert len(constants) > 40, f"regex parsed only {len(constants)} endpoint constants from app_config.dart"
    assert constants["mobileTokenEndpoint"] == "/auth/token"
    assert "mobileAssignmentDetailEndpoint" in constants  # builder with an interpolated id

    rules = [rule.rule for rule, _view, _methods in _rules(contract_app, MOBILE_API_PREFIX)]
    matchers = [(rule, _rule_regex(rule)) for rule in rules]
    # Some constants are base paths the client extends with an id (`.../country-profile` + `/$iso3`):
    # they match the static part of a parameterised rule.
    static_prefixes = {_FLASK_CONVERTER.split(rule.removeprefix(MOBILE_API_PREFIX))[0].rstrip("/") for rule in rules}

    dangling = []
    for name, path in sorted(constants.items()):
        concrete = _DART_INTERPOLATION.sub("1", path).rstrip("/")
        if any(regex.match(concrete) for _rule, regex in matchers) or concrete in static_prefixes:
            continue
        dangling.append(name)

    # API-18 / F11: `mobileUnifiedPlanningDocumentsEndpoint` is served by the backend proxy now, so every
    # AppConfig endpoint constant must resolve to a mobile_bp route (no allow-list of known gaps).
    assert dangling == [], (
        "AppConfig endpoint constants with no matching mobile_bp route "
        f"(renamed or removed on the server?): {dangling}"
    )


# ---------------------------------------------------------------------------
# API-21 (2): envelope shape on every mobile_bp route (unauthenticated call)
# ---------------------------------------------------------------------------
_SAMPLE_VALUES = {"int": "1", "float": "1.5", "uuid": "00000000-0000-0000-0000-000000000000"}


def _concrete_url(rule: str) -> str:
    def repl(match):
        text = match.group(0)[1:-1]
        converter = text.split(":", 1)[0] if ":" in text else "string"
        return _SAMPLE_VALUES.get(converter, "x")

    return _FLASK_CONVERTER.sub(repl, rule)


def _assert_error_envelope(label: str, status: int, body) -> None:
    assert isinstance(body, dict), f"{label}: {status} body is not a JSON object"
    assert body.get("success") is False, f"{label}: success must be false in {body}"
    assert isinstance(body.get("error"), str) and body["error"], f"{label}: missing error text in {body}"
    assert isinstance(body.get("message"), str) and body["message"], f"{label}: missing message text in {body}"
    assert isinstance(body.get("error_code"), str) and body["error_code"], (
        f"{label}: error_code must be a non-empty string in {body}"
    )


def test_every_authenticated_mobile_route_returns_the_error_envelope_when_unauthenticated(contract_app):
    """No token, no session: each protected route answers 401 with the one envelope (no DB needed)."""
    from app.swagger.route_spec import MOBILE_API_PREFIX, _unwrap_attr

    contract_app.config["PROPAGATE_EXCEPTIONS"] = False
    client = contract_app.test_client()
    checked = 0
    problems = []
    for rule, view, methods in _rules(contract_app, MOBILE_API_PREFIX):
        if _unwrap_attr(view, "_ep_auth") not in ("user", "rbac"):
            continue
        # auth/token and friends take credentials in the body; they are "user" routes only when they require a login
        url = _concrete_url(rule.rule)
        for method in methods:
            resp = client.open(url, method=method.upper(), json={} if method != "get" else None)
            label = f"{method.upper()} {rule.rule}"
            checked += 1
            if resp.status_code != 401:
                problems.append(f"{label}: expected 401, got {resp.status_code}")
                continue
            try:
                _assert_error_envelope(label, resp.status_code, resp.get_json(silent=True))
            except AssertionError as exc:
                problems.append(str(exc))
    assert checked > 40, f"only {checked} authenticated mobile operations were exercised"
    assert not problems, "\n".join(problems)


def test_mobile_error_helpers_cover_all_envelope_fields(contract_app):
    from app.utils.mobile.mobile_responses import mobile_error

    with contract_app.test_request_context("/api/mobile/v1/x"):
        for status, code in ((400, None), (401, "AUTH_REQUIRED"), (404, "NOT_FOUND"), (500, None)):
            resp = mobile_error("Boom.", status, error_code=code)
            assert resp[1] == status if isinstance(resp, tuple) else resp.status_code == status
            response = resp[0] if isinstance(resp, tuple) else resp
            _assert_error_envelope(f"mobile_error {status}", status, response.get_json())


# ---------------------------------------------------------------------------
# API-21 (3): shared fixtures, producer side (the Dart test is the consumer side)
# ---------------------------------------------------------------------------
FIXTURE_FILE = MOBILE_APP / "test" / "fixtures" / "mobile_api_envelopes.json"


def _fixture_cases():
    if not FIXTURE_FILE.is_file():
        return []
    return json.loads(FIXTURE_FILE.read_text(encoding="utf-8"))["cases"]


@needs_mobile_app
def test_shared_fixture_file_is_consumed_by_the_dart_test():
    dart_test = (MOBILE_APP / "test" / "utils" / "mobile_api_contract_test.dart").read_text(encoding="utf-8")
    assert "test/fixtures/mobile_api_envelopes.json" in dart_test
    assert len(_fixture_cases()) >= 10


@needs_mobile_app
@pytest.mark.parametrize("case", [c for c in _fixture_cases() if c.get("producer")], ids=lambda c: c["name"])
def test_server_produces_the_shared_fixture_bodies(case, contract_app):
    from app.utils.mobile import mobile_responses

    producer = case["producer"]
    fn = getattr(mobile_responses, producer["fn"])
    with contract_app.test_request_context("/api/mobile/v1/fixture"):
        result = fn(*producer["args"], **producer["kwargs"])
        response, status = (result if isinstance(result, tuple) else (result, result.status_code))
        assert status == case["status"]
        body = response.get_json()
    assert body == case["body"], f"{case['name']}: the server envelope drifted from the shared fixture"


@needs_mobile_app
def test_rate_limited_fixture_documents_the_retry_after_header():
    """Sanity for the header-plus-body fixture the Dart parser test consumes: the header and the body
    value agree (the other 429 variants are deliberately client-only: legacy / header-wins cases)."""
    cases = {c["name"]: c for c in _fixture_cases()}
    case = cases["rate_limited_with_header_and_body"]
    assert case["headers"]["retry-after"] == str(case["body"]["retry_after"])


# ---------------------------------------------------------------------------
# SEC-4: Android cleartext only in debug/profile, iOS ATS scoped (no arbitrary loads)
# ---------------------------------------------------------------------------
_ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def _cleartext(manifest: Path):
    root = ET.parse(manifest).getroot()
    application = root.find("application")
    value = application.get(f"{_ANDROID_NS}usesCleartextTraffic")
    return None if value is None else value.lower() == "true"


@needs_mobile_app
def test_android_cleartext_only_in_debug_and_profile():
    src = MOBILE_APP / "android" / "app" / "src"
    assert _cleartext(src / "main" / "AndroidManifest.xml") is False
    assert _cleartext(src / "debug" / "AndroidManifest.xml") is True
    assert _cleartext(src / "profile" / "AndroidManifest.xml") is True
    assert not (src / "release" / "AndroidManifest.xml").exists() or _cleartext(
        src / "release" / "AndroidManifest.xml"
    ) is not True


@needs_mobile_app
def test_ios_ats_has_no_arbitrary_loads_and_scopes_dev_hosts():
    with open(MOBILE_APP / "ios" / "Runner" / "Info.plist", "rb") as handle:
        plist = plistlib.load(handle)
    ats = plist.get("NSAppTransportSecurity", {})
    assert not ats.get("NSAllowsArbitraryLoads"), "NSAllowsArbitraryLoads must not be enabled"
    assert not ats.get("NSAllowsArbitraryLoadsInWebContent")
    domains = ats.get("NSExceptionDomains", {})
    assert domains, "dev hosts need scoped NSExceptionDomains entries"
    for host, rules in domains.items():
        assert "." not in host or host in {"127.0.0.1"} or host.endswith(".local") or host == "localhost", (
            f"{host}: only local development hosts may be exempt from ATS"
        )
        assert rules.get("NSExceptionAllowsInsecureHTTPLoads") is True


# ---------------------------------------------------------------------------
# API-18: no client-side IFRC credentials
# ---------------------------------------------------------------------------
@needs_mobile_app
def test_mobile_app_ships_no_ifrc_credentials():
    offenders = []
    for path in (MOBILE_APP / "lib").rglob("*.dart"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"\bifrcApi(User|Password)\b|fromEnvironment\(\s*'IFRC_API_", text):
            offenders.append(str(path.relative_to(MOBILE_APP)))
    assert not offenders, f"IFRC credentials are still referenced client-side: {offenders}"
    config = (MOBILE_APP / "lib" / "config" / "app_config.dart").read_text(encoding="utf-8")
    assert "mobileUnifiedPlanningDocumentsEndpoint" in config


# ---------------------------------------------------------------------------
# F17: Idempotency-Key, msgid translations, unified-planning-documents, versioning / X-App-Version
# ---------------------------------------------------------------------------
IDEMPOTENT_OPERATIONS = {
    ("post", "/data/quiz/submit-score"): "200",
    ("post", "/data/indicator-suggestions"): "201",
    ("post", "/admin/notifications/send"): "200",
}


def _param_refs(operation):
    return {p.get("$ref") or p.get("name") for p in operation.get("parameters", [])}


def test_idempotent_writes_document_the_key_replay_header_and_409(mobile_spec):
    for (method, path), status in IDEMPOTENT_OPERATIONS.items():
        operation = mobile_spec["paths"][path][method]
        assert "#/components/parameters/IdempotencyKey" in _param_refs(operation), f"{path} lacks Idempotency-Key"
        assert "409" in operation["responses"], f"{path} lacks the in-flight 409"
        success = operation["responses"][status]
        assert "Idempotency-Replayed" in success["headers"], f"{path} lacks the replay header"
    components = mobile_spec["components"]
    assert components["parameters"]["IdempotencyKey"]["name"] == "Idempotency-Key"
    assert "IdempotencyReplayed" in components["headers"]
    assert "201" in mobile_spec["paths"]["/data/indicator-suggestions"]["post"]["responses"]
    assert "200" not in mobile_spec["paths"]["/data/indicator-suggestions"]["post"]["responses"]


def test_idempotency_documentation_matches_the_routes_that_claim_keys(contract_app, mobile_spec):
    """A route that calls claim_idempotency() is documented with the header, and nothing else is."""
    import inspect

    from app.swagger.route_spec import MOBILE_API_PREFIX, flask_rule_to_openapi

    claiming = set()
    for rule, view, methods in _rules(contract_app, MOBILE_API_PREFIX):
        target = inspect.unwrap(view)
        if "claim_idempotency(" in inspect.getsource(target):
            for method in methods:
                claiming.add((method, flask_rule_to_openapi(rule.rule, MOBILE_API_PREFIX)))
    assert claiming == set(IDEMPOTENT_OPERATIONS), (
        "routes calling claim_idempotency() and the documented idempotent operations differ: "
        f"{sorted(claiming ^ set(IDEMPOTENT_OPERATIONS))}"
    )


def test_translation_update_is_documented_by_msgid_and_the_id_route_is_gone(mobile_spec):
    paths = mobile_spec["paths"]
    for method in ("post", "put"):
        operation = paths["/admin/content/translations"][method]
        schema_ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        assert schema_ref.endswith("TranslationUpdateRequest")
        assert "404" in operation["responses"]
    request_schema = mobile_spec["components"]["schemas"]["TranslationUpdateRequest"]
    assert request_schema["required"] == ["msgid"]
    assert {"msgid", "translations"} <= set(request_schema["properties"])

    legacy = paths["/admin/content/translations/{translation_id}"]["post"]
    assert legacy["deprecated"] is True
    assert "410" in legacy["responses"] and "200" not in legacy["responses"]
    assert "USE_MSGID_ENDPOINT" in legacy["responses"]["410"]["description"]


def test_unified_planning_documents_documents_type_labels_and_error_statuses(mobile_spec):
    operation = mobile_spec["paths"]["/data/unified-planning-documents"]["get"]
    params = {p["name"]: p for p in operation["parameters"] if "name" in p}
    type_labels = params["typeLabels"]
    assert type_labels["in"] == "query"
    assert type_labels["schema"]["type"] == "array" and type_labels["schema"]["maxItems"] == 10
    assert type_labels["explode"] is True
    assert {"200", "304", "400", "429", "502", "503"} <= set(operation["responses"])
    assert {"ETag", "Cache-Control"} <= set(operation["responses"]["200"]["headers"])
    assert not operation.get("security"), "the proxy is a public route"


def test_every_mobile_route_declares_its_auth_mode_explicitly(contract_app):
    """`mobile_auth_required` (user / rbac) or `mobile_public` (public): never inferred from a missing decorator."""
    from app.swagger.route_spec import MOBILE_API_PREFIX, _unwrap_attr

    unmarked = [
        rule.rule
        for rule, view, _methods in _rules(contract_app, MOBILE_API_PREFIX)
        if _unwrap_attr(view, "_ep_auth") not in ("user", "rbac", "public")
    ]
    assert not unmarked, f"mobile routes without an explicit auth marker: {unmarked}"


def test_mobile_operations_accept_x_app_version_and_can_return_426(mobile_spec):
    for path, item in mobile_spec["paths"].items():
        for method, operation in item.items():
            if method not in HTTP_METHODS:
                continue
            assert "#/components/parameters/AppVersion" in _param_refs(operation), f"{method} {path}"
            assert "426" in operation["responses"], f"{method} {path}"
    assert mobile_spec["components"]["parameters"]["AppVersion"]["name"] == "X-App-Version"


@pytest.mark.parametrize("spec_name", ["v1_spec", "mobile_spec"])
def test_specs_document_versioning_headers_and_the_three_envelopes(spec_name, request):
    spec = request.getfixturevalue(spec_name)
    headers = spec["components"]["headers"]
    assert {"ApiVersion", "Deprecation", "Sunset", "Link", "RetryAfter"} <= set(headers)
    description = spec["info"]["description"]
    for needle in ("API-Version", "Sunset", "api_error", "json_ok", "mobile_responses"):
        assert needle in description, f"{spec_name} info.description does not mention {needle}"

@needs_mobile_app
def test_flutter_sends_the_idempotency_key_on_the_three_idempotent_writes():
    """The header name matches the server, and each provider that posts to an idempotent endpoint sends it."""
    from app.utils.mobile.idempotency import IDEMPOTENCY_HEADER

    helper = (MOBILE_APP / "lib" / "utils" / "idempotency_key.dart").read_text(encoding="utf-8")
    assert f"idempotencyKeyHeader = '{IDEMPOTENCY_HEADER}'" in helper

    providers = {
        "mobileQuizSubmitScoreEndpoint": "lib/providers/public/quiz_game_provider.dart",
        "mobileIndicatorSuggestionsEndpoint": "lib/providers/public/indicator_bank_provider.dart",
        "mobileAdminSendNotificationEndpoint": "lib/providers/admin/admin_dashboard_provider.dart",
    }
    for constant, relative in providers.items():
        text = (MOBILE_APP / relative).read_text(encoding="utf-8")
        match = re.search(rf"AppConfig\.{constant}[\s\S]{{0,400}}?additionalHeaders", text)
        assert match and "idempotencyKeyHeader" in text, f"{relative} must send Idempotency-Key on {constant}"


@needs_mobile_app
def test_flutter_offline_queue_persists_and_replays_safe_headers():
    """A write queued offline keeps its Idempotency-Key and is replayed with it; secrets are never stored."""
    queue = (MOBILE_APP / "lib" / "services" / "offline_queue_service.dart").read_text(encoding="utf-8")
    api = (MOBILE_APP / "lib" / "services" / "api_service.dart").read_text(encoding="utf-8")
    provider = (MOBILE_APP / "lib" / "providers" / "shared" / "offline_provider.dart").read_text(
        encoding="utf-8"
    )

    assert "headers TEXT" in queue and "ADD COLUMN headers TEXT" in queue
    for secret in ("authorization", "cookie", "x-csrftoken", "x-device-token"):
        assert f"'{secret}'" in queue, f"{secret} must never be queued"
    assert api.count("headers: sanitizeQueuedHeaders(additionalHeaders)") >= 3
    assert "additionalHeaders: request.headers" in provider


@needs_mobile_app
def test_flutter_translation_provider_posts_the_msgid_body():
    text = (MOBILE_APP / "lib" / "providers" / "admin" / "translation_management_provider.dart").read_text(
        encoding="utf-8"
    )
    assert "'msgid': msgid" in text and "'translations': translations" in text
    assert "mobileTranslationsEndpoint}/" not in text, "the id-addressed translation route returns 410"