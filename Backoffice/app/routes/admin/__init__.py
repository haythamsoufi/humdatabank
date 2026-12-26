# File: Backoffice/app/routes/admin/__init__.py
"""
Admin Module - Centralized registration of all admin blueprints
"""

from flask import Blueprint, render_template, current_app, request, url_for, redirect
from werkzeug.routing.exceptions import BuildError
from app.utils.api.api_responses import json_forbidden, json_not_found, json_ok, json_server_error
from flask_login import current_user
from app import db
from app.routes.admin.shared import admin_required, admin_permission_required, permission_required, permission_required_any, system_manager_required
from app.utils.http.request_utils import is_json_request
from app.services import get_platform_stats
from app.services.organization.authorization_service import AuthorizationService
from app.services.platform.admin_dashboard_stats import (
    compute_dashboard_stats,
    dashboard_cache_key,
    get_dashboard_stats_cached,
)

# Import all admin module blueprints
from app.routes.admin.form_builder import bp as form_builder_bp
from app.routes.admin.user_management import bp as user_management_bp
from app.routes.admin.assignment_management import bp as assignment_management_bp
from app.routes.admin.project_management import bp as project_management_bp
from app.routes.admin.project_assignments import bp as project_assignments_bp
from app.routes.admin.content_management import bp as content_management_bp
from app.routes.admin.system_admin import bp as system_admin_bp
from app.routes.admin.analytics import bp as analytics_bp
from app.routes.admin.analytics_api import bp as analytics_api_bp
from app.routes.admin.utilities import bp as utilities_bp
from app.routes.admin.data_sync_imputation import bp as data_sync_imputation_bp
# UPR Excel import blueprints (upr_excel_import / upr_excel_import_legacy) are
# registered by plugins.upr.plugin.UprPlugin.get_additional_blueprints() via
# PluginManager.register_admin_feature_blueprints() below, not here.
from app.routes.admin.import_change_log import bp as import_change_log_bp
from app.routes.admin.settings import bp as settings_bp
from app.routes.admin.organization import bp as organization_bp
from app.routes.admin.monitoring import bp as monitoring_bp
from app.routes.admin.data_exploration import bp as data_exploration_bp
from app.routes.admin.api_management import bp as api_management_bp
from app.routes.admin.api_key_management import bp as api_key_management_bp
from app.routes.admin.security_dashboard import bp as security_dashboard_bp
from app.routes.admin.communication import bp as admin_communication_bp

# Admin documentation / onboarding (file-based markdown under Backoffice/docs)
from app.routes.admin.documentation import bp as admin_docs_bp

# Import plugin management route
from app.routes.admin.plugin_management import plugin_bp, plugin_static_bp, plugin_settings_bp

# Import AI management route
from app.routes.admin.ai_management import bp as ai_management_bp

# Import RBAC management route
from app.routes.admin.rbac_management import bp as rbac_management_bp
from app.routes.admin.governance_dashboard import bp as governance_dashboard_bp
from app.routes.admin.embed_management import bp as embed_management_bp
from app.routes.admin.chatgpt_plugin_review import bp as chatgpt_plugin_review_bp

# Create main admin blueprint
bp = Blueprint("admin", __name__, url_prefix="/admin")

# Attach routes to main admin bp (must import before register_blueprint(bp))
from app.routes.admin import validation_questions  # noqa: F401, E402
from app.routes.admin import validation_dashboard  # noqa: F401, E402
from app.routes.admin import validation_rules  # noqa: F401, E402

