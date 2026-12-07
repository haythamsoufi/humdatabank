"""SEC-1 / SEC-17: ``/reload-translations`` is always guarded; ``/language`` ignores cross-site (DB-free).

Uses a bare Flask app with only the ``main`` blueprint and a stub login manager.
"""
from unittest.mock import patch

import pytest
from flask import Flask
from flask_babel import Babel
from flask_login import LoginManager, UserMixin


class _User(UserMixin):
    id = "1"
    active = True
    preferred_language = "en"


@pytest.fixture
def client():
    from app.routes.main import bp as main_bp

    app = Flask(__name__)
    app.config.update(SECRET_KEY="test", TESTING=False)
    Babel(app)
    lm = LoginManager(app)
    lm.user_loader(lambda uid: _User() if uid == "1" else None)
    lm.unauthorized_handler(lambda: ("unauthenticated", 401))
    app.register_blueprint(main_bp)
    app.add_url_rule("/", endpoint="main.dashboard_stub", view_func=lambda: "ok")
    return app.test_client(), app


def _login(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True


@pytest.mark.parametrize("debug", [True, False])
def test_reload_translations_requires_login_even_in_debug(client, debug):
    c, app = client
    app.config["DEBUG"] = debug
    with patch("flask_babel.refresh") as refresh:
        resp = c.get("/reload-translations")
    assert resp.status_code == 401
    refresh.assert_not_called()


def test_reload_translations_requires_permission(client):
    c, app = client
    app.config["DEBUG"] = True
    _login(c)
    with patch("app.routes.admin.shared.user_has_permission", return_value=False) as perm, patch(
        "flask_babel.refresh"
    ) as refresh:
        resp = c.get("/reload-translations")
    assert resp.status_code == 302
    perm.assert_called_once_with("admin.translations.manage")
    refresh.assert_not_called()


def test_reload_translations_not_available_outside_debug_even_with_permission(client):
    c, app = client
    app.config["DEBUG"] = False
    _login(c)
    with patch("app.routes.admin.shared.user_has_permission", return_value=True), patch(
        "flask_babel.refresh"
    ) as refresh:
        resp = c.get("/reload-translations")
    assert resp.status_code == 302
    refresh.assert_not_called()


def test_reload_translations_runs_for_permitted_user_in_debug(client):
    c, app = client
    app.config["DEBUG"] = True
    _login(c)
    with patch("app.routes.admin.shared.user_has_permission", return_value=True), patch(
        "flask_babel.refresh"
    ) as refresh:
        resp = c.get("/reload-translations")
    assert resp.status_code == 302
    refresh.assert_called_once()


def _language_request(client, headers=None):
    c, app = client
    with patch("app.i18n.resolve_supported_language", side_effect=lambda l: l if l in ("fr", "en") else None), patch(
        "app.i18n.queue_language_cookie"
    ) as queue, patch("app.i18n.persist_user_preferred_language"):
        resp = c.get("/language/fr", headers=headers or {})
    return resp, queue, c


def test_language_switch_applies_for_same_origin_navigation(client):
    resp, queue, c = _language_request(client, {"Sec-Fetch-Site": "same-origin"})
    assert resp.status_code == 302
    queue.assert_called_once_with("fr")
    with c.session_transaction() as sess:
        assert sess["language"] == "fr"


def test_language_switch_applies_when_header_absent(client):
    resp, queue, _c = _language_request(client)
    assert resp.status_code == 302
    queue.assert_called_once_with("fr")


def test_language_switch_ignored_for_cross_site_request(client):
    resp, queue, c = _language_request(client, {"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 302  # still redirects, so a hostile page learns nothing
    queue.assert_not_called()
    with c.session_transaction() as sess:
        assert "language" not in sess
