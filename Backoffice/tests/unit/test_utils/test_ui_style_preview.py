"""UI style preview gate and shipped New theme default."""

from __future__ import annotations

import pytest

from app.utils.branding import ui_style_preview


def _set_config(app, monkeypatch, name: str) -> None:
    monkeypatch.setenv("FLASK_CONFIG", name)
    app.config["FLASK_CONFIG"] = name


@pytest.mark.unit
@pytest.mark.parametrize("config_name", ["development", "staging", "production", "testing"])
def test_every_environment_ships_the_new_style(app, monkeypatch, config_name):
    _set_config(app, monkeypatch, config_name)
    with app.app_context():
        assert ui_style_preview.shipped_ui_style() == "new"
        assert ui_style_preview.show_new_ui_style() is True


@pytest.mark.unit
def test_staging_preview_switcher_stays_off(app, monkeypatch):
    _set_config(app, monkeypatch, "staging")
    with app.app_context():
        assert ui_style_preview.show_ui_style_preview() is False


@pytest.mark.unit
@pytest.mark.parametrize("config_name", ["staging", "production"])
def test_deployed_login_page_loads_new_style_without_dev_tools(app, client, monkeypatch, config_name):
    _set_config(app, monkeypatch, config_name)
    response = client.get("/login")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'data-ui-style-default="new"' in html
    assert "page-header-toolbar.css" in html
    assert "ag-grid-compact.css" in html
    assert "dashboard-style-preview.js" in html
    assert 'id="dev-tools"' not in html
