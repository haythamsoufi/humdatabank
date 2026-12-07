"""Guard (BE-7): the lower layers must not import ``app.routes``.

``app/services``, ``app/utils``, ``app/forms``, ``app/runtime`` and ``app/models`` sit below the
route layer. A service importing a route module creates a hidden cycle (the route imports the
service at module level, the service imports the route lazily) and makes the service
untestable without the Flask blueprint stack.

``_ALLOWED`` lists the remaining imports as ``(file, imported module) -> (count, reason)``.
It can only shrink: a new import fails the test, and an entry whose count no longer matches
(because the import was moved) fails too, so the entry has to be lowered or removed in the
same change. Fix a violation by moving the shared helper into a service/util module and
re-exporting it from the old route location (``# noqa: F401 (moved)``).

DB-free: pure AST scan.
"""
import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LAYERS = ("services", "utils", "forms", "runtime", "models")

_ALLOWED = {
    ("app/services/ai/documents/ingest.py", "app.routes.ai_documents.upload"): (
        2, "document processing pipeline still lives in upload.py (~550 lines; tests patch upload._process_document_sync); WS8B",
    ),
    ("app/services/ai/documents/qa_service.py", "app.routes.ai_documents"): (
        2, "qa_service extra: imports helpers and qa from the ai_documents route package",
    ),
    ("app/services/ai/documents/qa_service.py", "app.routes.ai_documents.helpers"): (
        1, "qa_service extra: _is_truthy still lives in ai_documents.helpers",
    ),
    ("app/services/ai/documents/vector_store.py", "app.routes.ai_documents.helpers"): (
        1, "vector_store helpers: _ai_doc_source_ready is defined on the route helper module",
    ),
    ("app/services/ai/chat/helpers.py", "app.routes.ai_ws"): (
        1, "QuotaExceededError is defined on the websocket route module",
    ),
    ("app/services/public/public_form_guard.py", "app.routes.api.indicator_bank_compat"): (
        1, "public_form_guard recaptcha: reuses indicator_bank_compat._verify_recaptcha",
    ),
    ("app/services/ai/runtime/chat_debug_runner.py", "app.routes.ai"): (
        1, "CLI debug runner drives the chat route internals on purpose; dev tooling only",
    ),
    ("app/services/documents/entity_document_edit.py", "app.routes.admin.content_management"): (
        2, "document-scope helpers live in content_management.py (tests patch them there); WS8B",
    ),
    ("app/services/forms/assignment_email_snapshot.py", "app.routes.forms.export"): (
        1, "PDF builder lives in routes/forms/export.py (~2000 lines); WS8B file split",
    ),
    ("app/services/organization/authorization_service.py", "app.routes.admin.shared"): (
        2, "compat decorator wrappers; moving them creates an authorization<->shared cycle",
    ),
    ("app/services/public/analytics_service.py", "app.routes.api.data"): (
        2, "calls the get_all_data view function; needs the query builder extracted from the view first",
    ),
    ("app/utils/mobile/mobile_auth.py", "app.routes.admin.shared"): (
        1, "permission helper; ~24 test files patch routes.admin.shared.user_has_permission",
    ),
    ("app/utils/organization/dashboard_activities.py", "app.routes.main.helpers"): (
        3, "activity rendering lives in routes/main/helpers.py (~1500 lines); WS8B file split",
    ),
    ("app/forms/system/indicator_bank_forms.py", "app.routes.admin.shared"): (
        2, "localized sector/subsector names; tests patch routes.admin.shared.get_localized_sector_name",
    ),
    ("app/runtime/startup_tasks.py", "app.routes.admin"): (
        1, "startup wiring runs the admin route_policy audit",
    ),
}


def _route_imports():
    found = Counter()
    for layer in LAYERS:
        for path in sorted((ROOT / "app" / layer).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel = path.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    modules = [node.module]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    continue
                for module in modules:
                    if module == "app.routes" or module.startswith("app.routes."):
                        found[(rel, module)] += 1
    return found


def test_lower_layers_do_not_import_routes():
    found = _route_imports()
    new = {
        key: count
        for key, count in found.items()
        if key not in _ALLOWED or count > _ALLOWED[key][0]
    }
    assert not new, (
        "New app.routes imports in services/utils/forms/runtime/models (move the helper down "
        f"and re-export it from the route module instead): {sorted(new.items())}"
    )


def test_allow_list_only_shrinks():
    found = _route_imports()
    stale = {
        key: (found.get(key, 0), allowed[0])
        for key, allowed in _ALLOWED.items()
        if found.get(key, 0) != allowed[0]
    }
    assert not stale, (
        "Allow-list is out of date (actual, listed) - lower or remove the entry: "
        f"{sorted(stale.items())}"
    )
