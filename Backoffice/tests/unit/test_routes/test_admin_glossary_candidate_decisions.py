"""PL-9 / SEC-7: admin glossary-candidate decision routes (single + bulk) follow the review endpoint's rules.

DB-free: route views are unwrapped and the model-touching helpers are patched.
"""
import ast
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

MINING = "app.services.translation.glossary_mining"
ASSIGN = "app.services.translation_review.assignment_service"
BACKOFFICE = Path(__file__).resolve().parents[3]
ROUTES_FILE = BACKOFFICE / "app" / "routes" / "admin" / "utilities" / "translations.py"


def _unwrap(view):
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__
    return view


def _status(response):
    return response[1] if isinstance(response, tuple) else response.status_code


@pytest.fixture(scope="module")
def tmod():
    return importlib.import_module("app.routes.admin.utilities.translations")


@pytest.fixture
def app():
    return Flask(__name__)


@pytest.fixture
def ctx(tmod):
    user = MagicMock(is_authenticated=True, id=3)
    with patch.object(tmod, "current_user", user), \
            patch.object(tmod, "_", lambda text, **kw: text), \
            patch(f"{ASSIGN}.user_has_manage_translations", return_value=False) as manage, \
            patch(f"{ASSIGN}.user_can_edit_locale", return_value=True) as can_edit:
        yield SimpleNamespace(user=user, manage=manage, can_edit=can_edit)


# ---------------------------------------------------------------------------
# Permission gate: every glossary route needs the translations-manage permission
# ---------------------------------------------------------------------------

