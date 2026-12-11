"""HTML / form-based user CRUD routes and access-request management."""

from app.utils.database.transactions import request_transaction_rollback, safe_rollback
from app.utils.common.datetime_helpers import utcnow
from collections import defaultdict
import re

from flask import render_template, request, flash, redirect, url_for, current_app
from flask_login import current_user
from werkzeug.exceptions import HTTPException

from app import db
from app.models import User, Country, UserEntityPermission, CountryAccessRequest, UserLoginLog
from app.services.organization.country_access_request_service import (
    count_pending_country_access_requests_needing_action,
    pending_country_access_requests_query,
    processed_country_access_requests_query,
    reconcile_fulfilled_pending_country_access_requests,
)
from app.models.enums import EntityType
from app.forms.system import UserForm
from app.routes.admin.shared import permission_required, permission_required_any
from app.utils.forms.form_localization import get_localized_country_name
from app.services.platform.user_analytics_service import log_admin_action
from app.services.platform.user_analytics_query_service import get_user_management_overview_stats
from app.services.organization.authorization_service import AuthorizationService
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_bad_request, json_forbidden, json_ok, json_server_error
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.http.pagination_params import clamp_int
from app.utils.organization.entity_groups import get_enabled_entity_groups
from app.utils.profiles.profile_utils import PROFILE_COLORS
from app.models.system import UserDevice
from app.utils.auth.azure_b2c_config import is_azure_b2c_configured
from app.utils.organization.country_utils import get_countries_by_region_with_part_of

from . import bp
from .helpers import (
    _apply_role_type_and_implications,
    _selected_role_type_for_rerender,
    _get_allowed_non_country_entity_types,
    _is_azure_sso_enabled,
    _normalize_user_email_for_comparison,
    _compute_role_type_for_user_id,
    _filter_requested_admin_roles_for_actor,
    _filter_role_choices_for_actor,
    apply_scoped_entity_replace,
    _get_countries_by_region,
    _set_user_rbac_roles,
    _requested_access_group_ids,
    _ensure_user_has_default_rbac_role,
    _get_user_deletion_preview,
    _cascade_delete_user_related,
    _get_translator_form_context,
    _apply_user_translator_languages,
    _critical_rbac_roles_integrity_ok,
    _get_role_codes_by_id,
    _get_missing_rbac_role_codes_for_display,
    _RESTRICTED_RBAC_ROLE_CODES,
    _assignment_access_form_context,
    _apply_assignment_access_from_request,
)


USERS_PER_PAGE_DEFAULT = 1000
USERS_PER_PAGE_MAX = 5000