# Register all sub-blueprints
def register_admin_blueprints(app):
    """Register all admin blueprints with the main application"""
    # Register the main admin blueprint first
    app.register_blueprint(bp)

    # Register sub-blueprints
    app.register_blueprint(form_builder_bp)
    app.register_blueprint(user_management_bp)
    app.register_blueprint(assignment_management_bp)
    app.register_blueprint(project_management_bp)
    app.register_blueprint(project_assignments_bp)
    app.register_blueprint(content_management_bp)
    app.register_blueprint(system_admin_bp)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(analytics_api_bp)
    app.register_blueprint(utilities_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(data_sync_imputation_bp)
    app.register_blueprint(import_change_log_bp)
    app.register_blueprint(organization_bp)
    app.register_blueprint(monitoring_bp)
    app.register_blueprint(data_exploration_bp)
    app.register_blueprint(api_management_bp)
    app.register_blueprint(api_key_management_bp)
    app.register_blueprint(security_dashboard_bp)
    app.register_blueprint(admin_communication_bp)
    app.register_blueprint(admin_docs_bp)

    # Register plugin management blueprints
    app.register_blueprint(plugin_bp)
    app.register_blueprint(plugin_static_bp)
    app.register_blueprint(plugin_settings_bp)

    # Register AI management blueprint
    app.register_blueprint(ai_management_bp)

    # Register RBAC management blueprint
    app.register_blueprint(rbac_management_bp)

    # Register Governance dashboard blueprint
    app.register_blueprint(governance_dashboard_bp)

    # Register embed management blueprint
    app.register_blueprint(embed_management_bp)

    # Temporary ChatGPT plugin review-demo upload
    app.register_blueprint(chatgpt_plugin_review_bp)

    # Register admin-feature plugin blueprints (org-specific tools, always on)
    if hasattr(app, 'plugin_manager'):
        try:
            app.plugin_manager.register_admin_feature_blueprints()
        except Exception:
            app.logger.exception("Admin-feature plugin blueprint registration failed; continuing")

# Plugin management route
@bp.route("/plugins", methods=["GET"])
@admin_permission_required('admin.plugins.manage')
def plugin_management():
    """Plugin management dashboard"""
    # Return JSON for API requests (mobile app)
    if is_json_request():
        # Import plugin models if available
        try:
            from app.models.plugins import Plugin
            plugins = Plugin.query.all()
            plugins_data = []
            for plugin in plugins:
                plugins_data.append({
                    'id': plugin.id,
                    'name': plugin.name if hasattr(plugin, 'name') else None,
                    'description': plugin.description if hasattr(plugin, 'description') else None,
                    'is_active': plugin.is_active if hasattr(plugin, 'is_active') else False,
                    'version': plugin.version if hasattr(plugin, 'version') else None,
                })
            return json_ok(plugins=plugins_data, count=len(plugins_data))
        except ImportError:
            # If plugin model doesn't exist, return empty list
            return json_ok(plugins=[], count=0)

    return render_template("admin/plugin_management.html")


def _kobo_data_import_url_for_dashboard():
    """URL for the KoBo data-import wizard, or None if the route is not registered."""
    ep = "form_builder.kobo_data_import"
    if ep not in current_app.view_functions:
        return None
    try:
        return url_for(ep)
    except BuildError:
        return None


def _generic_sync_url_for_dashboard():
    """URL for the platform-native, generic Data Sync & Imputation tile.

    Distinct from the FDRS/UPR tiles below: it opens whichever *other* template
    (not FDRS, not UPR — those have their own product pages) is first accessible
    to the current user. See ``data_sync_imputation.data_sync_landing``.
    """
    ep = "data_sync_imputation.data_sync_landing"
    if ep not in current_app.view_functions:
        return None
    try:
        return url_for(ep)
    except BuildError:
        return None


def _fdrs_tools_url_for_dashboard():
    """URL for FDRS's own tools (Data Sync & Imputation), or None if not registered.

    Opens the real, usable tool directly (not the Settings/plugin-info page).
    Manage Publication is an in-page tab on that same FDRS tools surface.
    """
    ep = "fdrs.fdrs_tools"
    if ep not in current_app.view_functions:
        return None
    try:
        return url_for(ep)
    except BuildError:
        return None


def _upr_tools_url_for_dashboard():
    """URL for UPR's own tools (Data Sync & Imputation), or None if not registered.

    Same reasoning as ``_fdrs_tools_url_for_dashboard``: opens the real tool
    directly. Excel Import is an in-page tab on that same UPR tools surface.
    """
    ep = "upr.upr_tools"
    if ep not in current_app.view_functions:
        return None
    try:
        return url_for(ep)
    except BuildError:
        return None


# GET /admin/upr-tools is registered by plugins.upr.routes.upr_tools


# Legacy URL: API key admin UI now lives under /admin/api-management/api-keys
@bp.route("/api-keys", defaults={"subpath": None}, methods=["GET", "HEAD", "POST", "OPTIONS"])
@bp.route("/api-keys/<path:subpath>", methods=["GET", "HEAD", "POST", "OPTIONS"])
@admin_permission_required("admin.api.manage")
def legacy_api_key_admin_redirect(subpath=None):
    dest = "/admin/api-management/api-keys"
    if subpath:
        dest += "/" + subpath
    qs = request.query_string.decode()
    if qs:
        dest += "?" + qs
    return redirect(dest, code=301)


# Main admin dashboard route
@bp.route("/", methods=["GET"])
@admin_required
@system_manager_required
def admin_dashboard():
    """Main admin dashboard with overview statistics"""
    kobo_data_import_url = _kobo_data_import_url_for_dashboard()
    generic_sync_url = _generic_sync_url_for_dashboard()
    fdrs_tools_url = _fdrs_tools_url_for_dashboard()
    upr_tools_url = _upr_tools_url_for_dashboard()
    try:
        from app.services.organization.authorization_service import AuthorizationService

        can_view_analytics = AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(current_user, 'admin.analytics.view')
        can_view_assignments = AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(current_user, 'admin.assignments.view')
        can_manage_public_submissions = AuthorizationService.is_system_manager(current_user) or AuthorizationService.has_rbac_permission(current_user, 'admin.assignments.public_submissions.manage')

        # Use service for platform statistics
        stats = get_platform_stats(user_scoped=False)  # Admin sees all stats

        payload = get_dashboard_stats_cached(
            dashboard_cache_key(
                getattr(current_user, "id", None),
                can_view_analytics=can_view_analytics,
                can_view_assignments=can_view_assignments,
                can_manage_public_submissions=can_manage_public_submissions,
            ),
            lambda: compute_dashboard_stats(
                platform_stats=stats,
                can_view_analytics=can_view_analytics,
                can_view_assignments=can_view_assignments,
                can_manage_public_submissions=can_manage_public_submissions,
            ),
        )

        # Security audit metrics for dashboard widget
        security_audit_widget = {"high_risk_actions_30d": 0, "suspicious_logins_30d": 0, "failed_login_rate_30d": 0.0}
        if can_view_analytics:
            try:
                from app.services.platform.governance_metrics_service import _get_security_audit_metrics
                security_audit_widget = _get_security_audit_metrics()
                db.session.rollback()
            except Exception as e:
                current_app.logger.debug("Security audit metrics failed: %s", e)
                db.session.rollback()

        return render_template("admin/dashboard.html",
                             **payload,
                             security_audit_widget=security_audit_widget,
                             kobo_data_import_url=kobo_data_import_url,
                             generic_sync_url=generic_sync_url,
                             fdrs_tools_url=fdrs_tools_url,
                             upr_tools_url=upr_tools_url,
                             title="Admin Dashboard")

    except Exception as e:
        current_app.logger.error(f"Error loading admin dashboard: {e}", exc_info=True)
        db.session.rollback()
        return render_template("admin/dashboard.html",
                             user_count=0,
                             country_count=0,
                             template_count=0,
                             assignment_count=0,
                             indicator_bank_count=0,
                             public_submission_count=0,
                              recent_logins=0,
                              recent_submissions=0,
                              recent_activities=0,
                             active_users=0,
                             failed_logins_24h=0,
                             today_logins=0,
                             role_stats={'admin': 0, 'focal_point': 0},
                             active_sessions=0,
                             unresolved_security_events=0,
                             overdue_assignments=0,
                             pending_public_submissions_count=0,
                             security_audit_widget={"high_risk_actions_30d": 0, "suspicious_logins_30d": 0, "failed_login_rate_30d": 0.0},
                             kobo_data_import_url=kobo_data_import_url,
                             generic_sync_url=generic_sync_url,
                             fdrs_tools_url=fdrs_tools_url,
                             upr_tools_url=upr_tools_url,
                             title="Admin Dashboard",
                             dashboard_error="Error loading dashboard statistics")

# Template globals for admin module
@bp.app_template_global()
def user_has_permission(permission_name):
    """Template global for checking permissions"""
    if not current_user.is_authenticated:
        return False
    from app.services.organization.authorization_service import AuthorizationService
    return AuthorizationService.has_rbac_permission(current_user, permission_name)

# Template global for getting localized sector name (from shared module)
@bp.app_template_global()
def get_localized_sector_name(sector):
    """Template global for getting localized sector name."""
    from app.routes.admin.shared import get_localized_sector_name as _get_localized_sector_name
    return _get_localized_sector_name(sector)

@bp.app_template_global()
def get_localized_subsector_name(subsector):
    """Template global for getting localized subsector name."""
    from app.routes.admin.shared import get_localized_subsector_name as _get_localized_subsector_name
    return _get_localized_subsector_name(subsector)

# Error handlers for admin module
@bp.errorhandler(403)
def admin_forbidden(error):
    """Handle 403 errors in admin module"""
    if is_json_request():
        return json_forbidden('Access Forbidden', success=False)
    return render_template("admin/error.html",
                         error_code=403,
                         error_message="Access Forbidden",
                         title="Access Denied"), 403

@bp.errorhandler(404)
def admin_not_found(error):
    """Handle 404 errors in admin module"""
    if is_json_request():
        return json_not_found('Page Not Found', success=False)
    return render_template("admin/error.html",
                         error_code=404,
                         error_message="Page Not Found",
                         title="Page Not Found"), 404

@bp.errorhandler(500)
def admin_internal_error(error):
    """Handle 500 errors in admin module"""
    if is_json_request():
        return json_server_error('Internal Server Error', success=False)
    return render_template("admin/error.html",
                         error_code=500,
                         error_message="Internal Server Error",
                         title="Server Error"), 500
