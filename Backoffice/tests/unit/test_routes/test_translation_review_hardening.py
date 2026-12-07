"""PL-9 / SEC-7 / PL-22 / BE-8: translation-review authorization, clamping, length cap, revert. DB-free."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.routes import translation_review as tr
from app.services.translation_review.audit import EDIT_ACTION, REVERT_ACTION, pick_revertible_edit

MOD = "app.routes.translation_review"


def _unwrap(view):
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__
    return view


def _gettext(text, **kwargs):
    return text % kwargs if kwargs else text


@pytest.fixture
def app():
    flask_app = Flask(__name__)
    flask_app.config["SUPPORTED_LANGUAGES"] = ["en", "fr", "ar"]
    return flask_app


@pytest.fixture
def common():
    """Authenticated reviewer; every route-level helper that hits the DB is patched."""
    user = MagicMock(is_authenticated=True, id=7)
    with patch(f"{MOD}.current_user", user), \
            patch(f"{MOD}._", _gettext), \
            patch(f"{MOD}.user_has_review_permission", return_value=True), \
            patch(f"{MOD}.user_has_manage_translations", return_value=False) as manage, \
            patch(f"{MOD}.user_can_edit_locale", return_value=True) as can_edit:
        yield SimpleNamespace(user=user, manage=manage, can_edit=can_edit)


def _json_request(app, path, payload=None, method="POST", query=None):
    return app.test_request_context(path, method=method, json=payload, query_string=query)


class TestDecideGlossaryCandidate:
    def _call(self, app, common, payload, *, target_lang="fr", manager=False, ok=True):
        common.manage.return_value = manager
        with _json_request(app, "/x", payload), \
                patch("app.services.translation.glossary_mining.candidate_target_lang", return_value=target_lang), \
                patch("app.services.translation.glossary_mining.decide_candidate", return_value=ok) as decide:
            response = _unwrap(tr.decide_glossary_candidate)(5)
        return response, decide

    def test_locale_permission_is_checked_against_the_candidates_own_language(self, app, common):
        common.can_edit.side_effect = lambda user, locale: locale == "fr"
        response, decide = self._call(app, common, {"accept": True}, target_lang="ar")
        assert response[1] == 403 if isinstance(response, tuple) else response.status_code == 403
        decide.assert_not_called()
        common.can_edit.assert_called_with(common.user, "ar")

    def test_unknown_or_decided_candidate_is_a_400(self, app, common):
        response, decide = self._call(app, common, {"accept": True}, target_lang=None)
        assert (response[1] if isinstance(response, tuple) else response.status_code) == 400
        decide.assert_not_called()

    def test_reviewer_cannot_inject_terms_or_tier(self, app, common):
        payload = {"accept": True, "tier": "must", "source_term": "evil", "target_term": "evil"}
        response, decide = self._call(app, common, payload, manager=False)
        decide.assert_called_once_with(5, accept=True, tier=None)

    def test_manager_may_set_a_valid_tier_only(self, app, common):
        _r, decide = self._call(app, common, {"accept": True, "tier": "must"}, manager=True)
        decide.assert_called_once_with(5, accept=True, tier="must")
        _r, decide = self._call(app, common, {"accept": True, "tier": "bogus"}, manager=True)
        decide.assert_called_once_with(5, accept=True, tier=None)

    def test_tier_ignored_on_reject(self, app, common):
        _r, decide = self._call(app, common, {"accept": False, "tier": "must"}, manager=True)
        decide.assert_called_once_with(5, accept=False, tier=None)


class TestListGlossaryCandidates:
    def _call(self, app, common, query, *, manager=False):
        common.manage.return_value = manager
        with _json_request(app, "/x", method="GET", query=query), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda raw=None: raw), \
                patch("app.services.translation.glossary_terms.list_glossary_candidates",
                      return_value={"items": []}) as listing:
            response = _unwrap(tr.list_glossary_candidates)()
        return response, listing

    @staticmethod
    def _status(response):
        return response[1] if isinstance(response, tuple) else response.status_code

    def test_non_manager_needs_a_non_english_locale(self, app, common):
        response, listing = self._call(app, common, {})
        assert self._status(response) == 400
        listing.assert_not_called()

    def test_non_manager_needs_edit_rights_for_that_locale(self, app, common):
        common.can_edit.return_value = False
        response, listing = self._call(app, common, {"locale": "ar"})
        assert self._status(response) == 403
        listing.assert_not_called()

    def test_non_manager_is_scoped_to_their_locale(self, app, common):
        _r, listing = self._call(app, common, {"locale": "fr"})
        assert listing.call_args.kwargs["target_lang"] == "fr"

    def test_manager_without_locale_sees_all_languages(self, app, common):
        _r, listing = self._call(app, common, {}, manager=True)
        assert listing.call_args.kwargs["target_lang"] is None

    @pytest.mark.parametrize("raw,expected", [("999999", 200), ("-5", 1), ("abc", 80), ("25", 25)])
    def test_limit_is_clamped(self, app, common, raw, expected):
        _r, listing = self._call(app, common, {"locale": "fr", "limit": raw})
        assert listing.call_args.kwargs["limit"] == expected


class TestReviewQueueLimit:
    @pytest.mark.parametrize("raw,expected", [("100000", 200), ("0", 1), (None, 50)])
    def test_queue_limit_clamped(self, app, common, raw, expected):
        query = {"locale": "fr"} | ({"limit": raw} if raw is not None else {})
        with _json_request(app, "/x", method="GET", query=query), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda r=None: r), \
                patch("app.services.translation.catalog_service.list_unreviewed", return_value=[]) as listing:
            _unwrap(tr.review_queue)()
        assert listing.call_args.kwargs["limit"] == expected


class TestSaveLengthCap:
    def _save(self, app, common, payload):
        with _json_request(app, "/x", payload), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda r=None: r), \
                patch(f"{MOD}.is_json_request", return_value=True), \
                patch(f"{MOD}._update_po_translations") as update:
            response = _unwrap(tr.save_review_string)()
        return response, update

    @staticmethod
    def _status(response):
        return response[1] if isinstance(response, tuple) else response.status_code

    def test_oversized_translation_rejected_before_any_write(self, app, common):
        response, update = self._save(app, common, {"msgid": "Hello", "locale": "fr", "translation": "x" * 5001})
        assert self._status(response) == 400
        update.assert_not_called()

    def test_non_text_translation_rejected(self, app, common):
        response, update = self._save(app, common, {"msgid": "Hello", "locale": "fr", "translation": ["x"]})
        assert self._status(response) == 400
        update.assert_not_called()

    def test_limit_is_configurable_and_bounded(self, app):
        with app.app_context():
            assert tr._max_translation_length() == tr.DEFAULT_MAX_TRANSLATION_LENGTH
            app.config["TRANSLATION_REVIEW_MAX_LENGTH"] = "300"
            assert tr._max_translation_length() == 300
            app.config["TRANSLATION_REVIEW_MAX_LENGTH"] = "5"
            assert tr._max_translation_length() == 100


class TestRevertPicker:
    @staticmethod
    def _row(row_id, action, new_values=None):
        return SimpleNamespace(id=row_id, action_type=action, new_values=new_values or {}, old_values={"msgstr": f"v{row_id}"})

    def test_returns_newest_unreverted_edit(self):
        rows = [self._row(3, EDIT_ACTION), self._row(2, EDIT_ACTION)]
        assert pick_revertible_edit(rows).id == 3

    def test_skips_edits_that_were_already_reverted(self):
        rows = [
            self._row(4, REVERT_ACTION, {"reverted_edit_id": 3}),
            self._row(3, EDIT_ACTION),
            self._row(2, EDIT_ACTION),
        ]
        assert pick_revertible_edit(rows).id == 2

    def test_none_when_nothing_to_revert(self):
        assert pick_revertible_edit([]) is None
        assert pick_revertible_edit([self._row(4, REVERT_ACTION, {"reverted_edit_id": 3}), self._row(3, EDIT_ACTION)]) is None


class TestRevertRoute:
    def test_restores_previous_text_and_audits(self, app, common):
        edit = SimpleNamespace(id=11, old_values={"msgstr": "ancien"})
        with _json_request(app, "/x", {"msgid": "Hello", "locale": "fr"}), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda r=None: r), \
                patch(f"{MOD}.is_json_request", return_value=True), \
                patch(f"{MOD}.compile_and_refresh_locale") as compile_, \
                patch(f"{MOD}._update_po_translations", return_value=(1, ["fr"])) as update, \
                patch("app.services.translation.catalog_service.get_msgstr", return_value="nouveau"), \
                patch("app.services.translation_review.audit.find_revertible_edit", return_value=edit), \
                patch("app.services.translation_review.audit.log_inline_translation_revert") as audit:
            response = _unwrap(tr.revert_review_string)()
        assert (response[1] if isinstance(response, tuple) else response.status_code) == 200
        assert update.call_args.args[1] == {"fr": "ancien"}
        compile_.assert_called_once_with("fr")
        kwargs = audit.call_args.kwargs
        assert kwargs["reverted_edit_id"] == 11 and kwargs["new_value"] == "ancien" and kwargs["old_value"] == "nouveau"

    def test_requires_edit_rights_and_an_earlier_edit(self, app, common):
        common.can_edit.return_value = False
        with _json_request(app, "/x", {"msgid": "Hello", "locale": "fr"}), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda r=None: r), \
                patch(f"{MOD}.is_json_request", return_value=True), \
                patch(f"{MOD}._update_po_translations") as update:
            response = _unwrap(tr.revert_review_string)()
        assert (response[1] if isinstance(response, tuple) else response.status_code) == 403
        update.assert_not_called()

        common.can_edit.return_value = True
        with _json_request(app, "/x", {"msgid": "Hello", "locale": "fr"}), \
                patch(f"{MOD}._resolve_locale", side_effect=lambda r=None: r), \
                patch(f"{MOD}.is_json_request", return_value=True), \
                patch("app.services.translation_review.audit.find_revertible_edit", return_value=None), \
                patch(f"{MOD}._update_po_translations") as update:
            response = _unwrap(tr.revert_review_string)()
        assert (response[1] if isinstance(response, tuple) else response.status_code) == 400
        update.assert_not_called()