# === User Management Routes ===
@bp.route("/users", methods=["GET"])
@permission_required('admin.users.view')
def manage_users():
    # Default ordering for the Users grid: stable, predictable by primary key.
    # Server-side pagination (DB-5): the grid is client-side (AG Grid), so the default page is
    # large; ``?page=`` / ``?per_page=`` bound memory and the IN (...) lists below.
    page = clamp_int(request.args.get("page"), 1, minimum=1, maximum=100000)
    per_page = clamp_int(request.args.get("per_page"), USERS_PER_PAGE_DEFAULT, minimum=1, maximum=USERS_PER_PAGE_MAX)
    users_pagination = User.query.order_by(User.id.asc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    users = users_pagination.items
    # Plain ids: a savepoint/session rollback below must not force per-row refreshes of `users`.
    page_user_ids = [u.id for u in users]
    # Preload RBAC roles and access groups for display (avoid N+1 queries in templates).
    # Access Groups share rbac_user_role but are not permission roles.
    rbac_roles_by_user_id = {}
    access_groups_by_user_id = {}
    try:
        from app.models.rbac import RbacUserRole, RbacRole
        user_ids = page_user_ids
        user_roles = RbacUserRole.query.filter(RbacUserRole.user_id.in_(user_ids)).all() if user_ids else []
        role_ids = list({ur.role_id for ur in user_roles})
        roles = RbacRole.query.filter(RbacRole.id.in_(role_ids)).all() if role_ids else []
        roles_by_id = {r.id: r for r in roles}
        for ur in user_roles:
            r = roles_by_id.get(ur.role_id)
            if not r:
                continue
            entry = {"id": r.id, "code": r.code, "name": r.name}
            if getattr(r, "is_group", False):
                access_groups_by_user_id.setdefault(ur.user_id, []).append(entry)
            else:
                rbac_roles_by_user_id.setdefault(ur.user_id, []).append(entry)
        for groups in access_groups_by_user_id.values():
            groups.sort(key=lambda item: (item.get("name") or "").casefold())
    except Exception as e:
        current_app.logger.warning("rbac_roles_by_user_id query failed: %s", e, exc_info=True)
        safe_rollback(reason="manage_users_rbac_roles")
        rbac_roles_by_user_id = {}
        access_groups_by_user_id = {}

    # Preload entity permission counts + country names (avoid N+1 queries in templates)
    entity_counts_by_user_id = {}
    user_countries_by_id = {}
    fds_members_by_user_id = {}
    try:
        from sqlalchemy import func

        user_ids = page_user_ids
        users_by_id = {u.id: u for u in users}
        if user_ids:
            # Counts by (user_id, entity_type)
            rows = (
                db.session.query(
                    UserEntityPermission.user_id,
                    UserEntityPermission.entity_type,
                    func.count(UserEntityPermission.id),
                )
                .filter(UserEntityPermission.user_id.in_(user_ids))
                .group_by(UserEntityPermission.user_id, UserEntityPermission.entity_type)
                .all()
            )
            for uid, etype, cnt in rows:
                entity_counts_by_user_id.setdefault(int(uid), {})[str(etype)] = int(cnt or 0)

            # Country names per user
            country_rows = (
                db.session.query(
                    UserEntityPermission.user_id,
                    Country.name,
                    Country.fds_member_user_id,
                )
                .join(Country, Country.id == UserEntityPermission.entity_id)
                .filter(
                    UserEntityPermission.user_id.in_(user_ids),
                    UserEntityPermission.entity_type == "country",
                )
                .order_by(Country.name.asc())
                .all()
            )
            # FDS members may sit on another page of the (paginated) user list: load the missing ones.
            missing_fds_ids = {
                int(row[2]) for row in country_rows
                if row[2] is not None and int(row[2]) not in users_by_id
            }
            if missing_fds_ids:
                for extra_user in User.query.filter(User.id.in_(missing_fds_ids)).all():
                    users_by_id[extra_user.id] = extra_user
            fds_members_by_target = {}
            for uid, cname, fds_member_user_id in country_rows:
                target_user_id = int(uid)
                user_countries_by_id.setdefault(target_user_id, []).append(cname)
                if fds_member_user_id is None:
                    continue
                fds_member = users_by_id.get(int(fds_member_user_id))
                if not fds_member:
                    continue
                members = fds_members_by_target.setdefault(target_user_id, {})
                member = members.setdefault(
                    fds_member.id,
                    {
                        "id": fds_member.id,
                        "name": fds_member.name or fds_member.email,
                        "email": fds_member.email,
                        "active": bool(fds_member.active),
                        "countries": [],
                    },
                )
                member["countries"].append(cname)

            fds_members_by_user_id = {
                uid: sorted(
                    members.values(),
                    key=lambda member: (member["name"] or "").casefold(),
                )
                for uid, members in fds_members_by_target.items()
            }
    except Exception as e:
        current_app.logger.warning("entity_counts/user_countries query failed: %s", e, exc_info=True)
        safe_rollback(reason="manage_users_entity_counts")
        entity_counts_by_user_id = {}
        user_countries_by_id = {}
        fds_members_by_user_id = {}

    last_login_by_user_id = {}
    try:
        from sqlalchemy import func

        user_ids = page_user_ids
        if user_ids:
            last_login_rows = (
                db.session.query(
                    UserLoginLog.user_id,
                    func.max(UserLoginLog.timestamp),
                )
                .filter(
                    UserLoginLog.user_id.in_(user_ids),
                    UserLoginLog.event_type == "login_success",
                )
                .group_by(UserLoginLog.user_id)
                .all()
            )
            last_login_by_user_id = {
                int(uid): ts for uid, ts in last_login_rows if uid is not None and ts is not None
            }
    except Exception as e:
        current_app.logger.warning("last_login_by_user_id query failed: %s", e, exc_info=True)
        safe_rollback(reason="manage_users_last_login")
        last_login_by_user_id = {}

    # Get all countries and group by region
    countries_by_region = defaultdict(list)
    all_countries = Country.query.order_by(Country.region, Country.name).all()
    for country in all_countries:
        region_name = country.region if country.region else "Unassigned Region"
        countries_by_region[region_name].append(country)

    pending_requests_count = count_pending_country_access_requests_needing_action()

    can_view_analytics = (
        AuthorizationService.is_system_manager(current_user)
        or AuthorizationService.has_rbac_permission(current_user, 'admin.analytics.view')
    )
    user_overview_stats = get_user_management_overview_stats(
        include_analytics=can_view_analytics,
    )

    return render_template("admin/user_management/users.html",
                           users=users,
                           users_pagination=users_pagination,
                           title="Users",
                           Country=Country,
                           countries_by_region=countries_by_region,
                           get_localized_country_name=get_localized_country_name,
                           pending_requests_count=pending_requests_count,
                           user_overview_stats=user_overview_stats,
                           can_view_analytics=can_view_analytics,
                           rbac_roles_by_user_id=rbac_roles_by_user_id,
                           access_groups_by_user_id=access_groups_by_user_id,
                           entity_counts_by_user_id=entity_counts_by_user_id,
                           user_countries_by_id=user_countries_by_id,
                           fds_members_by_user_id=fds_members_by_user_id,
                           last_login_by_user_id=last_login_by_user_id)

@bp.route("/access-requests", methods=["GET"])
@permission_required_any('admin.access_requests.view', 'admin.users.edit')
def access_requests():
    """List and manage country access requests."""
    from app.services.platform.app_settings_service import get_auto_approve_access_requests
    from app.services.organization.country_access_request_service import AUTO_RESOLVED_ADMIN_NOTE
    from app.services.organization.country_service import (
        get_fds_member_filter_options,
        user_is_fds_member,
    )

    reconcile_fulfilled_pending_country_access_requests()
    from sqlalchemy.orm import joinedload

    pending_requests = (
        pending_country_access_requests_query()
        .options(
            joinedload(CountryAccessRequest.user),
            joinedload(CountryAccessRequest.country).joinedload(Country.fds_member_user),
        )
        .order_by(CountryAccessRequest.created_at.asc())
        .all()
    )

    processed_base = processed_country_access_requests_query()
    processed_requests_total = processed_base.count()
    processed_requests_limit = 500
    processed_requests = (
        processed_base.options(
            joinedload(CountryAccessRequest.user),
            joinedload(CountryAccessRequest.country).joinedload(Country.fds_member_user),
            joinedload(CountryAccessRequest.processed_by),
        )
        .order_by(
            CountryAccessRequest.processed_at.desc().nullslast(),
            CountryAccessRequest.created_at.desc(),
        )
        .limit(processed_requests_limit)
        .all()
    )

    fds_member_options = get_fds_member_filter_options()
    default_fds_member_user_id = (
        current_user.id if user_is_fds_member(current_user.id) else None
    )

    from app.services.organization.authorization_service import AuthorizationService
    from app.services.platform.app_settings_service import (
        get_access_request_confirmation_email_enabled,
        get_fds_access_request_digest_settings,
    )
    from app.services.email.fds_access_request_digest import (
        get_fds_access_request_digest_last_sent_summary,
    )
    from app.utils.common.datetime_helpers import ORG_TIMEZONE_LABEL

    can_manage_fds_digest = AuthorizationService.is_system_manager(current_user)
    fds_digest_settings = get_fds_access_request_digest_settings() if can_manage_fds_digest else None
    fds_digest_last_sent = (
        get_fds_access_request_digest_last_sent_summary() if can_manage_fds_digest else None
    )

    return render_template(
        "admin/user_management/access_requests.html",
        title="Country Access Requests",
        pending_requests=pending_requests,
        processed_requests=processed_requests,
        processed_requests_total=processed_requests_total,
        processed_requests_limit=processed_requests_limit,
        auto_approve_enabled=get_auto_approve_access_requests(),
        auto_resolved_admin_note=AUTO_RESOLVED_ADMIN_NOTE,
        fds_member_options=fds_member_options,
        default_fds_member_user_id=default_fds_member_user_id,
        can_manage_fds_digest=can_manage_fds_digest,
        fds_access_request_digest_enabled=(
            bool(fds_digest_settings.get("enabled", True)) if fds_digest_settings else False
        ),
        fds_access_request_digest_local_hour=(
            int(fds_digest_settings.get("local_hour", 7)) if fds_digest_settings else 7
        ),
        fds_access_request_digest_timezone_label=ORG_TIMEZONE_LABEL,
        fds_digest_last_sent=fds_digest_last_sent,
        access_request_confirmation_email_enabled=(
            get_access_request_confirmation_email_enabled() if can_manage_fds_digest else False
        ),
    )


@bp.route("/access-requests/digest-send", methods=["POST"])
@permission_required_any('admin.access_requests.view', 'admin.users.edit')
def send_access_requests_digest_now():
    """Manually trigger FDS access request digest emails (system managers only)."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.email.fds_access_request_digest import run_fds_access_request_digest_job

    if not AuthorizationService.is_system_manager(current_user):
        flash("Only system managers can send digest emails manually.", "danger")
        return redirect(url_for("user_management.access_requests"))

    try:
        result = run_fds_access_request_digest_job(manual=True)
    except Exception:
        current_app.logger.exception("manual FDS access request digest failed")
        flash(GENERIC_ERROR_MESSAGE, "danger")
        return redirect(url_for("user_management.access_requests"))

    if result.skip_reason:
        flash(result.skip_reason, "warning")
    elif result.sent_count:
        flash(
            f"Digest sent to {result.sent_count} FDS member(s)."
            + (f" {result.skipped_count} skipped." if result.skipped_count else "")
            + (f" {result.failed_count} failed." if result.failed_count else ""),
            "success" if not result.failed_count else "warning",
        )
    elif result.failed_count:
        flash(f"Digest run failed for {result.failed_count} recipient(s).", "danger")
    elif result.skipped_count:
        flash(f"No emails sent ({result.skipped_count} recipient(s) skipped).", "info")
    else:
        flash("Digest run completed; no emails were sent.", "info")

    return redirect(url_for("user_management.access_requests"))


@bp.route("/access-requests/digest-settings", methods=["POST"])
@permission_required_any('admin.access_requests.view', 'admin.users.edit')
def update_access_requests_digest_settings():
    """Update FDS access request digest schedule (system managers only)."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.platform.app_settings_service import (
        set_access_request_confirmation_email_enabled,
        set_fds_access_request_digest_settings,
    )

    if not AuthorizationService.is_system_manager(current_user):
        flash("Only system managers can change digest email settings.", "danger")
        return redirect(url_for("user_management.access_requests"))

    saved_confirmation = request.form.get("access_request_confirmation_email_present") == "1"
    try:
        ok = set_fds_access_request_digest_settings(
            enabled=request.form.get("fds_access_request_digest_enabled") == "1",
            local_hour=request.form.get("fds_access_request_digest_local_hour", 7),
            user_id=current_user.id,
        )
        if ok and saved_confirmation:
            ok = set_access_request_confirmation_email_enabled(
                enabled=request.form.get("access_request_confirmation_email_enabled") == "1",
                user_id=current_user.id,
            )
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("user_management.access_requests"))
    except Exception:
        current_app.logger.exception("set_fds_access_request_digest_settings failed")
        flash(GENERIC_ERROR_MESSAGE, "danger")
        return redirect(url_for("user_management.access_requests"))

    if ok:
        flash(
            "Email settings saved." if saved_confirmation else "Digest email settings saved.",
            "success",
        )
    else:
        flash("Failed to save digest email settings.", "danger")
    return redirect(url_for("user_management.access_requests"))

