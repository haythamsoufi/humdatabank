"""Assignment-form data guidance notice."""

from __future__ import annotations

import pytest

from plugins.upr.config_store import (
    COUNTRY_GUIDANCE_DOC,
    PNS_GUIDANCE_DOC,
    entry_form_guidance_doc,
    guidance_doc_for_template,
)


@pytest.mark.unit
def test_country_templates_use_country_guidance():
    assert guidance_doc_for_template(24) == COUNTRY_GUIDANCE_DOC
    assert guidance_doc_for_template("33") == COUNTRY_GUIDANCE_DOC


@pytest.mark.unit
def test_pns_templates_use_pns_guidance():
    assert guidance_doc_for_template(22) == PNS_GUIDANCE_DOC
    assert guidance_doc_for_template(23) == PNS_GUIDANCE_DOC


@pytest.mark.unit
def test_other_templates_have_no_guidance():
    assert guidance_doc_for_template(25) is None
    assert guidance_doc_for_template(21) is None
    assert guidance_doc_for_template(None) is None
    assert guidance_doc_for_template("nope") is None


@pytest.mark.unit
def test_notice_is_empty_when_the_setting_is_off(monkeypatch):
    from plugins.upr import config_store

    monkeypatch.setattr(config_store, "show_data_guidance", lambda: False)
    assert entry_form_guidance_doc(24) == ""
    assert entry_form_guidance_doc(22) == ""


@pytest.mark.unit
def test_notice_follows_the_template_when_the_setting_is_on(monkeypatch):
    from plugins.upr import config_store

    monkeypatch.setattr(config_store, "show_data_guidance", lambda: True)
    assert entry_form_guidance_doc(33) == COUNTRY_GUIDANCE_DOC
    assert entry_form_guidance_doc(23) == PNS_GUIDANCE_DOC
    assert entry_form_guidance_doc(25) == ""


@pytest.mark.unit
def test_stored_flag_defaults_on_and_can_be_turned_off(monkeypatch):
    from plugins.upr import config_store

    monkeypatch.setattr(config_store._store, "get_setting", lambda section, key, default=None: default)
    assert config_store.show_data_guidance() is True
    monkeypatch.setattr(config_store._store, "get_setting", lambda section, key, default=None: False)
    assert config_store.show_data_guidance() is False


@pytest.mark.unit
def test_template_global_is_empty_when_the_plugin_is_inactive(app, monkeypatch):
    from plugins.upr import routes

    class _Manager:
        def is_plugin_active(self, plugin_id):
            return False

    monkeypatch.setattr(app, "plugin_manager", _Manager(), raising=False)
    with app.test_request_context():
        assert routes.upr_entry_guidance_doc(24) == ""


@pytest.mark.unit
def test_template_global_asks_the_plugin_when_active(app, monkeypatch):
    from plugins.upr import routes

    class _Manager:
        def is_plugin_active(self, plugin_id):
            return plugin_id == "upr"

    monkeypatch.setattr(app, "plugin_manager", _Manager(), raising=False)
    monkeypatch.setattr(
        "plugins.upr.config_store.entry_form_guidance_doc",
        lambda template_id: PNS_GUIDANCE_DOC if int(template_id) == 22 else "",
    )
    with app.test_request_context():
        assert routes.upr_entry_guidance_doc(22) == PNS_GUIDANCE_DOC
        assert routes.upr_entry_guidance_doc(21) == ""


@pytest.mark.unit
def test_save_entry_guidance_requires_login(client):
    response = client.post("/admin/plugins/upr/settings/entry-guidance", data={})
    assert response.status_code in (302, 401)


@pytest.mark.unit
def test_save_entry_guidance_stores_checked_and_unchecked(logged_in_sm_client, monkeypatch):
    saved = {}

    def _save(enabled):
        saved["enabled"] = enabled
        return True

    monkeypatch.setattr("plugins.upr.config_store.save_show_data_guidance", _save)
    on = logged_in_sm_client.post(
        "/admin/plugins/upr/settings/entry-guidance",
        data={"show_data_guidance": "1"},
    )
    assert on.status_code == 302
    assert "saved=guidance" in on.headers["Location"]
    assert saved["enabled"] is True

    off = logged_in_sm_client.post("/admin/plugins/upr/settings/entry-guidance", data={})
    assert off.status_code == 302
    assert saved["enabled"] is False


@pytest.mark.unit
def test_save_entry_guidance_forbids_focal_point(logged_in_focal_client):
    response = logged_in_focal_client.post(
        "/admin/plugins/upr/settings/entry-guidance",
        data={"show_data_guidance": "1"},
    )
    assert response.status_code in (302, 403)