def _glossary_route_functions():
    tree = ast.parse(ROUTES_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if (isinstance(dec, ast.Call) and getattr(dec.func, "attr", "") == "route"
                    and dec.args and isinstance(dec.args[0], ast.Constant)
                    and "glossary" in dec.args[0].value):
                yield node
                break


def test_there_are_glossary_routes_to_check():
    names = {fn.name for fn in _glossary_route_functions()}
    assert {"api_decide_glossary_candidate", "api_bulk_decide_glossary_candidates",
            "api_update_glossary_term", "api_bulk_update_glossary_terms"} <= names


def test_every_glossary_route_requires_the_translations_manage_permission():
    for fn in _glossary_route_functions():
        guards = [ast.unparse(d) for d in fn.decorator_list
                  if isinstance(d, ast.Call) and getattr(d.func, "id", "").startswith("permission_required")]
        assert guards, f"{fn.name} has no permission guard"
        assert all("admin.translations.manage" in g for g in guards), (fn.name, guards)


def test_no_other_caller_of_the_decision_service_exists_outside_guarded_routes():
    callers = []
    for path in (BACKOFFICE / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if ("decide_candidate(" in text or "decide_candidates_bulk(" in text) and path.name != "glossary_mining.py":
            callers.append(path.relative_to(BACKOFFICE).as_posix())
    assert sorted(callers) == ["app/routes/admin/utilities/translations.py",
                               "app/routes/translation_review/__init__.py"]


# ---------------------------------------------------------------------------
# Single decision
# ---------------------------------------------------------------------------

class TestSingleDecision:
    def _call(self, app, tmod, ctx, payload, *, manager, lang="fr", ok=True):
        ctx.manage.return_value = manager
        with app.test_request_context("/x", method="POST", json=payload), \
                patch(f"{MINING}.candidate_target_lang", return_value=lang), \
                patch(f"{MINING}.decide_candidate", return_value=ok) as decide:
            response = _unwrap(tmod.api_decide_glossary_candidate)(9)
        return response, decide

    def test_candidate_language_is_authorised_per_candidate(self, app, tmod, ctx):
        ctx.can_edit.return_value = False
        response, decide = self._call(app, tmod, ctx, {"accept": True}, manager=False, lang="ar")
        assert _status(response) == 403
        decide.assert_not_called()
        ctx.can_edit.assert_called_with(ctx.user, "ar")

    def test_unknown_candidate_is_a_400(self, app, tmod, ctx):
        response, decide = self._call(app, tmod, ctx, {"accept": True}, manager=True, lang=None)
        assert _status(response) == 400
        decide.assert_not_called()

    def test_non_manager_cannot_inject_terms_or_tier(self, app, tmod, ctx):
        payload = {"accept": True, "tier": "must", "source_term": "evil", "target_term": "evil"}
        _r, decide = self._call(app, tmod, ctx, payload, manager=False)
        decide.assert_called_once_with(9, accept=True, tier=None, source_term=None, target_term=None)

    def test_manager_edits_are_honoured_with_a_valid_tier(self, app, tmod, ctx):
        payload = {"accept": True, "tier": "must", "source_term": " Cash ", "target_term": " Espèces "}
        _r, decide = self._call(app, tmod, ctx, payload, manager=True)
        decide.assert_called_once_with(9, accept=True, tier="must", source_term="Cash", target_term="Espèces")

    @pytest.mark.parametrize("tier", ["bogus", "", "MUST", ["must"], 1])
    def test_manager_cannot_set_an_unknown_tier(self, app, tmod, ctx, tier):
        _r, decide = self._call(app, tmod, ctx, {"accept": True, "tier": tier}, manager=True)
        assert decide.call_args.kwargs["tier"] is None


# ---------------------------------------------------------------------------
# Bulk decision (route)
# ---------------------------------------------------------------------------

class TestBulkRoute:
    def _call(self, app, tmod, ctx, payload, *, manager):
        ctx.manage.return_value = manager
        with app.test_request_context("/x", method="POST", json=payload), \
                patch(f"{MINING}.decide_candidates_bulk", return_value={"updated": 1}) as bulk:
            response = _unwrap(tmod.api_bulk_decide_glossary_candidates)()
        return response, bulk

    def test_route_passes_caller_capabilities_to_the_service(self, app, tmod, ctx):
        _r, bulk = self._call(app, tmod, ctx, {"accept": True, "items": [{"id": 1, "tier": "must"}]}, manager=False)
        kwargs = bulk.call_args.kwargs
        assert kwargs["allow_edits"] is False and kwargs["accept"] is True
        kwargs["can_edit_locale"]("fr")
        ctx.can_edit.assert_called_with(ctx.user, "fr")

    def test_manager_gets_edits(self, app, tmod, ctx):
        _r, bulk = self._call(app, tmod, ctx, {"accept": True, "ids": [1, 2]}, manager=True)
        assert bulk.call_args.kwargs["allow_edits"] is True
        assert bulk.call_args.args[0] == [{"id": 1}, {"id": 2}]

    @pytest.mark.parametrize("payload", [{"accept": True}, {"accept": True, "items": "1,2"}, {"items": {"id": 1}}])
    def test_empty_or_malformed_items_are_400(self, app, tmod, ctx, payload):
        response, bulk = self._call(app, tmod, ctx, payload, manager=True)
        assert _status(response) == 400
        bulk.assert_not_called()

    def test_oversized_batches_are_rejected(self, app, tmod, ctx):
        from app.services.translation.glossary_mining import MAX_BULK_CANDIDATES

        items = [{"id": i} for i in range(MAX_BULK_CANDIDATES + 1)]
        response, bulk = self._call(app, tmod, ctx, {"accept": True, "items": items}, manager=True)
        assert _status(response) == 400
        bulk.assert_not_called()


# ---------------------------------------------------------------------------
# Bulk decision (service)
# ---------------------------------------------------------------------------

class TestBulkService:
    @pytest.fixture
    def gm(self):
        from app.services.translation import glossary_mining as module

        with patch.object(module, "db", MagicMock()), \
                patch.object(module, "decide_candidate", return_value=True) as decide, \
                patch.object(module, "candidate_target_lang", side_effect=lambda cid: {1: "fr", 2: "ar", 3: None}.get(cid)):
            yield SimpleNamespace(module=module, decide=decide)

    def test_edits_are_ignored_by_default(self, gm):
        items = [{"id": 1, "tier": "must", "source_term": "x", "target_term": "y"}]
        result = gm.module.decide_candidates_bulk(items, accept=True)
        gm.decide.assert_called_once_with(1, accept=True, tier=None, source_term=None, target_term=None, commit=False)
        assert result["updated"] == 1

    def test_manager_edits_pass_but_tier_is_restricted(self, gm):
        items = [{"id": 1, "tier": "must", "source_term": "x", "target_term": "y"},
                 {"id": 1, "tier": "admin", "target_term": 5}]
        gm.module.decide_candidates_bulk(items, accept=True, allow_edits=True)
        first, second = gm.decide.call_args_list
        assert first.kwargs == {"accept": True, "tier": "must", "source_term": "x", "target_term": "y", "commit": False}
        assert second.kwargs["tier"] is None and second.kwargs["target_term"] is None

    def test_each_candidate_language_is_authorised_and_denied_rows_are_not_decided(self, gm):
        result = gm.module.decide_candidates_bulk(
            [{"id": 1}, {"id": 2}, {"id": 3}, {"id": "bad"}],
            accept=False,
            can_edit_locale=lambda lang: lang == "fr",
        )
        assert [c.args[0] for c in gm.decide.call_args_list] == [1]
        assert (result["updated"], result["denied"], result["skipped"]) == (1, 1, 2)

    def test_batch_is_capped(self, gm):
        gm.module.decide_candidates_bulk([{"id": 1}] * (gm.module.MAX_BULK_CANDIDATES + 50), accept=True)
        assert gm.decide.call_count == gm.module.MAX_BULK_CANDIDATES
