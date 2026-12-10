"""NSD Projects: CBF monitoring on top of core project reporting.

Uses the core ``Project`` registry and ``entity_type=project`` assignments.
This plugin adds CBF field types, master import, relative Y1Qn slots, overview/PM/API.
"""
from typing import Any, Dict, List, Optional

from app.plugins.base import BaseFieldType, BasePlugin, DataExplorerTabConfig, SeedPermission, SeedRole

TEMPLATE_NAME_PREFIX = "NSD "

# who may use the NSD import and project overview pages (System Managers always can)
NSD_ADMIN_PERMISSION = "admin.nsd_funds.manage"
NSD_ADMIN_ROLE = "admin_nsd_funds"

# who may open the personal PM page (the projects that name them as IFRC project manager) and see the
# NSD funds tab in Explore Data. Deliberately WITHOUT an "admin." prefix: such codes make a user an "admin".
NSD_PM_PERMISSION = "nsd_funds.pm_overview"



class NsdLogframeFieldType(BaseFieldType):
    """Outcome / output / activity / indicator table (see static/js/nsd-logframe-field.js)."""

    @property
    def type_name(self) -> str:
        return "nsd_logframe"

    @property
    def display_name(self) -> str:
        return "NSD Outcomes and Outputs"

    @property
    def category(self) -> str:
        return "data"

    @property
    def description(self) -> str:
        return "Outcome/output tracking table for NSD funded initiatives"

    @property
    def icon(self) -> str:
        return "fas fa-sitemap"

    def get_form_builder_config(self) -> Dict[str, Any]:
        return {"title": "NSD Outcomes and Outputs", "icon": self.icon, "custom_template": "builder.html"}

    def get_entry_form_config(self) -> Dict[str, Any]:
        return {
            "template": "field.html",
            "es_module_path": "/plugins/static/nsd_projects/js/nsd-logframe-field.js",
            "es_module_class": "NsdLogframeField",
            "css_files": ["/plugins/static/nsd_projects/css/nsd-logframe-field.css"],
            "schema_version": "1.0.0",
            "data_attributes": ["data-field-id", "data-can-edit", "data-existing-data", "data-plugin-config"],
        }

    def validate_config(self, config: Dict[str, Any]) -> bool:
        config = config or {}
        return config.get("mode", "report") in ("report", "plan") and config.get("level", "full") in ("full", "output")

    def get_data_storage_config(self) -> Dict[str, Any]:
        # outcome/output structures of real projects exceed the 10 KB default
        return {"type": "json", "fields": [], "max_size": 2 * 1024 * 1024}


class NsdTrackingFieldType(BaseFieldType):
    """Read-only tracking table of an NSIA project (see static/js/nsd-tracking-field.js); stores nothing."""

    @property
    def type_name(self) -> str:
        return "nsd_tracking"

    @property
    def display_name(self) -> str:
        return "NSD Tracking table"

    @property
    def category(self) -> str:
        return "data"

    @property
    def description(self) -> str:
        return "Read-only table of outcomes, outputs and indicators across the reports of an NSIA project"

    @property
    def icon(self) -> str:
        return "fas fa-table"

    def get_form_builder_config(self) -> Dict[str, Any]:
        return {"title": "NSD Tracking table", "icon": self.icon, "custom_template": "builder_tracking.html"}

    def get_entry_form_config(self) -> Dict[str, Any]:
        return {
            "template": "field_tracking.html",
            "es_module_path": "/plugins/static/nsd_projects/js/nsd-tracking-field.js",
            "es_module_class": "NsdTrackingField",
            "css_files": ["/plugins/static/nsd_projects/css/nsd-tracking-field.css"],
            "schema_version": "1.0.0",
            "data_attributes": ["data-field-id", "data-can-edit", "data-existing-data", "data-plugin-config"],
        }

    def validate_config(self, config: Dict[str, Any]) -> bool:
        return True

    def get_data_storage_config(self) -> Dict[str, Any]:
        return {"type": "json", "fields": [], "max_size": 1024}


_LIST_MAX_ROWS = 200
_LIST_MAX_TEXT = 2000


_NSD_TEMPLATE_IDS: Dict[int, bool] = {}