@bp.route("/access-requests/<int:request_id>/approve", methods=["POST"])
@permission_required('admin.access_requests.approve')
def approve_access_request(request_id):
    """Approve a country access request and grant the permission."""
    req = CountryAccessRequest.query.get_or_404(request_id)
    if req.status != 'pending':
        flash("This request has already been processed.", "info")
        return redirect(url_for("user_management.access_requests"))
    try:
        # Grant permission
        user = User.query.get_or_404(req.user_id)
        country = Country.query.get_or_404(req.country_id)
        user.add_entity_permission(entity_type='country', entity_id=country.id)
        # Mark request as approved
        req.status = 'approved'
        req.processed_by_user_id = current_user.id
        req.processed_at = db.func.now()

        db.session.flush()  # Flush before logging

        # Log admin action
        log_admin_action(
            action_type='access_request_approve',
            description=f'Approved country access request for {user.email} to {country.name}',
            target_type='country_access_request',
            target_id=request_id,
            target_description=f'User: {user.email}, Country: {country.name}',
            new_values={
                'user_id': user.id,
                'user_email': user.email,
                'country_id': country.id,
                'country_name': country.name,
                'status': 'approved'
            },
            risk_level='low'
        )

        db.session.flush()

        # After commit: a notification hash collision rolls the session back.
        from app.services.notification.core import queue_user_added_to_countries_notification
        queue_user_added_to_countries_notification(user.id, [country.id])

        flash(f"Approved access for {user.email} to {country.name}.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("Could not approve request.", "danger")
    return redirect(url_for("user_management.access_requests"))

@bp.route("/access-requests/<int:request_id>/reject", methods=["POST"])
@permission_required('admin.access_requests.reject')
def reject_access_request(request_id):
    """Reject a country access request."""
    req = CountryAccessRequest.query.get_or_404(request_id)
    if req.status != 'pending':
        flash("This request has already been processed.", "info")
        return redirect(url_for("user_management.access_requests"))
    try:
        user = User.query.get(req.user_id)
        country = Country.query.get(req.country_id)

        req.status = 'rejected'
        req.processed_by_user_id = current_user.id
        req.processed_at = db.func.now()

        db.session.flush()  # Flush before logging

        # Log admin action
        log_admin_action(
            action_type='access_request_reject',
            description=f'Rejected country access request for {user.email if user else "unknown"} to {country.name if country else "unknown"}',
            target_type='country_access_request',
            target_id=request_id,
            target_description=f'User: {user.email if user else "unknown"}, Country: {country.name if country else "unknown"}',
            new_values={
                'user_id': req.user_id,
                'user_email': user.email if user else None,
                'country_id': req.country_id,
                'country_name': country.name if country else None,
                'status': 'rejected'
            },
            risk_level='low'
        )

        db.session.flush()
        flash("Request rejected.", "info")
    except Exception as e:
        current_app.logger.error(
            "reject_access_request failed for request_id=%s: %s",
            request_id,
            e,
            exc_info=True,
        )
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
    return redirect(url_for("user_management.access_requests"))

@bp.route("/access-requests/approve-all", methods=["POST"])
@permission_required('admin.access_requests.approve')
def approve_all_access_requests():
    """Approve all pending country access requests at once."""
    reconcile_fulfilled_pending_country_access_requests()
    pending = pending_country_access_requests_query().all()
    if not pending:
        flash("No pending requests to approve.", "info")
        return redirect(url_for("user_management.access_requests"))

    approved_count = 0
    errors = []
    approved_country_ids_by_user_id = defaultdict(list)
    for req in pending:
        try:
            user = User.query.get(req.user_id)
            country = Country.query.get(req.country_id)
            if not user or not country:
                continue
            user.add_entity_permission(entity_type='country', entity_id=country.id)
            req.status = 'approved'
            req.processed_by_user_id = current_user.id
            req.processed_at = db.func.now()
            db.session.flush()

            log_admin_action(
                action_type='access_request_approve',
                description=f'Bulk-approved country access request for {user.email} to {country.name}',
                target_type='country_access_request',
                target_id=req.id,
                target_description=f'User: {user.email}, Country: {country.name}',
                new_values={
                    'user_id': user.id,
                    'user_email': user.email,
                    'country_id': country.id,
                    'country_name': country.name,
                    'status': 'approved'
                },
                risk_level='low'
            )
            db.session.flush()

            approved_country_ids_by_user_id[user.id].append(country.id)
            approved_count += 1
        except Exception as e:
            errors.append("Validation error.")

    # One notification (and one instant email) per user for this whole batch,
    # after the approval commits. A duplicate notification hash rolls the
    # session back, which used to erase the grant while the flash still said approved.
    from app.services.notification.core import queue_user_added_to_countries_notification
    for user_id, country_ids in approved_country_ids_by_user_id.items():
        queue_user_added_to_countries_notification(user_id, country_ids)

    if approved_count:
        flash(f"Approved {approved_count} request(s).", "success")
    if errors:
        flash(f"{len(errors)} request(s) could not be approved.", "danger")
    return redirect(url_for("user_management.access_requests"))


@bp.route("/access-requests/user/<int:user_id>/approve-all", methods=["POST"])
@permission_required('admin.access_requests.approve')
def approve_user_access_requests(user_id):
    """Approve all pending country access requests for one user."""
    user = User.query.get_or_404(user_id)
    reconcile_fulfilled_pending_country_access_requests(user_id=user_id)
    pending = pending_country_access_requests_query().filter_by(user_id=user_id).all()
    if not pending:
        flash("No pending requests to approve for this user.", "info")
        return redirect(url_for("user_management.access_requests"))

    approved_count = 0
    errors = []
    approved_country_ids = []
    for req in pending:
        try:
            country = Country.query.get(req.country_id)
            if not country:
                continue
            user.add_entity_permission(entity_type='country', entity_id=country.id)
            req.status = 'approved'
            req.processed_by_user_id = current_user.id
            req.processed_at = db.func.now()
            db.session.flush()

            log_admin_action(
                action_type='access_request_approve',
                description=f'Bulk-approved country access request for {user.email} to {country.name}',
                target_type='country_access_request',
                target_id=req.id,
                target_description=f'User: {user.email}, Country: {country.name}',
                new_values={
                    'user_id': user.id,
                    'user_email': user.email,
                    'country_id': country.id,
                    'country_name': country.name,
                    'status': 'approved'
                },
                risk_level='low'
            )
            db.session.flush()

            approved_country_ids.append(country.id)
            approved_count += 1
        except Exception:
            errors.append("Validation error.")

    # After commit. See approve_all_access_requests: notifying inline rolls
    # back the grant when this user already has a bulk "added to country teams"
    # notification (same hash for every batch).
    if approved_country_ids:
        from app.services.notification.core import queue_user_added_to_countries_notification
        queue_user_added_to_countries_notification(user.id, approved_country_ids)

    if approved_count:
        flash(f"Approved {approved_count} request(s) for {user.email}.", "success")
    if errors:
        flash(f"{len(errors)} request(s) could not be approved.", "danger")
    return redirect(url_for("user_management.access_requests"))


@bp.route("/access-requests/user/<int:user_id>/reject-all", methods=["POST"])
@permission_required('admin.access_requests.reject')
def reject_user_access_requests(user_id):
    """Reject all pending country access requests for one user."""
    user = User.query.get_or_404(user_id)
    reconcile_fulfilled_pending_country_access_requests(user_id=user_id)
    pending = pending_country_access_requests_query().filter_by(user_id=user_id).all()
    if not pending:
        flash("No pending requests to reject for this user.", "info")
        return redirect(url_for("user_management.access_requests"))

    rejected_count = 0
    errors = []
    for req in pending:
        try:
            country = Country.query.get(req.country_id)
            req.status = 'rejected'
            req.processed_by_user_id = current_user.id
            req.processed_at = db.func.now()
            db.session.flush()

            log_admin_action(
                action_type='access_request_reject',
                description=(
                    f'Bulk-rejected country access request for {user.email} '
                    f'to {country.name if country else "unknown"}'
                ),
                target_type='country_access_request',
                target_id=req.id,
                target_description=(
                    f'User: {user.email}, Country: {country.name if country else "unknown"}'
                ),
                new_values={
                    'user_id': user.id,
                    'user_email': user.email,
                    'country_id': req.country_id,
                    'country_name': country.name if country else None,
                    'status': 'rejected'
                },
                risk_level='low'
            )
            db.session.flush()
            rejected_count += 1
        except Exception:
            errors.append("Validation error.")

    if rejected_count:
        flash(f"Rejected {rejected_count} request(s) for {user.email}.", "info")
    if errors:
        flash(f"{len(errors)} request(s) could not be rejected.", "danger")
    return redirect(url_for("user_management.access_requests"))


@bp.route("/users/new", methods=["GET", "POST"])
@permission_required('admin.users.create')
def new_user():
    """Admin route to add a new user.

    Normally, when Azure AD B2C is configured, identity is fully owned by the
    IdP: accounts are auto-created on first SSO sign-in (see
    auth.azure_callback) and manual creation is blocked — this closed a
    pentest finding where an admin could redirect an *existing* account by
    changing its email (see docs/security/pentest-praudit-20260430-response.md,
    Finding #4). System Managers are still let through here as a deliberate,
    narrow exception so they can *pre-provision* an account (roles/entity
    access) ahead of someone's first sign-in. This does not reopen Finding #4:
      - Only System Managers (already RBAC superusers, able to grant any role
        to any user regardless of this feature) get the exception; every
        other admin stays fully blocked, exactly as before.
      - This can only create a brand-new row — an EXISTING user's email can
        still never be changed here or in edit_user() while B2C is configured.
      - The duplicate-email guard below still stops this from shadowing/
        hijacking an existing account.
    """
    from app.services.organization.authorization_service import AuthorizationService

    sso_configured = is_azure_b2c_configured()
    current_is_sys_mgr = AuthorizationService.is_system_manager(current_user)

    if sso_configured and not current_is_sys_mgr:
        actor_id = None
        try:
            if getattr(current_user, "is_authenticated", False):
                actor_id = current_user.id
        except Exception:
            pass
        current_app.logger.info(
            "Admin user create blocked: Azure AD B2C is configured and actor is not a System Manager (actor_id=%s).",
            actor_id,
        )
        flash(
            "New accounts are created through Azure AD B2C sign-in. Only a System Manager can pre-add an "
            "account ahead of someone's first sign-in.",
            "warning",
        )
        return redirect(url_for("user_management.manage_users"))

    form = UserForm()
    enabled_entity_groups = get_enabled_entity_groups()
    allowed_non_country_entity_types = _get_allowed_non_country_entity_types()
    from app.models.rbac import RbacRole
    azure_sso_enabled = _is_azure_sso_enabled()
    can_assign_rbac_roles = AuthorizationService.has_rbac_permission(current_user, "admin.users.roles.assign")
    can_manage_entity_grants_create = (
        current_is_sys_mgr
        or AuthorizationService.has_rbac_permission(current_user, 'admin.users.grants.manage')
    )
    can_manage_assignment_access_create = (
        current_is_sys_mgr
        or AuthorizationService.has_rbac_permission(current_user, 'admin.assignments.access.manage')
    )

    # Only a system manager can assign the System Manager RBAC role
    sys_role = RbacRole.query.filter_by(code="system_manager").first()
    if sys_role and not current_is_sys_mgr:
        # Hide from choices
        form.rbac_roles.choices = [(rid, label) for (rid, label) in (form.rbac_roles.choices or []) if rid != sys_role.id]

    # Prevent privilege escalation: non-system-managers cannot assign certain high-privilege roles.
    restricted_role_ids = set()
    try:
        rows = RbacRole.query.filter(RbacRole.code.in_(_RESTRICTED_RBAC_ROLE_CODES)).with_entities(RbacRole.id).all()
        restricted_role_ids = {int(r[0]) for r in rows if r and r[0] is not None}
    except Exception as e:
        current_app.logger.debug("restricted_role_ids query failed: %s", e)
        restricted_role_ids = set()
    rbac_integrity_ok = _critical_rbac_roles_integrity_ok(_RESTRICTED_RBAC_ROLE_CODES, restricted_role_ids)
    if not current_is_sys_mgr and restricted_role_ids:
        form.rbac_roles.choices = [
            (rid, label)
            for (rid, label) in (form.rbac_roles.choices or [])
            if int(rid) not in restricted_role_ids
        ]

    # Fail CLOSED (not open): if RBAC has been seeded but restricted_role_ids
    # couldn't be verified as complete (see _critical_rbac_roles_integrity_ok),
    # block RBAC role assignment entirely for non-system-managers rather than
    # silently letting through whichever restriction we couldn't confirm.
    if not current_is_sys_mgr and not rbac_integrity_ok:
        can_assign_rbac_roles = False

    # If the current admin cannot assign roles, do not render/validate roles on this form.
    # (We will apply a safe default RBAC role on the backend.)
    if not can_assign_rbac_roles:
        form.rbac_roles.choices = []
    else:
        # Non-system-managers can only assign admin roles they already have.
        # (They may still assign non-admin roles like assignment_* as needed.)
        if not current_is_sys_mgr and (form.rbac_roles.choices or []):
            form.rbac_roles.choices = _filter_role_choices_for_actor(form.rbac_roles.choices, current_user)

    if form.validate_on_submit():
        # Normalize so a differently-cased/whitespace-padded entry still matches
        # the email Azure SSO will send on first sign-in (auth.azure_callback
        # normalizes the same way) and still collides with an existing row.
        email = (form.email.data or "").strip().lower()
        password = form.password.data
        name = form.name.data
        title = form.title.data
        assigned_country_ids = form.countries.data if 'countries' in enabled_entity_groups else []

        # Check if a user with this email already exists
        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            flash("A user with this email address already exists.", "danger")
        else:
            # Check for restricted role assignments
            has_restricted_role = False
            # Defense-in-depth fail-closed check: if RBAC integrity couldn't be
            # verified (see rbac_integrity_ok above), reject role assignment for
            # non-system-managers outright instead of relying solely on the
            # sys_role/plugins_role lookups below, which themselves depend on the
            # same RBAC data that may be incomplete.
            if not current_is_sys_mgr and not rbac_integrity_ok and (form.rbac_roles.data or []):
                flash(
                    "RBAC role data looks incomplete, so role assignment is "
                    "temporarily disabled for non-System-Managers. Ask a System "
                    "Manager to run `flask rbac seed`.",
                    "danger",
                )
                has_restricted_role = True

            if sys_role and (sys_role.id in (form.rbac_roles.data or [])) and not AuthorizationService.is_system_manager(current_user):
                flash("Only a System Manager can assign the System Manager role.", "danger")
                has_restricted_role = True

            plugins_role = RbacRole.query.filter_by(code="admin_plugins_manager").first()
            if plugins_role and (plugins_role.id in (form.rbac_roles.data or [])) and not AuthorizationService.is_system_manager(current_user):
                flash("Only a System Manager can assign the Plugins role.", "danger")
                has_restricted_role = True

            if not has_restricted_role:
                # For Azure SSO deployments, passwords are managed externally (users may have no local password).
                # For local auth deployments, require a password when creating a new user.
                if (not azure_sso_enabled) and (not password):
                    flash("Password is required to create a new user.", "danger")
                else:
                    # Validate password strength before creating the user (local auth only).
                    if (not azure_sso_enabled) and password:
                        from app.utils.auth.password_validator import validate_password_strength
                        pw_valid, pw_errors = validate_password_strength(password)
                        if not pw_valid:
                            for err in pw_errors:
                                form.password.errors.append(err)
                            flash("Password does not meet strength requirements: " + " ".join(pw_errors), "warning")
                            return redirect(url_for("user_management.new_user"))

                    # Create new user
                    new_user = User(email=email, name=name, title=title)
                    pc = (form.profile_color.data or "").strip() if getattr(form, "profile_color", None) else ""
                    new_user.profile_color = pc if pc else "#3B82F6"
                    if (not azure_sso_enabled) and password:
                        new_user.set_password(password)

                    # Persist user early so we can reference new_user.id for related rows
                    db.session.add(new_user)
                    db.session.flush()  # Flush to get the user ID

                    # Assign countries to the new user (requires grants permission).
                    if 'countries' in enabled_entity_groups and assigned_country_ids and can_manage_entity_grants_create:
                        selected_countries = [
                            c for c in Country.query.filter(Country.id.in_(assigned_country_ids)).all()
                            if AuthorizationService.can_delegate_entity_access(
                                current_user, EntityType.country.value, c.id
                            )
                        ]
                        if len(selected_countries) != len(set(assigned_country_ids)):
                            flash("Some countries were not assigned because they are outside your scope.", "warning")
                        assigned_country_ids = [c.id for c in selected_countries]
                        for country in selected_countries:
                            db.session.add(UserEntityPermission(
                                user_id=new_user.id,
                                entity_type=EntityType.country.value,
                                entity_id=country.id
                            ))
                    elif not can_manage_entity_grants_create:
                        assigned_country_ids = []

                    reconcile_fulfilled_pending_country_access_requests(
                        user_id=new_user.id,
                        processed_by_user_id=current_user.id,
                        country_ids=assigned_country_ids or None,
                        log_actions=True,
                    )

                    # Assign RBAC roles (best-effort; no-op if RBAC not migrated)
                    if can_assign_rbac_roles and getattr(form, "rbac_roles", None) is not None and getattr(form.rbac_roles, "choices", None):
                        requested_role_ids = list(form.rbac_roles.data or [])
                        if (not current_is_sys_mgr) and restricted_role_ids:
                            requested_role_ids = [rid for rid in requested_role_ids if int(rid) not in restricted_role_ids]
                        # Backend enforcement: role_type defaults (focal point vs admin).
                        role_type = request.form.get("role_type")
                        requested_role_ids = _apply_role_type_and_implications(
                            requested_role_ids,
                            role_type=role_type,
                        )
                        if not current_is_sys_mgr:
                            requested_role_ids, dropped = _filter_requested_admin_roles_for_actor(requested_role_ids, current_user)
                            if dropped:
                                flash("Some admin roles were not applied because you can only assign admin roles you already have.", "warning")
                        # Access Groups share the membership table; merge them in so
                        # _set_user_rbac_roles (which replaces all roles) keeps them.
                        requested_role_ids = list(requested_role_ids) + _requested_access_group_ids(form)
                        _set_user_rbac_roles(new_user, requested_role_ids)
                    else:
                        _ensure_user_has_default_rbac_role(new_user, default_role_code="assignment_viewer")

                    _apply_user_translator_languages(
                        new_user.id,
                        can_manage=_get_translator_form_context().get('can_manage_translator_languages', False),
                    )

                    # Handle entity permissions from form (NS Structure and Secretariat).
                    # Requires admin.users.grants.manage or system manager.
                    entity_permissions = []
                    if can_manage_entity_grants_create:
                        entity_permissions = request.form.getlist('entity_permissions')
                        permissions_by_type = {}
                        for perm_str in entity_permissions:
                            if ':' in perm_str:
                                entity_type, entity_id = perm_str.split(':', 1)
                                try:
                                    entity_id = int(entity_id)
                                    if entity_type != EntityType.country.value and entity_type in allowed_non_country_entity_types:
                                        permissions_by_type.setdefault(entity_type, []).append(entity_id)
                                except (ValueError, TypeError):
                                    continue
                        for entity_type, entity_ids in permissions_by_type.items():
                            for entity_id in entity_ids:
                                if not AuthorizationService.can_delegate_entity_access(
                                    current_user, entity_type, entity_id
                                ):
                                    flash("Some entities were not assigned because they are outside your scope.", "warning")
                                    continue
                                db.session.add(UserEntityPermission(
                                    user_id=new_user.id,
                                    entity_type=entity_type,
                                    entity_id=entity_id
                                ))
                    db.session.flush()

                    _apply_assignment_access_from_request(
                        new_user, can_manage=can_manage_assignment_access_create
                    )

                    # Log admin action for user creation
                    log_admin_action(
                        action_type='user_create',
                        description=(
                            f'Created new user: {new_user.email}'
                            + (' (pre-provisioned ahead of SSO sign-in)' if sso_configured else '')
                        ),
                        target_type='user',
                        target_id=new_user.id,
                        target_description=f'{new_user.name or new_user.email}',
                        new_values={
                            'email': new_user.email,
                            'name': new_user.name,
                            'title': new_user.title,
                            'profile_color': new_user.profile_color,
                            'country_ids': assigned_country_ids or [],
                            'entity_permissions': entity_permissions,
                            'assignment_access_mode': new_user.assignment_access_mode,
                            'assignment_access_ids': sorted(int(a.id) for a in new_user.selected_assignments),
                            'assignment_access_template_ids': sorted(
                                int(t.id) for t in new_user.selected_assignment_templates
                            ),
                            'pre_provisioned_for_sso': sso_configured,
                        },
                        risk_level='medium'
                    )

                    # Commit before emailing: the email helpers commit/roll back the session
                    # themselves, and the user must never be emailed about an account that
                    # later rolls back.
                    db.session.commit()
                    new_user_email = new_user.email

                    send_welcome = bool(getattr(getattr(form, "send_welcome_email", None), "data", True))
                    if not send_welcome:
                        flash(f"User {new_user_email} created successfully. No welcome email was sent.", "success")
                        return redirect(url_for("user_management.manage_users"))

                    welcome_sent = False
                    try:
                        from app.services.email.service import send_welcome_email
                        welcome_sent = bool(send_welcome_email(new_user))
                    except Exception as e:
                        current_app.logger.error(f"Failed to send welcome email to {new_user_email}: {e}", exc_info=True)
                    if not welcome_sent:
                        # Clear any failed session state so the request's auto-commit doesn't 500.
                        safe_rollback(reason="welcome_email_failed")

                    if welcome_sent:
                        flash(f"User {new_user_email} created successfully. A welcome email has been sent.", "success")
                    else:
                        flash(f"User {new_user_email} created successfully.", "success")
                        flash(
                            "The welcome email could not be sent. You can retry it from the "
                            "Communication Center's email delivery log.",
                            "warning",
                        )
                    return redirect(url_for("user_management.manage_users"))

    # Fetch countries and group by region for the template
    countries_by_region, part_of_programs, part_of_category_to_countries, part_of_text_groups = (
        get_countries_by_region_with_part_of()
    )

    return render_template("admin/user_management/user_form.html",
                           form=form,
                           title="Add New User",
                           countries_by_region=countries_by_region,
                           part_of_programs=part_of_programs,
                           part_of_category_to_countries=part_of_category_to_countries,
                           part_of_text_groups=part_of_text_groups,
                           get_localized_country_name=get_localized_country_name,
                           enabled_entity_types=enabled_entity_groups,
                           azure_sso_enabled=azure_sso_enabled,
                           selected_role_type=_selected_role_type_for_rerender(form),
                           profile_palette_hexes=PROFILE_COLORS,
                           role_codes_by_id=_get_role_codes_by_id(),
                           missing_rbac_role_codes=_get_missing_rbac_role_codes_for_display(current_is_sys_mgr),
                           **_assignment_access_form_context(
                               None, can_manage=can_manage_assignment_access_create
                           ),
                           **_get_translator_form_context())

@bp.route("/users/edit_user/<int:user_id>", methods=["GET", "POST"])
@permission_required('admin.users.edit')
def edit_user(user_id):
    """Admin route to edit an existing user."""
    user = User.query.get_or_404(user_id)
    form = UserForm()
    enabled_entity_groups = get_enabled_entity_groups()
    allowed_non_country_entity_types = _get_allowed_non_country_entity_types()
    from app.services.organization.authorization_service import AuthorizationService
    from app.models.rbac import RbacRole
    azure_sso_enabled = _is_azure_sso_enabled()

    sys_role = RbacRole.query.filter_by(code="system_manager").first()
    current_is_sys_mgr = AuthorizationService.is_system_manager(current_user)
    user_is_sys_mgr = AuthorizationService.is_system_manager(user)
    can_assign_rbac_roles = AuthorizationService.has_rbac_permission(current_user, "admin.users.roles.assign")
    editing_self = bool(
        getattr(current_user, "is_authenticated", False)
        and int(getattr(current_user, "id", 0) or 0) == int(getattr(user, "id", 0) or 0)
    )
    target_is_admin = bool(AuthorizationService.is_admin(user))

    # Only System Managers can modify *other* admins.
    if (not current_is_sys_mgr) and (not editing_self) and target_is_admin:
        flash("Only a System Manager can modify an admin user.", "danger")
        return redirect(url_for("user_management.manage_users"))

    # Prevent privilege escalation: non-system-managers cannot change their own RBAC roles.
    # Keep roles visible but read-only on the frontend.
    roles_read_only = bool(editing_self and not current_is_sys_mgr)
    if roles_read_only:
        can_assign_rbac_roles = False

    # Entity grants (countries, NS structure, secretariat) require a dedicated permission.
    # System managers are always allowed; actors editing themselves are blocked unless SM.
    can_manage_entity_grants = (
        current_is_sys_mgr
        or AuthorizationService.has_rbac_permission(current_user, 'admin.users.grants.manage')
    )
    entity_grants_locked = not can_manage_entity_grants or (editing_self and not current_is_sys_mgr)
    assignment_access_locked = not (
        current_is_sys_mgr
        or AuthorizationService.has_rbac_permission(current_user, 'admin.assignments.access.manage')
    ) or (editing_self and not current_is_sys_mgr)

    # Only a system manager can assign the System Manager RBAC role
    if sys_role and not current_is_sys_mgr:
        form.rbac_roles.choices = [(rid, label) for (rid, label) in (form.rbac_roles.choices or []) if rid != sys_role.id]

    # Prevent privilege escalation: non-system-managers cannot assign certain high-privilege roles.
    restricted_role_ids = set()
    try:
        rows = RbacRole.query.filter(RbacRole.code.in_(_RESTRICTED_RBAC_ROLE_CODES)).with_entities(RbacRole.id).all()
        restricted_role_ids = {int(r[0]) for r in rows if r and r[0] is not None}
    except Exception as e:
        current_app.logger.debug("restricted_role_ids query failed: %s", e)
        restricted_role_ids = set()
    rbac_integrity_ok = _critical_rbac_roles_integrity_ok(_RESTRICTED_RBAC_ROLE_CODES, restricted_role_ids)
    if not current_is_sys_mgr and restricted_role_ids:
        form.rbac_roles.choices = [
            (rid, label)
            for (rid, label) in (form.rbac_roles.choices or [])
            if int(rid) not in restricted_role_ids
        ]

    # Fail CLOSED (not open): if RBAC has been seeded but restricted_role_ids
    # couldn't be verified as complete (see _critical_rbac_roles_integrity_ok),
    # block RBAC role assignment entirely for non-system-managers rather than
    # silently letting through whichever restriction we couldn't confirm.
    if not current_is_sys_mgr and not rbac_integrity_ok:
        can_assign_rbac_roles = False

    # If the current admin cannot assign roles, do not render/validate roles on this form.
    # (We will preserve existing RBAC roles on save.)
    if not can_assign_rbac_roles and not roles_read_only:
        form.rbac_roles.choices = []
    else:
        # Non-system-managers can only assign admin roles they already have.
        if (not current_is_sys_mgr) and can_assign_rbac_roles and (form.rbac_roles.choices or []):
            form.rbac_roles.choices = _filter_role_choices_for_actor(form.rbac_roles.choices, current_user)

    if form.validate_on_submit():
        # Enforce RBAC restrictions around System Manager / Plugins roles.
        # Redirect (rather than re-render) so the page always has full template
        # context (preferences, devices, role-type state, ...).
        if user_is_sys_mgr and not current_is_sys_mgr:
            flash("Only a System Manager can modify a System Manager user.", "danger")
            return redirect(url_for("user_management.edit_user", user_id=user.id))
        # Defense-in-depth fail-closed check: if RBAC integrity couldn't be
        # verified (see rbac_integrity_ok above), reject role changes for
        # non-system-managers outright instead of relying solely on the
        # sys_role/plugins_role lookups below, which themselves depend on the
        # same RBAC data that may be incomplete.
        if not current_is_sys_mgr and not rbac_integrity_ok and (form.rbac_roles.data or []):
            flash(
                "RBAC role data looks incomplete, so role changes are temporarily "
                "disabled for non-System-Managers. Ask a System Manager to run "
                "`flask rbac seed`.",
                "danger",
            )
            return redirect(url_for("user_management.edit_user", user_id=user.id))
        if sys_role and (sys_role.id in (form.rbac_roles.data or [])) and not current_is_sys_mgr:
            flash("Only a System Manager can assign the System Manager role.", "danger")
            return redirect(url_for("user_management.edit_user", user_id=user.id))

        plugins_role = RbacRole.query.filter_by(code="admin_plugins_manager").first()
        if plugins_role and (plugins_role.id in (form.rbac_roles.data or [])) and not current_is_sys_mgr:
            flash("Only a System Manager can assign the Plugins role.", "danger")
            return redirect(url_for("user_management.edit_user", user_id=user.id))

        skip_save = False
        if azure_sso_enabled:
            submitted = _normalize_user_email_for_comparison(form.email.data)
            stored = _normalize_user_email_for_comparison(user.email)
            if submitted != stored:
                current_app.logger.warning(
                    "SECURITY: rejected admin user email change while Azure B2C is enabled "
                    "(actor_id=%s target_user_id=%s submitted=%r stored=%r)",
                    getattr(current_user, "id", None),
                    user.id,
                    form.email.data,
                    user.email,
                )
                flash(
                    "Email addresses are managed in Azure AD B2C and cannot be changed in this application.",
                    "danger",
                )
                skip_save = True
                form.email.data = user.email

        if not skip_save:
            # Store old values for audit logging
            try:
                from app.models.rbac import RbacUserRole
                old_rbac_role_ids = [ur.role_id for ur in RbacUserRole.query.filter_by(user_id=user.id).all()]
            except Exception as e:
                current_app.logger.debug("old_rbac_role_ids query failed: %s", e)
                old_rbac_role_ids = []

            old_values = {
                'email': user.email,
                'name': user.name,
                'title': user.title,
                'profile_color': user.profile_color,
                'rbac_role_ids': old_rbac_role_ids,
                'country_ids': [c.id for c in user.countries.all()] if hasattr(user, "countries") else [],
                'assignment_access_mode': user.assignment_access_mode,
                'assignment_access_ids': sorted(int(a.id) for a in user.selected_assignments),
                'assignment_access_template_ids': sorted(
                    int(t.id) for t in user.selected_assignment_templates
                ),
            }

            # Update user details (email is identity in B2C mode — never apply form email)
            if not azure_sso_enabled:
                user.email = form.email.data
            user.name = form.name.data
            user.title = form.title.data
            _pc_raw = getattr(form, "profile_color", None) and form.profile_color.data
            user.profile_color = _pc_raw.strip() if _pc_raw else "#3B82F6"

            # Update RBAC roles (best-effort; no-op if RBAC not migrated)
            if can_assign_rbac_roles and getattr(form, "rbac_roles", None) is not None and getattr(form.rbac_roles, "choices", None):
                requested_role_ids = list(form.rbac_roles.data or [])
                if (not current_is_sys_mgr) and restricted_role_ids:
                    requested_role_ids = [rid for rid in requested_role_ids if int(rid) not in restricted_role_ids]
                # Backend enforcement: role_type defaults (focal point vs admin).
                role_type = request.form.get("role_type")
                requested_role_ids = _apply_role_type_and_implications(
                    requested_role_ids,
                    role_type=role_type,
                )
                if not current_is_sys_mgr:
                    requested_role_ids, dropped = _filter_requested_admin_roles_for_actor(requested_role_ids, current_user)
                    if dropped:
                        flash("Some admin roles were not applied because you can only assign admin roles you already have.", "warning")
                # Access Groups share the membership table; merge them in so
                # _set_user_rbac_roles (which replaces all roles) keeps them.
                requested_role_ids = list(requested_role_ids) + _requested_access_group_ids(form)
                _set_user_rbac_roles(user, requested_role_ids)

            _apply_user_translator_languages(
                user.id,
                can_manage=_get_translator_form_context(user).get('can_manage_translator_languages', False),
            )

            # Update password if provided (local auth only)
            if (not azure_sso_enabled) and form.password.data:
                from app.utils.auth.password_validator import validate_password_strength
                pw_valid, pw_errors = validate_password_strength(form.password.data)
                if not pw_valid:
                    request_transaction_rollback()
                    for err in pw_errors:
                        form.password.errors.append(err)
                    flash("Password does not meet strength requirements: " + " ".join(pw_errors), "warning")
                    return redirect(url_for("user_management.edit_user", user_id=user.id))
                user.set_password(form.password.data)
                # SEC-11: an admin-set password must end the user's other sessions / mobile
                # token families. Skipped when editing yourself (you keep your own session).
                if user.id != current_user.id:
                    try:
                        from app.services.platform.user_analytics_service import revoke_all_user_sessions
                        revoke_all_user_sessions(user.id, 'password_reset_by_admin')
                    except Exception:
                        current_app.logger.error(
                            "Failed to revoke sessions after admin password change for user %s",
                            user.id,
                            exc_info=True,
                        )

            # Update country assignments — requires entity grants permission.
            if 'countries' in enabled_entity_groups:
                if not entity_grants_locked:
                    country_result = apply_scoped_entity_replace(
                        current_user, user, EntityType.country.value, form.countries.data or []
                    )
                    selected_country_ids = country_result["final_ids"]
                    if country_result["skipped_add"] or country_result["skipped_remove"]:
                        flash("Some country changes were not applied because they are outside your scope.", "warning")
                else:
                    # Preserve existing country assignments when the actor lacks grants permission
                    # or is editing themselves.
                    selected_country_ids = [c.id for c in user.countries.all()] if hasattr(user, "countries") else []
            else:
                # Countries feature is disabled — preserve existing assignments.
                selected_country_ids = [c.id for c in user.countries.all()] if hasattr(user, "countries") else []

            if 'countries' in enabled_entity_groups:
                reconcile_fulfilled_pending_country_access_requests(
                    user_id=user.id,
                    processed_by_user_id=current_user.id,
                    country_ids=selected_country_ids or None,
                    log_actions=True,
                )

            # Handle notification preferences
            from app.services.notification.service import NotificationService
            from app.routes.notifications import get_preference_eligible_notification_types
            from app.utils.notifications.notification_push import is_notifications_push_enabled
            from app.utils.notifications.notification_registry import normalize_submitted_preference_types

            # Get or create notification preferences for the user
            preferences = NotificationService.get_notification_preferences(user.id)

            # Get enabled notification types from form. Locked types are disabled
            # inputs, so they are absent from the post and added back here.
            in_app_types = request.form.getlist('notification_type_in_app')
            email_types = request.form.getlist('notification_type_email')
            push_types = request.form.getlist('notification_type_push') if is_notifications_push_enabled() else []

            # Match types shown in the admin preferences table (audience-configurable only)
            all_types = get_preference_eligible_notification_types()
            in_app_saved = normalize_submitted_preference_types(in_app_types, all_types)
            email_saved = normalize_submitted_preference_types(email_types, all_types)

            # Assignment Created stays enabled, so the email channel cannot be turned off.
            frequency = request.form.get('notification_frequency', 'instant')
            preferences.email_notifications = True
            preferences.notification_frequency = frequency
            if is_notifications_push_enabled():
                preferences.push_notifications = True

            # Handle digest day and time
            if frequency == 'daily' or frequency == 'weekly':
                preferences.digest_time = request.form.get('digest_time') or None
                if frequency == 'weekly':
                    preferences.digest_day = request.form.get('digest_day') or None
                else:
                    preferences.digest_day = None  # Clear day for daily
            else:
                preferences.digest_day = None
                preferences.digest_time = None

            # Empty list means every type is enabled, including types added later.
            preferences.in_app_notification_types_enabled = in_app_saved
            preferences.notification_types_enabled = email_saved
            if is_notifications_push_enabled():
                preferences.push_notification_types_enabled = normalize_submitted_preference_types(
                    push_types, all_types
                )

            # Handle entity permissions from form (NS Structure and Secretariat).
            # Requires admin.users.grants.manage or system manager; self-editing is blocked.
            entity_permissions: list = []
            if not entity_grants_locked:
                entity_permissions = request.form.getlist('entity_permissions')
                all_entity_types = allowed_non_country_entity_types

                permissions_by_type = {entity_type: [] for entity_type in all_entity_types}
                for perm_str in entity_permissions:
                    if ':' in perm_str:
                        entity_type, entity_id = perm_str.split(':', 1)
                        try:
                            entity_id = int(entity_id)
                            if entity_type != EntityType.country.value and entity_type in all_entity_types:
                                permissions_by_type[entity_type].append(entity_id)
                        except (ValueError, TypeError):
                            continue

                entity_scope_skipped = False
                for entity_type, entity_ids in permissions_by_type.items():
                    result = apply_scoped_entity_replace(current_user, user, entity_type, entity_ids)
                    entity_scope_skipped = entity_scope_skipped or bool(result["skipped_add"] or result["skipped_remove"])
                if entity_scope_skipped:
                    flash("Some entity changes were not applied because they are outside your scope.", "warning")

            _apply_assignment_access_from_request(user, can_manage=not assignment_access_locked)

            # Prepare new values for audit logging
            try:
                from app.models.rbac import RbacUserRole
                new_rbac_role_ids = [ur.role_id for ur in RbacUserRole.query.filter_by(user_id=user.id).all()]
            except Exception as e:
                current_app.logger.debug("new_rbac_role_ids query failed: %s", e)
                new_rbac_role_ids = []

            new_values = {
                'email': user.email,
                'name': user.name,
                'title': user.title,
                'profile_color': user.profile_color,
                'rbac_role_ids': new_rbac_role_ids,
                'country_ids': selected_country_ids or [],
                'entity_permissions': entity_permissions,
                'assignment_access_mode': user.assignment_access_mode,
                'assignment_access_ids': sorted(int(a.id) for a in user.selected_assignments),
                'assignment_access_template_ids': sorted(
                    int(t.id) for t in user.selected_assignment_templates
                ),
                'password_changed': bool(form.password.data)
            }

            # Determine risk level based on changes
            risk_level = 'low'
            if set(old_values.get('rbac_role_ids') or []) != set(new_values.get('rbac_role_ids') or []) or form.password.data:
                risk_level = 'medium'
            old_sys = bool(sys_role and sys_role.id in (old_values.get("rbac_role_ids") or []))
            new_sys = bool(sys_role and sys_role.id in (new_values.get("rbac_role_ids") or []))
            if old_sys != new_sys:
                risk_level = 'high'

            db.session.flush()  # Flush before logging

            # Log admin action for user update
            log_admin_action(
                action_type='user_update',
                description=f'Updated user: {user.email}',
                target_type='user',
                target_id=user.id,
                target_description=f'{user.name or user.email}',
                old_values=old_values,
                new_values=new_values,
                risk_level=risk_level
            )

            db.session.flush()
            flash(f"User '{user.name}' has been updated successfully.", "success")
            return redirect(url_for('user_management.manage_users'))

    # Pre-populate form with user data for GET request
    if request.method == 'GET':
        form.email.data = user.email
        form.name.data = user.name
        form.title.data = user.title
        pc = (user.profile_color or "#3B82F6").strip()
        if not re.match(r"^#[0-9A-Fa-f]{6}$", pc):
            pc = "#3B82F6"
        form.profile_color.data = pc
        form.countries.data = [c.id for c in user.countries.all()] if hasattr(user, "countries") else []

        # Pre-populate RBAC roles + access groups (best-effort), split by kind so
        # each picker only shows its own members.
        try:
            from app.models.rbac import RbacUserRole, RbacRole, ROLE_KIND_GROUP
            member_role_ids = [ur.role_id for ur in RbacUserRole.query.filter_by(user_id=user.id).all()]
            group_ids = set()
            if member_role_ids:
                group_ids = {
                    int(r.id)
                    for r in RbacRole.query.filter(
                        RbacRole.id.in_(member_role_ids),
                        RbacRole.kind == ROLE_KIND_GROUP,
                    ).with_entities(RbacRole.id).all()
                }
            form.rbac_roles.data = [rid for rid in member_role_ids if int(rid) not in group_ids]
            if getattr(form, "access_groups", None) is not None:
                form.access_groups.data = [rid for rid in member_role_ids if int(rid) in group_ids]
        except Exception as e:
            current_app.logger.debug("form.rbac_roles/access_groups populate failed: %s", e)
            form.rbac_roles.data = []
            if getattr(form, "access_groups", None) is not None:
                form.access_groups.data = []

    # Fetch countries and group by region for the template
    countries_by_region, part_of_programs, part_of_category_to_countries, part_of_text_groups = (
        get_countries_by_region_with_part_of()
    )

    # Load notification preferences for the user
    from app.services.notification.service import NotificationService
    from app.routes.notifications import (
        get_locked_notification_types,
        get_notification_type_labels,
        get_notification_types_for_user,
    )

    preferences = NotificationService.get_notification_preferences(user.id)
    notification_types_info = get_notification_types_for_user(user, for_admin_configuration=True)

    # Ensure push notification fields exist (for backward compatibility)
    if not hasattr(preferences, 'push_notifications'):
        preferences.push_notifications = True
    if not hasattr(preferences, 'push_notification_types_enabled'):
        preferences.push_notification_types_enabled = []
    if not hasattr(preferences, 'in_app_notification_types_enabled'):
        preferences.in_app_notification_types_enabled = []
    # Ensure digest fields exist (for backward compatibility)
    if not hasattr(preferences, 'digest_day'):
        preferences.digest_day = None
    if not hasattr(preferences, 'digest_time'):
        preferences.digest_time = None

    # Load registered devices ordered by last activity then creation (most recent first)
    from app.utils.notifications.notification_push import is_notifications_push_enabled

    registered_devices = []
    if is_notifications_push_enabled():
        registered_devices = UserDevice.query.filter_by(user_id=user.id) \
            .order_by(UserDevice.last_active_at.desc().nullslast(), UserDevice.created_at.desc().nullslast()) \
            .all()

    computed_role_type = _compute_role_type_for_user_id(user.id, check_admin_grants=True)
    selected_role_type = _selected_role_type_for_rerender(form)

    return render_template("admin/user_management/user_form.html",
                           form=form,
                           user=user,
                           title=f"Edit User: {user.email}",
                           countries_by_region=countries_by_region,
                           part_of_programs=part_of_programs,
                           part_of_category_to_countries=part_of_category_to_countries,
                           part_of_text_groups=part_of_text_groups,
                           get_localized_country_name=get_localized_country_name,
                           enabled_entity_types=enabled_entity_groups,
                           azure_sso_enabled=azure_sso_enabled,
                           roles_read_only=roles_read_only,
                           preferences=preferences,
                           notification_types_info=notification_types_info,
                           notification_type_labels=get_notification_type_labels(),
                           locked_notification_types=get_locked_notification_types(),
                           registered_devices=registered_devices,
                           computed_role_type=computed_role_type,
                           selected_role_type=selected_role_type,
                           profile_palette_hexes=PROFILE_COLORS,
                           role_codes_by_id=_get_role_codes_by_id(),
                           missing_rbac_role_codes=_get_missing_rbac_role_codes_for_display(current_is_sys_mgr),
                           **_assignment_access_form_context(user, can_manage=not assignment_access_locked),
                           **_get_translator_form_context(user))


@bp.route("/users/<int:user_id>/devices/<int:device_id>/kickout", methods=["POST"])
@permission_required('admin.users.devices.kickout')
def kickout_device(user_id, device_id):
    """Kick out (end session) for a specific device. Keeps device registered."""
    try:
        from app.utils.notifications.notification_push import (
            is_notifications_push_enabled,
            PUSH_NOT_ENABLED_MESSAGE,
        )

        if not is_notifications_push_enabled():
            return json_bad_request(PUSH_NOT_ENABLED_MESSAGE)

        from datetime import datetime

        # Verify user exists
        user = User.query.get_or_404(user_id)

        # Verify device exists and belongs to user
        device = UserDevice.query.filter_by(id=device_id, user_id=user_id).first_or_404()

        # Already logged out and nothing signed in is linked to it: nothing left to end.
        # (A device whose push was unregistered can still hold a live sign-in.)
        if device.logged_out_at and not device.logins:
            return json_bad_request('Device is already logged out')

        # End every sign-in linked to the device, then mark it logged out.
        from app.services.notification.device_sessions import kick_out_device, kick_out_message
        revoked = kick_out_device(device)

        log_admin_action(
            action_type='kickout_device',
            description=f"Ended session for device {device_id} (user {user_id})",
            target_type='user',
            target_id=user_id,
            target_description=user.email if user else None,
            new_values={
                'device_id': device_id,
                'platform': device.platform,
                'device_name': device.device_name,
                'device_token_preview': device.device_token[:15] + '...' if device.device_token else None,
                'sign_ins_revoked': revoked,
            },
            risk_level='medium',
        )

        current_app.logger.info(
            f"Admin {current_user.id} kicked out device {device_id} for user {user_id} (sign-ins revoked: {revoked})"
        )

        return json_ok(message=kick_out_message(revoked), sessions_revoked=revoked)

    except HTTPException:
        # Keep get_or_404 / first_or_404 answering 404 instead of a generic 500.
        raise
    except Exception as e:
        from app.utils.auth.auth_state import AuthStateUnavailable
        if isinstance(e, AuthStateUnavailable):
            # Shared revocation store is down: the device was NOT signed out. Say so.
            request_transaction_rollback()
            current_app.logger.error("Device kick-out aborted: shared auth-state store unavailable")
            return json_server_error('Could not sign the device out right now. Please try again shortly.')
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)

