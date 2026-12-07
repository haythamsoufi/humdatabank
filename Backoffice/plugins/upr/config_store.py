"""UPR plugin settings stored in ``plugin_data``."""

from __future__ import annotations

from pathlib import Path

from app.plugins.db_config import DbPluginConfig

PLUGIN_ID = "upr"

COUNTRY_GUIDANCE_DOC = "data-reporting/data-guidance-upr"
PNS_GUIDANCE_DOC = "data-reporting/data-guidance-upr-pns"

DEFAULT_CONFIG = {
    "entry_form": {
        # Assignment forms for country and PNS templates show a link to data guidance.
        "show_data_guidance": True,
    }
}

_store = DbPluginConfig(PLUGIN_ID, DEFAULT_CONFIG, plugin_root=Path(__file__).resolve().parent)

_TRUE = {"1", "on", "true", "yes"}


def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    return str(value).strip().lower() in _TRUE


def show_data_guidance() -> bool:
    """Whether assignment forms show the data-guidance notice."""
    return _flag(_store.get_setting("entry_form", "show_data_guidance", True))


def guidance_doc_for_template(template_id) -> str | None:
    """Documentation path for a UPR assignment template, without the ``.md`` suffix."""
    from plugins.upr.dashboards.catalog import (
        PLAN_TEMPLATE_ID,
        PNS_PLAN_TEMPLATE_ID,
        PNS_REPORT_TEMPLATE_ID,
        REPORT_TEMPLATE_ID,
    )

    try:
        template = int(template_id)
    except (TypeError, ValueError):
        return None
    if template in (PLAN_TEMPLATE_ID, REPORT_TEMPLATE_ID):
        return COUNTRY_GUIDANCE_DOC
    if template in (PNS_PLAN_TEMPLATE_ID, PNS_REPORT_TEMPLATE_ID):
        return PNS_GUIDANCE_DOC
    return None


def entry_form_guidance_doc(template_id) -> str:
    """Doc path to show on this assignment form, or ``""`` when the notice is off."""
    if not show_data_guidance():
        return ""
    return guidance_doc_for_template(template_id) or ""


def save_show_data_guidance(enabled: bool) -> bool:
    from app.plugins.plugin_utils import audit_plugin_settings_change

    before = _store.get_all_config()
    saved = _store.set_setting("entry_form", "show_data_guidance", bool(enabled))
    if saved:
        audit_plugin_settings_change(PLUGIN_ID, before, _store.get_all_config(), source="settings")
    return saved