def _is_nsd_template(template_id: Optional[int]) -> bool:
    if not template_id:
        return False
    cached = _NSD_TEMPLATE_IDS.get(int(template_id))
    if cached is not None:
        return cached
    from app.models import FormTemplate

    template = FormTemplate.query.get(int(template_id))
    name = (getattr(template, "name", None) or "") if template else ""
    is_nsd = name.startswith(TEMPLATE_NAME_PREFIX)
    _NSD_TEMPLATE_IDS[int(template_id)] = is_nsd
    return is_nsd


def _list_columns(config: Dict[str, Any]):
    cols = (config or {}).get("columns") or []
    if isinstance(cols, str):
        import json
        try:
            cols = json.loads(cols)
        except ValueError:
            return []
    return [c for c in cols if isinstance(c, dict) and c.get("key")]


class NsdListFieldType(BaseFieldType):
    """Add-rows list, legacy: new templates use a core matrix with rows added in the form (see static/js/nsd-list-field.js)."""

    @property
    def type_name(self) -> str:
        return "nsd_list"

    @property
    def display_name(self) -> str:
        return "NSD Add-rows List"

    @property
    def category(self) -> str:
        return "data"

    @property
    def description(self) -> str:
        return "Small list with an Add button, configured by columns"

    @property
    def icon(self) -> str:
        return "fas fa-list"

    def get_form_builder_config(self) -> Dict[str, Any]:
        return {"title": "NSD Add-rows List", "icon": self.icon, "custom_template": "builder_list.html"}

    def get_entry_form_config(self) -> Dict[str, Any]:
        return {
            "template": "field_list.html",
            "es_module_path": "/plugins/static/nsd_projects/js/nsd-list-field.js",
            "es_module_class": "NsdListField",
            "css_files": ["/plugins/static/nsd_projects/css/nsd-list-field.css"],
            "schema_version": "1.0.0",
            "data_attributes": ["data-field-id", "data-can-edit", "data-existing-data", "data-plugin-config"],
        }

    def validate_config(self, config: Dict[str, Any]) -> bool:
        cols = (config or {}).get("columns")
        if isinstance(cols, str):
            import json
            try:
                cols = json.loads(cols)
            except ValueError:
                return False
        return cols is None or (isinstance(cols, list) and all(isinstance(c, dict) and c.get("key") for c in cols))

    def get_data_storage_config(self) -> Dict[str, Any]:
        return {"type": "json", "fields": [], "max_size": 2 * 1024 * 1024}

    def normalize_value(self, data: Dict[str, Any], config: Dict[str, Any]):
        rows = data.get("rows") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            rows = data if isinstance(data, list) else []
        columns = _list_columns(config)
        kept = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            cleaned = {}
            for column in columns:
                key = column.get("key")
                if not key:
                    continue
                value = row.get(key)
                cleaned[key] = "" if value is None else str(value)
            if any(str(v).strip() for v in cleaned.values()):
                kept.append(cleaned)
        return {"rows": kept[:_LIST_MAX_ROWS]}

    def validate_value(self, data: Dict[str, Any], config: Dict[str, Any]):
        rows = data.get("rows") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None
        if len(rows) > _LIST_MAX_ROWS:
            return f"At most {_LIST_MAX_ROWS} rows"
        columns = _list_columns(config)
        for index, row in enumerate(rows, start=1):
            for column in columns:
                key = column.get("key")
                value = str((row or {}).get(key) or "").strip()
                if column.get("required") and not value:
                    return f"Row {index}: {column.get('label') or key} is required"
                if column.get("type") == "select" and value and value not in list(column.get("options") or []):
                    return f"Row {index}: {column.get('label') or key} must be one of the listed options"
                if len(value) > _LIST_MAX_TEXT:
                    return f"Row {index}: {column.get('label') or key} is too long"
        return None