@bp.route("/users/<int:user_id>/devices/<int:device_id>/remove", methods=["DELETE"])
@permission_required('admin.users.devices.remove')
def remove_device(user_id, device_id):
    """Remove a device from the registry. Permanently deletes the device record."""
    try:
        from app.utils.notifications.notification_push import (
            is_notifications_push_enabled,
            PUSH_NOT_ENABLED_MESSAGE,
        )

        if not is_notifications_push_enabled():
            return json_bad_request(PUSH_NOT_ENABLED_MESSAGE)

        # Verify user exists
        user = User.query.get_or_404(user_id)

        # Verify device exists and belongs to user
        device = UserDevice.query.filter_by(id=device_id, user_id=user_id).first_or_404()

        # Store device info for logging before deletion
        device_info = {
            'device_id': device_id,
            'platform': device.platform,
            'device_name': device.device_name,
            'device_token_preview': device.device_token[:15] + '...' if device.device_token else None,
            'was_logged_out': device.logged_out_at is not None
        }

        # Delete the device
        db.session.delete(device)
        db.session.flush()

        log_admin_action(
            action_type='remove_device',
            description=f"Removed device {device_id} from user {user_id}",
            target_type='user',
            target_id=user_id,
            target_description=user.email if user else None,
            new_values=device_info,
            risk_level='medium',
        )

        current_app.logger.info(
            f"Admin {current_user.id} removed device {device_id} for user {user_id}"
        )

        return json_ok(message='Device removed successfully')

    except HTTPException:
        # Keep get_or_404 / first_or_404 answering 404 instead of a generic 500.
        raise
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)

