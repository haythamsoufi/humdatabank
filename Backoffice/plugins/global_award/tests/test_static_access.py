"""Entry-form scripts must load for every signed-in user, not only Data Explorer users."""

from __future__ import annotations

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

from plugins.global_award.routes import bp

pytestmark = [pytest.mark.unit]

ASSETS = ("js/activations.js", "js/guidance.js", "css/activations.css")


class _PlainUser(UserMixin):
    """Signed in, holds no permission and no role: what a focal point looks like to a guard."""

    id = "1"


@pytest.fixture
def client():
    app = Flask(__name__)
    app.config.update(SECRET_KEY="test", TESTING=True)
    manager = LoginManager(app)
    manager.user_loader(lambda user_id: _PlainUser() if user_id == "1" else None)
    app.register_blueprint(bp)
    return app.test_client()


def _sign_in(client):
    with client.session_transaction() as sess:
        sess["_user_id"] = "1"
        sess["_fresh"] = True


@pytest.mark.parametrize("filename", ASSETS)
def test_a_user_without_explorer_access_can_load_entry_form_assets(client, filename):
    _sign_in(client)

    response = client.get(f"/global-award/static/{filename}")

    assert response.status_code == 200
    assert "private" in response.headers["Cache-Control"]


@pytest.mark.parametrize("filename", ASSETS)
def test_an_anonymous_visitor_cannot_load_the_assets(client, filename):
    response = client.get(f"/global-award/static/{filename}")

    assert response.status_code in (302, 401)


def test_the_entry_form_header_keeps_the_guidance_url_without_a_button(app, monkeypatch):
    from types import SimpleNamespace

    from plugins.global_award.plugin import GlobalAwardPlugin

    monkeypatch.setattr("plugins.global_award.plugin._owns_template", lambda template_id: True)
    aes = SimpleNamespace(assigned_form=SimpleNamespace(template_id=1))
    with app.test_request_context("/"):
        html = GlobalAwardPlugin().get_entry_form_header_html(aes)
    assert 'id="ga-guidance-url"' in html
    assert "data-guidance-global-award" in html
    assert "<a " not in html
    assert "Open data guidance" not in html


def test_the_reporting_guidance_is_a_core_documentation_page():
    from pathlib import Path

    from plugins.global_award.constants import GUIDANCE_DOC

    docs = Path(__file__).resolve().parents[3] / "docs" / f"{GUIDANCE_DOC}.md"
    text = docs.read_text(encoding="utf-8")
    assert docs.is_file()
    assert text.startswith("# Data Guidance, Global Award")
    assert "CC-SHL-01" in text
    assert "Do not wish to respond" in text