class NsdProjectsPlugin(BasePlugin):
    def __init__(self):
        super().__init__()
        # registers the "new user gets project access" listener in every process that loads the plugin
        from plugins.nsd_projects import access_on_create  # noqa: F401
        from plugins.nsd_projects import models as _nsd_models  # noqa: F401  registers plugin tables

    @property
    def plugin_id(self) -> str:
        return "nsd_projects"

    @property
    def display_name(self) -> str:
        return "NSD Projects"

    @property
    def version(self) -> str:
        return "0.19.0"

    @property
    def description(self) -> str:
        return (
            "NSD funds monitoring (CBF and NSIA): project registry, per-project report cycles (Y1Q1…Final), "
            "MOMO-style overview and traffic lights, Outcomes/Outputs field, and master Excel import."
        )

    @property
    def author(self) -> str:
        return "IFRC NSD data team"

    def get_field_types(self) -> List:
        # nsd_list is kept for forms and reports that already use it; new templates use the core matrix
        return [NsdLogframeFieldType(), NsdListFieldType(), NsdTrackingFieldType()]

    def get_models(self) -> List:
        from plugins.nsd_projects.models import NsdDeadlineMark, NsdImportOwnership

        return [NsdDeadlineMark, NsdImportOwnership]

    def get_migrations(self) -> List[str]:
        return ["nsd_deadline_ownership"]

    def get_blueprint(self):
        from plugins.nsd_projects import bp, load_routes

        load_routes()
        return bp

    def get_additional_blueprints(self) -> list:
        from plugins.nsd_projects.api_routes import api_bp
        from plugins.nsd_projects.routes_overview import projects_bp
        from plugins.nsd_projects.routes_pm import pm_bp
        from plugins.nsd_projects.routes_settings import settings_bp

        return [projects_bp, api_bp, pm_bp, settings_bp]

    def get_settings(self) -> Dict[str, Any]:
        from plugins.nsd_projects.routes_settings import nsd_settings_status

        return nsd_settings_status()

    def get_api_endpoints(self) -> list:
        from plugins.nsd_projects.api_routes import API_ENDPOINTS

        return list(API_ENDPOINTS)

    def get_data_explorer_tab(self) -> DataExplorerTabConfig:
        return DataExplorerTabConfig(
            tab_id="nsd_funds",
            label="NSD funds",
            permission=NSD_PM_PERMISSION,
            priority=50,
            panel_template="plugins/nsd_projects/nsd_explorer/tab_panel.html",
            plugin_id=self.plugin_id,
            icon="fas fa-hand-holding-usd",
            manage_requires_system_manager=False,
        )

    def get_panel_render_context(self, flags: dict[str, bool], first_tab: str) -> dict[str, Any]:
        try:
            return self._nsd_panel_context(flags, first_tab)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("NSD Explore Data context failed")
            return {
                "explore_first_tab": first_tab,
                "nsd_my_projects": [],
                "nsd_all_projects": [],
                "nsd_can_edit_projects": False,
                "nsd_show_my_projects_tab": False,
                "nsd_show_all_projects_tab": False,
                "nsd_funds_default_subtab": "all-projects",
            }

    def _nsd_panel_context(self, flags: dict[str, bool], first_tab: str) -> dict[str, Any]:
        from flask_login import current_user
        from sqlalchemy.orm import joinedload

        from app import db
        from app.models.projects import Project
        from app.services.organization.authorization_service import AuthorizationService

        can_pm = AuthorizationService.has_rbac_permission(current_user, NSD_PM_PERMISSION)
        can_view_all = (
            AuthorizationService.is_system_manager(current_user)
            or AuthorizationService.has_rbac_permission(current_user, "admin.assignments.view")
            or AuthorizationService.has_rbac_permission(current_user, "admin.assignments.edit")
            or AuthorizationService.has_rbac_permission(current_user, NSD_ADMIN_PERMISSION)
        )
        can_edit = AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(
            current_user, "admin.assignments.edit"
        )

        base = (
            Project.query.options(joinedload(Project.country))
            .filter(Project.portfolio == "NSD")
        )
        my_projects: list[Project] = []
        all_projects: list[Project] = []
        if can_pm:
            email = (getattr(current_user, "email", "") or "").strip()
            if email:
                my_projects = (
                    base.filter(db.func.lower(Project.manager_email) == email.casefold())
                    .order_by(Project.reference.asc())
                    .all()
                )
        if can_view_all:
            all_projects = base.order_by(Project.reference.asc()).all()

        default_subtab = "my-projects" if can_pm else "all-projects"
        return {
            "explore_first_tab": first_tab,
            "nsd_my_projects": my_projects,
            "nsd_all_projects": all_projects,
            "nsd_can_edit_projects": can_edit,
            "nsd_show_my_projects_tab": can_pm,
            "nsd_show_all_projects_tab": can_view_all,
            "nsd_funds_default_subtab": default_subtab,
        }

    def get_assignment_badges(self, assignment_entity_statuses):
        from plugins.nsd_projects.badges import assignment_badges

        return assignment_badges(assignment_entity_statuses)

    def get_project_report_answers(self, reports):
        from plugins.nsd_projects.badges import project_report_answers

        return project_report_answers(reports)

    def get_project_admin_summary(self, project):
        if (getattr(project, "portfolio", None) or "").strip() != "NSD":
            return None
        from plugins.nsd_projects.overview import data as nsd_overview

        summary = nsd_overview.project_detail(getattr(project, "reference", None))
        return summary if isinstance(summary, dict) else None

    def get_project_report_types(self, project):
        if (getattr(project, "portfolio", None) or "").strip() != "NSD":
            return []
        from plugins.nsd_projects.constants import (
            FINAL_SLOT, FINAL_TEMPLATE_KEY, QUARTER_TEMPLATE_KEY, all_quarter_slots, is_nsia, nsia_slots,
        )
        from plugins.nsd_projects.schedule import _template_id

        if is_nsia(project.fund):
            kind_of = {"NSIA quarter": "quarter", "NSIA half": "semi_annual", "NSIA year": "annual",
                       "NSIA final report": "final"}
            return [
                {
                    "slot": slot,
                    "label": "Final" if slot == FINAL_SLOT else slot,
                    "template_id": _template_id(key),
                    "kind": kind_of[key],
                    "period_start": None,
                    "period_end": None,
                    "due_date": None,
                    "note": "",
                }
                for slot, key in nsia_slots()
            ]
        quarter_id = _template_id(QUARTER_TEMPLATE_KEY)
        final_id = _template_id(FINAL_TEMPLATE_KEY)
        types = [
            {
                "slot": slot,
                "label": slot,
                "template_id": quarter_id,
                "kind": "quarter",
                "period_start": None,
                "period_end": None,
                "due_date": None,
                "note": "",
            }
            for slot in all_quarter_slots()
        ]
        types.append(
            {
                "slot": FINAL_SLOT,
                "label": "Final",
                "template_id": final_id,
                "kind": "final",
                "period_start": None,
                "period_end": None,
                "due_date": None,
                "note": "",
            }
        )
        return types

    def get_project_card_facts(self, projects):
        """The amount granted on the dashboard card of NSD projects."""
        out = {}
        for project in projects or []:
            if (getattr(project, "portfolio", None) or "").strip() != "NSD" or project.amount_granted is None:
                continue
            out[project.id] = [f"CHF {float(project.amount_granted):,.0f}"]
        return out

    def get_project_report_kpi_slots(self, project):
        """Every NSD report row has the same three slots: Overall, Spending, Activities."""
        if (getattr(project, "portfolio", None) or "").strip() != "NSD":
            return []
        return [{"label": "Overall", "display": "dot"}, {"label": "Spending", "display": "value"},
                {"label": "Activities", "display": "dot"}]

    def get_project_report_label(self, project, slot):
        """NSIA reports are not all quarterly: Q2 is the semi-annual report and Q4 the annual one."""
        from flask_babel import gettext as _

        from plugins.nsd_projects.constants import is_nsia, parse_quarter_slot

        parsed = parse_quarter_slot(slot) if is_nsia(getattr(project, "fund", None)) else None
        if not parsed:
            return None
        year, quarter = parsed
        if quarter == 2:
            return _("Y%(year)s semi-annual", year=year)
        if quarter == 4:
            return _("Y%(year)s annual", year=year)
        return _("Y%(year)s Q%(quarter)s", year=year, quarter=quarter)

    def get_nav_items(self):
        from app.plugins.base import NavItem

        return [NavItem(label="NSD funds", endpoint="nsd_projects.home", section="form-data-management",
                        icon="fas fa-diagram-project", permission=NSD_ADMIN_PERMISSION, priority=1)]

    def get_landing_url(self, user):
        """NSD admins land on the NSD programme page (core never redirects System Managers)."""
        from flask import url_for

        from app.services.organization.authorization_service import AuthorizationService

        if not AuthorizationService.has_rbac_permission(user, NSD_ADMIN_PERMISSION):
            return None
        return url_for("nsd_projects.home")

    def get_portfolio_team_permissions(self):
        """NSD admins open every NSD project, and no other programme's."""
        return {"NSD": NSD_ADMIN_PERMISSION}

    def get_portfolio_tabs(self, portfolio_key, projects, monitoring):
        """The Deadlines tab of the NSD programme page (after MOMO's Deadlines Tracker), loaded when opened."""
        if (portfolio_key or "").strip() != "NSD":
            return []
        from flask import url_for
        from flask_login import current_user

        from app.services.organization.authorization_service import AuthorizationService

        if not AuthorizationService.has_rbac_permission(current_user, NSD_ADMIN_PERMISSION):
            return []
        from flask_babel import gettext as _

        return [{
            "id": "deadlines",
            "label": _("Deadlines"),
            "icon": "fas fa-calendar-check",
            "url": url_for("nsd_projects.deadlines_panel"),
            "styles": [url_for("plugin_static.serve_plugin_static", plugin_name=self.plugin_id, filename="css/nsd-deadlines.css")],
            "scripts": [url_for("plugin_static.serve_plugin_static", plugin_name=self.plugin_id, filename="js/nsd-deadlines.js")],
        }]

    def get_project_report_layout(self, assigned_form):
        """NSD reports open as a plain form, like MOMO's report pages."""
        from app.models.projects import Project

        project = Project.query.get(assigned_form.project_id) if getattr(assigned_form, "project_id", None) else None
        if project is None or (project.portfolio or "").strip() != "NSD":
            return None
        return "plain"

    def get_project_report_heading(self, assigned_form):
        """"CBF Quarterly review, Year 1, Quarter 1" with the reporting period under it, as in MOMO."""
        import re

        from app.models.projects import Project
        from app.services.projects.service import parse_cycle_slot

        project = Project.query.get(assigned_form.project_id) if getattr(assigned_form, "project_id", None) else None
        if project is None or (project.portfolio or "").strip() != "NSD":
            return None
        fund = (project.fund or "").strip()
        slot = parse_cycle_slot(assigned_form.period_name) or ""
        match = re.match(r"^Y(\d+)Q(\d+)$", slot, re.IGNORECASE)
        from plugins.nsd_projects.constants import is_nsia, nsia_key_for_slot, total_years

        if is_nsia(fund):
            key = nsia_key_for_slot(slot)
            year = int(match.group(1)) if match else None
            years = total_years(project.start_date, project.end_date)
            of = f" of {years}" if years else ""
            name = (project.title or "").strip()
            if key == "NSIA quarter":
                title = f"NSIA Quarterly review, Year {year}, Quarter {int(match.group(2))} - {name}"
            elif key == "NSIA half":
                title = f"NSIA semi-annual report, Year {year}{of} - {name}"
            elif key == "NSIA year":
                title = f"NSIA Annual Report - Year {year}{of} - {name}"
            else:
                title = "NSIA Final Report"
            if match:
                start, end = assigned_form.period_start, assigned_form.period_end
            else:
                start, end = project.start_date, project.end_date
            subtitle = f"Reporting period: {start.strftime('%d/%m/%Y')} - {end.strftime('%d/%m/%Y')}" if start and end else ""
            return {"title": title.strip(" -"), "subtitle": subtitle}
        if match:
            title = f"{fund} Quarterly review, Year {int(match.group(1))}, Quarter {int(match.group(2))}"
            start, end = assigned_form.period_start, assigned_form.period_end
        else:
            title = f"{fund} Final Report"
            start, end = project.start_date, project.end_date
        subtitle = f"{start.strftime('%d/%m/%Y')} – {end.strftime('%d/%m/%Y')}" if start and end else ""
        return {"title": title.strip(), "subtitle": subtitle}

    def get_project_overview_url(self, project, user):
        """The read-only, MOMO-style page of an NSD project, for its project manager and the NSD team."""
        if (getattr(project, "portfolio", None) or "").strip() != "NSD" or not getattr(project, "reference", None):
            return None
        from flask import url_for

        from app.services.projects.access import can_see_project

        # a National Society focal point has no project page: their card opens the final report
        if not can_see_project(user, project):
            return None
        return url_for("nsd_pm.project_detail", reference=project.reference)

    def project_report_audience(self, project, slot: str):
        """Final reports include focal points; every NSD cycle includes project managers and the NSD team."""
        if (getattr(project, "portfolio", None) or "").strip() != "NSD":
            return []
        from plugins.nsd_projects.constants import FINAL_SLOT, focal_may_report, parse_quarter_slot
        from plugins.nsd_projects.importer.restrictions import ensure_nsd_access_groups

        label = (slot or "").strip()
        if label != FINAL_SLOT and not parse_quarter_slot(label):
            return []
        groups = ensure_nsd_access_groups()
        role_ids = [int(groups["pm"].id), int(groups["team"].id)]
        if focal_may_report(project.fund, label):
            role_ids.insert(0, int(groups["focal"].id))
        return role_ids

    def get_seed_permissions(self) -> List[SeedPermission]:
        return [
            SeedPermission(
                code=NSD_ADMIN_PERMISSION,
                name="NSD funds: overview",
                description="Open the NSD project overview",
            ),
            SeedPermission(
                code=NSD_PM_PERMISSION,
                name="NSD funds: my projects",
                description="Open the NSD funds tab in Explore Data and the personal page of the projects that name "
                            "the user as IFRC project manager",
            ),
        ]

    def get_seed_roles(self) -> List[SeedRole]:
        return [
            SeedRole(
                code=NSD_ADMIN_ROLE,
                name="Admin: NSD funds",
                description="Opens the NSD project overview. Who may open an NSD report is an "
                            "Access Group on that assignment, not this role. The master import is System Manager only.",
                # NSD_ADMIN_PERMISSION opens every NSD project (get_portfolio_team_permissions), not other
                # programmes'; the assignment.* rights below therefore reach NSD reports only.
                permission_codes=[
                    NSD_ADMIN_PERMISSION, NSD_PM_PERMISSION,
                    "admin.assignments.view", "admin.assignments.edit", "admin.assignments.entities.status",
                    "assignment.view", "assignment.enter", "assignment.submit",
                    "assignment.approve", "assignment.reopen",
                ],
            ),
        ]

    def is_admin_feature(self) -> bool:
        # the NSD master import page stays registered even while the plugin is inactive
        return True

    def get_entry_form_header_html(self, assignment_entity_status: Any) -> str:
        """Back link on NSD report forms. Empty for every other template, without further queries."""
        try:
            form = getattr(assignment_entity_status, "assigned_form", None)
            template_id = getattr(form, "template_id", None) if form is not None else None
            if not _is_nsd_template(template_id):
                return ""
            project_id = getattr(form, "project_id", None)
            if not project_id:
                return ""
            from markupsafe import escape
            from flask import url_for
            from app.models.projects import Project

            project = Project.query.get(project_id)
            if project is None or (project.portfolio or "").strip() != "NSD" or not project.reference:
                return ""
            href = url_for("nsd_pm.project_detail", reference=project.reference)
            title = escape(project.title or project.reference)
            return f'<p class="nsd-report-back"><a href="{escape(href)}">{title}</a></p>'
        except Exception:
            return ""

    def get_entry_form_assets(self, template_id: Optional[int]) -> List[Dict[str, str]]:
        if template_id is None:
            return []
        from flask import url_for
        from app.models import FormTemplate

        template = FormTemplate.query.get(template_id)
        name = (getattr(template, "name", None) or "") if template else ""
        if not name.startswith(TEMPLATE_NAME_PREFIX):
            return []

        def asset(filename: str) -> str:
            return url_for("plugin_static.serve_plugin_static", plugin_name=self.plugin_id, filename=filename)

        return [
            {"kind": "stylesheet", "url": asset("css/nsd-projects.css")},
            {"kind": "stylesheet", "url": asset("css/nsd-logframe-field.css")},
            {"kind": "stylesheet", "url": asset("css/nsd-list-field.css")},
            {"kind": "stylesheet", "url": asset("css/nsd-tracking-field.css")},
            {"kind": "script", "url": asset("js/nsd-projects.js")},
        ]