@bp.route("/users/delete/<int:user_id>", methods=["POST"])
@permission_required('admin.users.delete')
def delete_user(user_id):
    # Only system managers can delete users
    from app.services.organization.authorization_service import AuthorizationService
    if not current_user.is_authenticated or not AuthorizationService.is_system_manager(current_user):
        flash("Only system managers can delete users.", "danger")
        return redirect(url_for("user_management.manage_users"))

    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("You cannot delete your own account.", "danger")
        return redirect(url_for("user_management.manage_users"))

    from app.services.platform import user_lifecycle as lifecycle

    if lifecycle.is_placeholder_user(user):
        flash("The 'Deleted user' placeholder account cannot be deleted.", "danger")
        return redirect(url_for("user_management.manage_users"))

    # Server-validated confirmation: the signed token comes from the deletion preview and
    # the actor must type the target's email (PL-4).
    refusal = lifecycle.verify_deletion_confirmation(
        request.form.get('confirmation_token'),
        request.form.get('confirm_email'),
        actor_id=current_user.id,
        target_id=user.id,
        target_email=user.email,
    )
    if refusal:
        flash(refusal, "danger")
        return redirect(url_for("user_management.edit_user", user_id=user_id))
    erase = request.form.get('erase') == '1'

    # Store user info for the flash message before deletion
    user_email = user.email
    email_digest = lifecycle.email_digest(user_email)

    try:
        # Cascade first; if it raises, no audit entry is written for a deletion that never happened.
        summary = _cascade_delete_user_related(user, erase=erase)

        # The audit entry identifies the user by id + a one-way digest, never the raw
        # email/name (PL-15); the actor snapshot on tombstoned rows carries accountability.
        log_admin_action(
            action_type='user_delete',
            description=f'{"Erased" if erase else "Deleted"} user #{user_id}',
            target_type='user',
            target_id=user_id,
            target_description=f'user #{user_id}',
            old_values={
                'user_id': user_id,
                'email_digest': email_digest,
                'erase': erase,
                'summary': summary,
            },
            risk_level='medium'
        )

        flash(f"User {user_email} deleted successfully.", "success")
    except Exception as e:
        request_transaction_rollback()
        current_app.logger.error(f"Error deleting user {user_id}: {e}", exc_info=True)
        flash(
            "Unable to delete user due to existing linked data. "
            "You can deactivate the user instead so they cannot log in.",
            "warning"
        )

    return redirect(url_for("user_management.manage_users"))


