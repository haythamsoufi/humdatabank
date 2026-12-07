"""DB-free Flask app for the API contract tests (no ``create_app``, no database).

Registers the real ``/api/v1`` and ``/api/mobile/v1`` blueprints plus the swagger blueprint on a bare
``Flask`` object so the tests can inspect the live url map and call the spec routes.
"""
from __future__ import annotations

from flask import Flask


def build_contract_app() -> Flask:
    app = Flask("contract-tests")
    app.config.update(SECRET_KEY="contract-test-secret", TESTING=True)

    from app.routes.api import register_api_blueprints
    from app.routes.api.mobile import mobile_bp

    # Flask-Login is what ``mobile_auth_required`` consults for the session-cookie path; with no
    # user loader every request is anonymous, which is exactly what the unauthenticated checks need.
    from flask_login import LoginManager

    login_manager = LoginManager()
    login_manager.user_loader(lambda _user_id: None)
    login_manager.init_app(app)

    register_api_blueprints(app)
    app.register_blueprint(mobile_bp)
    return app
