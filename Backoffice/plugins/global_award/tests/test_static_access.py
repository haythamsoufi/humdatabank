"""Entry-form scripts must load for every signed-in user, not only Data Explorer users."""

from __future__ import annotations

import pytest
from flask import Flask
from flask_login import LoginManager, UserMixin

from plugins.global_award.routes import bp

pytestmark = [pytest.mark.unit]

ASSETS = ("js/activations.js", "css/activations.css")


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