@bp.route("/users/<int:user_id>/deletion-preview", methods=["GET"])
@permission_required('admin.users.delete')
def user_deletion_preview(user_id):
    """Return a JSON preview of relational data that will be deleted or unassigned if this user is deleted."""
    from app.services.organization.authorization_service import AuthorizationService
    if not current_user.is_authenticated or not AuthorizationService.is_system_manager(current_user):
        return json_forbidden('Only system managers can delete users.')
    user = User.query.get_or_404(user_id)
    try:
        from app.services.platform import user_lifecycle as lifecycle

        preview = _get_user_deletion_preview(user)
        return json_ok(
            preview=preview,
            confirmation_token=lifecycle.issue_deletion_token(current_user.id, user.id),
            confirm_email_hint=user.email,
        )
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/users/<int:user_id>/data-export", methods=["GET"])
@permission_required('admin.users.delete')
def user_data_export(user_id):
    """Download a JSON export of the personal data held about a user (GDPR access request)."""
    from flask import Response
    import json as _json

    from app.services.platform import user_lifecycle as lifecycle

    if not current_user.is_authenticated or not AuthorizationService.is_system_manager(current_user):
        return json_forbidden('Only system managers can export user data.')
    user = User.query.get_or_404(user_id)
    try:
        payload = lifecycle.export_user_data(user)
        log_admin_action(
            action_type='user_data_export',
            description=f'Exported personal data of user #{user_id}',
            target_type='user',
            target_id=user_id,
            target_description=f'user #{user_id}',
            risk_level='medium',
        )
        response = Response(
            _json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            mimetype='application/json',
        )
        response.headers['Content-Disposition'] = f'attachment; filename="user-{user_id}-data-export.json"'
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/users/archive/<int:user_id>", methods=["POST"])
@permission_required('admin.users.deactivate')
def archive_user(user_id):
    """Deactivate/Reactivate a user account (soft toggle)."""
    from app.services.organization.authorization_service import AuthorizationService
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("You cannot deactivate your own account.", "danger")
        return redirect(url_for("user_management.manage_users"))
    if (not AuthorizationService.is_system_manager(current_user)) and AuthorizationService.is_admin(user):
        flash("Only a System Manager can modify an admin user.", "danger")
        return redirect(url_for("user_management.manage_users"))
    toggled_ok = False
    try:
        old_active = bool(getattr(user, 'active', True))
        new_active = not old_active
        user.active = new_active
        user.deactivated_at = None if new_active else db.func.now()

        db.session.flush()

        if not new_active:
            # Cut off sessions, mobile refresh-token families, API keys and devices now
            # rather than letting them live until they expire (PL-10).
            from app.utils.auth.account_deactivation import revoke_user_access_on_deactivation
            revoke_user_access_on_deactivation(user.id, revoked_by_user_id=current_user.id)

        action = "reactivated" if new_active else "deactivated"
        log_admin_action(
            action_type='user_update',
            description=f'{action.capitalize()} user: {user.email}',
            target_type='user',
            target_id=user.id,
            target_description=f'{user.name or user.email}',
            old_values={'active': old_active},
            new_values={'active': new_active},
            risk_level='medium'
        )

        flash(f"User {user.email} {action} successfully.", "success")
        toggled_ok = True
    except Exception as e:
        request_transaction_rollback()
        current_app.logger.error(f"Error toggling user active state {user_id}: {e}", exc_info=True)
        flash("An error occurred. Please try again.", "danger")

    # On success redirect back to the edit page so the button reflects the new state;
    # on failure redirect to the list (the edit page state would be stale anyway).
    if toggled_ok:
        return redirect(url_for("user_management.edit_user", user_id=user_id))
    return redirect(url_for("user_management.manage_users"))
