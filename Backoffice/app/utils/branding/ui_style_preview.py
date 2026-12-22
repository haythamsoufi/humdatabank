"""UI style gates: local Dev tools preview, and the shipped New theme."""

from __future__ import annotations

import os

from flask import current_app, has_app_context

from app.utils.security.client_ip import is_loopback_request


def _flask_config_name() -> str:
    if has_app_context():
        configured = current_app.config.get("FLASK_CONFIG")
        if configured:
            return str(configured).strip().lower()
    return (os.environ.get("FLASK_CONFIG") or "").strip().lower()


def show_ui_style_preview() -> bool:
    """True for DEBUG + development/default config on a direct loopback request."""
    if not has_app_context():
        return False
    flask_config = _flask_config_name()
    if flask_config not in ("development", "default"):
        return False
    if not current_app.config.get("DEBUG", False):
        return False
    return is_loopback_request()


def shipped_ui_style() -> str:
    """Default theme in every environment when the Dev tools switcher is off."""
    return "new"


def show_new_ui_style() -> bool:
    """True when New theme markup, CSS, and scripts should be rendered."""
    return True
