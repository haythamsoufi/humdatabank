"""Global Award: MARC logframe on core project reporting."""

from __future__ import annotations

from typing import Any, Dict, List

from app.plugins.base import BasePlugin, DataExplorerTabConfig, SeedPermission, SeedRole
from plugins.metadata import FirstPartyPluginMetadata

from plugins.global_award.constants import (
    ADMIN_PERMISSION,
    ADMIN_ROLE,
    EXPLORE_PERMISSION,
    EXPLORE_ROLE,
    EXPLORE_TAB_ID,
    PLUGIN_ID,
    TEMPLATE_NAME,
)


def _owns_template(template_id) -> bool:
    """True when ``template_id`` is the published Global Award form."""
    if not template_id:
        return False
    try:
        from app.models import FormTemplate, FormTemplateVersion

        row = (
            FormTemplate.query.join(
                FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id
            )
            .filter(FormTemplate.id == int(template_id), FormTemplateVersion.name == TEMPLATE_NAME)
            .first()
        )
    except (TypeError, ValueError):
        return False
    return row is not None


class GlobalAwardPlugin(FirstPartyPluginMetadata, BasePlugin):
    @property
    def plugin_id(self) -> str:
        return PLUGIN_ID

    @property
    def display_name(self) -> str:
        return "Global Award"

    @property
    def version(self) -> str:
        return "0.13.9"

    @property
    def description(self) -> str:
        return (
            "Global Award (IFRC MARC) logframe. Imports the mastersheet into a "
            "form template, linking indicator-bank rows where they match and "
            "creating questions for the rest, plus one project per country. "
            "A second workbook (Sectoral Interventions) adds each country's "
            "sectors, PMER focal points and project managers, and creates "
            "their users in the Global Award access group. "
            "Data Explorer shows coverage, targets vs reported values, a "
            "presentation, and an A4 report."
        )

    def get_blueprint(self):
        from plugins.global_award.routes import bp

        return bp

    def get_settings(self) -> Dict[str, Any]:
        from plugins.global_award.routes import settings_status

        return settings_status()

    def get_data_explorer_tabs(self) -> List[DataExplorerTabConfig]:
        return [
            DataExplorerTabConfig(
                tab_id=EXPLORE_TAB_ID,
                label="Global Award",
                permission=EXPLORE_PERMISSION,
                priority=55,
                panel_template="plugins/global_award/explorer/tab_panel.html",
                plugin_id=self.plugin_id,
                icon="fas fa-award",
                manage_requires_system_manager=False,
            ),
        ]

    def get_assignment_workflow_calendar(self, assignment_entity_status):
        """Country, region, Geneva and DHR due dates for Workflow progress."""
        from plugins.global_award.workflow_calendar import assignment_workflow_calendar

        return assignment_workflow_calendar(assignment_entity_status)

    def get_project_report_types(self, project):
        from plugins.global_award.constants import PORTFOLIO, TEMPLATE_NAME
        from plugins.global_award.importer.schedule import official_cycles

        if (getattr(project, "portfolio", None) or "").strip() != PORTFOLIO:
            return []
        from app.models import FormTemplate, FormTemplateVersion

        row = (
            FormTemplate.query.join(
                FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id
            )
            .filter(FormTemplateVersion.name == TEMPLATE_NAME)
            .with_entities(FormTemplate.id)
            .first()
        )
        template_id = int(row[0]) if row else None
        types = []
        for cycle in official_cycles():
            types.append(
                {
                    "slot": cycle.slot,
                    "label": cycle.slot,
                    "template_id": template_id,
                    "kind": cycle.kind,
                    "period_start": cycle.start,
                    "period_end": cycle.end,
                    "due_date": cycle.country_due,
                    "note": (
                        f"Region {cycle.region_due.strftime('%d/%m/%Y')}"
                        f" · Geneva {cycle.geneva_due.strftime('%d/%m/%Y')}"
                        f" · DHR {cycle.dhr_due.strftime('%d/%m/%Y')}"
                    ),
                }
            )
        return types

    def project_report_audience(self, project, slot: str):
        """Every Global Award reporting cycle is limited to the Global Award access group."""
        del slot
        from plugins.global_award.constants import PORTFOLIO

        if (getattr(project, "portfolio", None) or "").strip() != PORTFOLIO:
            return []
        try:
            from plugins.global_award.importer.users import ensure_access_group

            group, _created = ensure_access_group()
        except Exception:
            import logging

            logging.getLogger(__name__).warning("Global Award access group lookup failed", exc_info=True)
            return []
        return [int(group.id)]

    def get_section_heading_html(self, section, *, surface: str) -> str:
        """Logframe level chip. The entry form shows none."""
        from flask import render_template

        from plugins.global_award.section_heading import badge_kind

        kind = badge_kind(section, surface)
        if not kind:
            return ""
        return render_template("plugins/global_award/section_kind_badge.html", kind=kind)

    def get_entry_form_assets(self, template_id=None):
        """The activation split script, only on the Global Award template."""
        if not _owns_template(template_id):
            return []
        from plugins.global_award.routes import ga_static_url

        return [
            {"kind": "stylesheet", "url": ga_static_url("css/activations.css")},
            {"kind": "script", "url": ga_static_url("js/activations.js")},
            {"kind": "script", "url": ga_static_url("js/guidance.js")},
        ]

    def get_entry_form_header_html(self, assignment_entity_status) -> str:
        """Guidance URL for the entry-form notice. The header itself shows no extra button."""
        form = getattr(assignment_entity_status, "assigned_form", None)
        template_id = getattr(form, "template_id", None) if form is not None else None
        if not _owns_template(template_id):
            return ""
        from markupsafe import escape
        from flask import url_for

        from plugins.global_award.constants import GUIDANCE_DOC

        href = url_for("help_docs.view_doc", doc_path=GUIDANCE_DOC)
        return f'<span id="ga-guidance-url" data-url="{escape(href)}" hidden></span>'

    def save_entry_extras(self, assignment_entity_status, form):
        """Refuse a submit whose activation breakdown does not add up to the overall."""
        from plugins.global_award.activations import check_posted_form

        return check_posted_form(form)

    def after_entry_save(self, assignment_entity_status, form) -> None:
        """Drop the saved breakdown once the answer is no."""
        from plugins.global_award.activations import clear_store_when_gate_is_no

        clear_store_when_gate_is_no(assignment_entity_status)

    def get_export_hidden_item_ids(self, assignment_entity_status) -> List[int]:
        """The breakdown store is working state, not an answer. Exports leave it out."""
        from plugins.global_award.activations import hidden_store_item_ids

        return hidden_store_item_ids(assignment_entity_status)

    def get_api_hidden_item_ids(self) -> List[int]:
        """The data API leaves the breakdown store out. Its figures are in the plugin table."""
        from plugins.global_award.activations import api_hidden_item_ids

        return api_hidden_item_ids()

    def get_api_data_tables(self, scope: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """``activation_breakdown``: one row per report, indicator and slice, for the data API."""
        from plugins.global_award.activations import activation_breakdown_rows

        rows = activation_breakdown_rows(
            template_id=scope.get("template_id"),
            submission_ids=[scope["submission_id"]] if scope.get("submission_id") else None,
            assignment_ids=scope.get("assignment_ids"),
            country_ids=scope.get("country_ids"),
            period_name=scope.get("period_name"),
            item_id=scope.get("item_id"),
        )
        return {"activation_breakdown": rows} if rows else {}

    def get_export_blocks(self, assignment_entity_status) -> List[Dict[str, Any]]:
        """The activation breakdown as a table, since its figures live outside the form items."""
        from plugins.global_award.activations import activation_breakdown_block

        block = activation_breakdown_block(assignment_entity_status)
        return [block] if block else []

    def get_seed_permissions(self) -> List[SeedPermission]:
        return [
            SeedPermission(
                code=ADMIN_PERMISSION,
                name="Global Award: import",
                description="Open Global Award settings and import the MARC logframe",
            ),
            SeedPermission(
                code=EXPLORE_PERMISSION,
                name="Data Explorer: Global Award",
                description="Access the Global Award tab in Data Explorer",
            ),
        ]

    def get_seed_roles(self) -> List[SeedRole]:
        return [
            SeedRole(
                code=ADMIN_ROLE,
                name="Admin: Global Award",
                description="Imports the Global Award logframe and opens the plugin settings.",
                permission_codes=[ADMIN_PERMISSION, EXPLORE_PERMISSION],
            ),
            SeedRole(
                code=EXPLORE_ROLE,
                name="Admin: Data Explorer (Global Award)",
                description="Access the Global Award tab in Data Explorer.",
                permission_codes=[EXPLORE_PERMISSION],
            ),
        ]

    def is_admin_feature(self) -> bool:
        return True
