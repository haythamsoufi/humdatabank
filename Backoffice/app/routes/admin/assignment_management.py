import json

from app.utils.database.transactions import request_transaction_rollback, register_post_commit
from contextlib import suppress
from config.config import Config
# File: Backoffice/app/routes/admin/assignment_management.py
from app.utils.common.datetime_helpers import utcnow
"""
Assignment Management Module - Form assignments and public assignments
"""

from flask import Blueprint, abort, render_template, request, flash, redirect, url_for, current_app
from app.utils.http.redirect_utils import get_safe_redirect_url
from flask_babel import _
from flask_login import current_user
from werkzeug.exceptions import HTTPException
from app import db
from collections import defaultdict
from datetime import datetime, timedelta
from app.models import (
    FormTemplate, AssignedForm, Country, User, AssignmentEntityStatus,
    AssignmentEntityStatusNote, ScheduledAssignmentCreate,
    PublicSubmission, PublicSubmissionStatus,
    SubmittedDocument, NSBranch, NSSubBranch, NSLocalUnit, SecretariatDivision, SecretariatDepartment
)
from app.models.enums import AssignmentEntityStatusValue, EntityType
from app.services.projects.service import assignment_display_status
from app.forms.assignments import (
    AssignedFormForm, AssignmentEntityStatusForm
)
from app.forms.shared import DeleteForm
from app.utils.api.api_errors import ClientInputError, client_error_message
from app.utils.api.api_responses import json_error, json_bad_request, json_not_found, json_ok, json_server_error, json_forbidden
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE, get_json_safe
from app.utils.common.error_handling import handle_json_view_exception
from app.routes.admin.shared import admin_required, permission_required, permission_required_any
from app.utils.http.request_utils import is_json_request
from app.utils.http.pagination_params import clamp_int
from app.services.email.protection import delivery_restriction_summary
from app.services.imports.assignment_excel_access import (
    assignment_uses_unified_country_plan_excel,
    assignment_uses_upr_country_reporting_excel,
    populate_standard_excel_flags_from_legacy,
    sync_assignment_custom_excel_flags,
)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload
from app.models.forms import FormData, DynamicIndicatorData, DynamicSectionContext, RepeatGroupInstance, RepeatGroupData
from app.utils.forms.form_localization import get_localized_country_name, build_template_select_choices
from app.utils.organization.country_utils import get_countries_by_region_with_part_of
from app.services.assignments.service import AssignmentService
from app.services.public.form_themes import (
    normalize_theme_key,
    public_form_theme_choices,
)
from app.services.assignments.workflow_service import (
    MAX_BULK_ENTITY_IDS,
    StatusTransitionError,
    apply_entity_status_change,
    parse_status_strict,
)
from app.services.assignments.deadlines import InvalidDueDateError, parse_due_date
from app.services.public.submission_review import (
    InvalidSubmissionTransition,
    apply_review_decision,
    delete_public_submission_cascade,
)
from app.services.assignments.entity_removal import (
    can_force_entity_removal,
    delete_assignment_entity_status_with_children,
    is_protected_for_removal,
    merge_counts,
)
from app.services.assignments.status_notes import (
    StatusNoteError,
    add_status_note,
    list_status_notes,
    normalize_status_note,
    note_summaries_by_aes,
    serialize_status_note,
    status_value as assignment_status_value,
)
from app.utils.forms.form_authorization import begin_aes_transition, lock_aes_rows_for_update
from app.services.organization.entity_service import EntityService
from app.services.organization.country_service import fds_member_user_display_name
from app.services.forms.reporting_period_service import (
    ensure_reporting_period_for_label,
    sync_assigned_form_reporting_period,
)
from app.services.audit.assignment_audit import (
    assignment_audit_label,
    assignment_settings_snapshot,
    assignment_update_has_field_changes,
    build_assignment_update_audit,
    build_entity_status_update_audit,
    country_due_dates_snapshot,
)
from app.utils.audit.audit_context import set_audit_description, set_audit_details, skip_activity_log
from flask_wtf import FlaskForm
from wtforms import StringField, SelectField, SubmitField, DateField, BooleanField, HiddenField
from wtforms.validators import Optional, DataRequired
from app.utils.organization.entity_groups import get_enabled_entity_groups
from app.models.assignments import (
    SUBMISSION_REVIEW_RECIPIENT_FDS,
    SUBMISSION_REVIEW_RECIPIENT_SPECIFIC,
    SUBMISSION_REVIEW_RECIPIENT_MODES,
)
from app.services.organization.authorization_service import AuthorizationService
from app.services.assignments.access_service import (
    apply_assignment_access,
    campaign_only,
    set_assignment_allowed_roles,
    user_can_access_assigned_form,
)
from app.forms.assignments.assignment_forms import AssignmentSharedSettingsMixin
from app.utils.database.sql_utils import safe_ilike_pattern

bp = Blueprint("assignment_management", __name__, url_prefix="/admin")

ASSIGNMENT_DETAILS_PERMISSION = "admin.assignments.edit"
ASSIGNMENT_ENTITIES_MANAGE_PERMISSION = "admin.assignments.entities.manage"
ASSIGNMENT_ENTITY_STATUS_PERMISSION = "admin.assignments.entities.status"
ASSIGNMENT_ACCESS_PERMISSION = "admin.assignments.access.manage"


@bp.before_request
def _hide_inaccessible_assignments():
    """Answer 404 for assignments the signed-in user may not reach (access control).

    Unknown and hidden ids look identical so a restricted assignment's existence is not
    disclosed. Unauthenticated requests fall through to the route's own guards.
    """
    if not getattr(current_user, "is_authenticated", False):
        return None
    view_args = request.view_args or {}
    assigned_form_id = view_args.get("assignment_id")
    if assigned_form_id is None and view_args.get("aes_id") is not None:
        assigned_form_id = (
            db.session.query(AssignmentEntityStatus.assigned_form_id)
            .filter(AssignmentEntityStatus.id == view_args["aes_id"])
            .scalar()
        )
    elif assigned_form_id is None and view_args.get("submission_id") is not None:
        assigned_form_id = (
            db.session.query(PublicSubmission.assigned_form_id)
            .filter(PublicSubmission.id == view_args["submission_id"])
            .scalar()
        )
    if assigned_form_id is None:
        return None
    if not user_can_access_assigned_form(current_user, assigned_form_id):
        abort(404)
    return None


def _has_assignment_perm(code):
    return AuthorizationService.has_rbac_permission(current_user, code)


def _can_edit_assignment_details():
    return _has_assignment_perm(ASSIGNMENT_DETAILS_PERMISSION)


def _refuse_project_cycle_direct_edit(assignment):
    """Project reports are edited from the project assignment, not one report at a time."""
    if not getattr(assignment, "is_project_cycle", False):
        return None
    message = _(
        "This report belongs to a project. Change export, review, and access on the project assignment."
    )
    if is_json_request():
        return json_bad_request(message)
    flash(message, "info")
    if assignment.project_id:
        return redirect(url_for("project_assignments.project_page", project_id=assignment.project_id))
    abort(404)


def _can_manage_assignment_entities():
    return _has_assignment_perm(ASSIGNMENT_ENTITIES_MANAGE_PERMISSION)


def _can_update_assignment_entity_status():
    return _can_manage_assignment_entities() or _has_assignment_perm(ASSIGNMENT_ENTITY_STATUS_PERMISSION)


def _assignment_entity_in_actor_scope(aes) -> bool:
    """Status editors without global assignment view must hold the entity.

    ``admin.assignments.view`` is an intentional global grant (see
    ``AuthorizationService.can_access_assignment``). Roles that only carry
    entity-status or entity-manage permissions are limited to entities they hold.
    """
    if AuthorizationService.is_system_manager(current_user):
        return True
    if AuthorizationService.has_rbac_permission(current_user, "admin.assignments.view"):
        return True
    from app.services.organization.entity_service import EntityService
    return EntityService.check_user_entity_access(current_user, aes.entity_type, aes.entity_id)


def _flash_page_mode_change(summary: dict, *, template_changed: bool = False) -> None:
    """Tell the admin what the page-mode toggle did to entity/page statuses."""
    if not summary:
        return
    if template_changed:
        flash(
            _("The form template changed, so previous per-page submission statuses were cleared."),
            "warning",
        )
    if summary.get('enabled'):
        seeded = int(summary.get('seeded_pages') or 0)
        if seeded:
            flash(
                _("Per-page submit is on. %(count)s page status(es) were created or aligned from each entity's current assignment status. Existing submitted pages were kept.",
                  count=seeded),
                "info",
            )
        else:
            flash(
                _("Per-page submit is on. Existing page statuses were kept; new pages inherit each entity's assignment status when first saved."),
                "info",
            )
        return
    parts = [
        _("Per-page submit is off. The assignment now uses whole-form submit."),
    ]
    rolled_up = int(summary.get('rolled_up') or 0)
    partial = int(summary.get('partial_unlocked') or 0)
    terminal = int(summary.get('terminal_unchanged') or 0)
    if rolled_up:
        parts.append(
            _("%(count)s in-progress entit(ies) had every page submitted and were marked submitted (or sent for review).",
              count=rolled_up)
        )
    if partial:
        parts.append(
            _("%(count)s entit(ies) had some pages submitted. Those pages can be edited again. Assignment status stays in progress or requires revision.",
              count=partial)
        )
    if terminal:
        parts.append(
            _("%(count)s entit(ies) already submitted, sent for review, approved, or cancelled keep that assignment status.",
              count=terminal)
        )
    parts.append(_("Previous page statuses were kept in case you turn per-page mode back on."))
    flash(" ".join(str(part) for part in parts), "warning")


def _can_manage_assignment_access():
    return _has_assignment_perm(ASSIGNMENT_ACCESS_PERMISSION)


def _posted_allowed_role_ids() -> list:
    return [int(v) for v in request.form.getlist("allowed_role_ids") if str(v).strip().isdigit()]


def _assignment_access_context(assignment=None, selected_role_ids=None) -> dict:
    """Access-group picker data for manage_assignment.html.

    Only Access Groups (``RbacRole.kind == 'group'``, e.g. Finance, HR) are
    offered and counted. A permission role that was stored here earlier is
    ignored: it is not shown as selected and is dropped the next time the
    audience is saved.
    """
    from app.models.rbac import RbacRole, ROLE_KIND_GROUP

    if request.method == "POST" and request.form.get("allowed_roles_submitted"):
        selected = set(_posted_allowed_role_ids())
    elif selected_role_ids is not None:
        selected = {int(role_id) for role_id in selected_role_ids if role_id is not None}
    else:
        selected = {int(r.id) for r in assignment.allowed_roles} if assignment is not None else set()

    all_roles = RbacRole.query.order_by(RbacRole.name).all()
    group_ids = {int(r.id) for r in all_roles if r.kind == ROLE_KIND_GROUP}
    selected &= group_ids
    groups = [r for r in all_roles if int(r.id) in group_ids]
    return {
        "assignment_access_roles": groups,
        "selected_allowed_role_ids": selected,
        "can_manage_assignment_access": _can_manage_assignment_access(),
    }


def _apply_assignment_access_from_form(assignment) -> bool:
    """Save the posted role restriction when the actor may manage assignment access."""
    if not _can_manage_assignment_access() or not request.form.get("allowed_roles_submitted"):
        return False
    return set_assignment_allowed_roles(assignment, _posted_allowed_role_ids())


def _manage_assignment_permission_context(*, is_create=False, assignment=None, selected_role_ids=None):
    """UI flags for manage_assignment.html. Create flow keeps full details/entity add."""
    if is_create:
        return {
            "can_edit_assignment_details": True,
            "can_manage_assignment_entities": True,
            "can_update_assignment_entity_status": False,
            **_assignment_access_context(selected_role_ids=selected_role_ids),
        }
    return {
        "can_edit_assignment_details": _can_edit_assignment_details(),
        "can_manage_assignment_entities": _can_manage_assignment_entities(),
        "can_update_assignment_entity_status": _can_update_assignment_entity_status(),
        **_assignment_access_context(assignment),
    }


def _status_changed_by_user_payload(user) -> dict:
    """Hover-card fields for the user who last set an entity status."""
    if not user:
        return {
            'status_changed_by_user_id': None,
            'status_changed_by_name': '',
            'status_changed_by_email': '',
            'status_changed_by_active': True,
            'status_changed_by_profile_color': '',
        }
    return {
        'status_changed_by_user_id': user.id,
        'status_changed_by_name': fds_member_user_display_name(user),
        'status_changed_by_email': (user.email or ''),
        'status_changed_by_active': bool(user.active),
        'status_changed_by_profile_color': (user.profile_color or ''),
    }


def _manage_assignment_country_context():
    countries_by_region, part_of_programs, part_of_category_to_countries, part_of_text_groups = (
        get_countries_by_region_with_part_of()
    )
    return {
        'countries_by_region': countries_by_region,
        'part_of_programs': part_of_programs,
        'part_of_category_to_countries': part_of_category_to_countries,
        'part_of_text_groups': part_of_text_groups,
    }


def _copy_source_assignment_label(assignment):
    """Dropdown label: custom name plus period, with a closed/inactive hint."""
    period = (assignment.period_name or "").strip()
    if assignment.custom_name:
        label = assignment.custom_name.strip()
        if period and period not in label:
            label = f"{label} — {period}"
    else:
        label = assignment.display_name
    if assignment.is_effectively_closed:
        label = f"{label} ({_('closed')})"
    elif not assignment.is_active:
        label = f"{label} ({_('inactive')})"
    return label


def _copy_source_assignment_groups():
    """Assignments whose template can still be selected on the create form."""
    rows = (
        campaign_only(
            apply_assignment_access(AssignedForm.query, current_user, AssignedForm.id)
        )
        .options(joinedload(AssignedForm.template).joinedload(FormTemplate.published_version))
        .join(FormTemplate, AssignedForm.template_id == FormTemplate.id)
        .filter(FormTemplate.published_version_id.isnot(None))
        .order_by(AssignedForm.assigned_at.desc())
        .all()
    )
    grouped = {}
    for assignment in rows:
        template_name = (assignment.template.name if assignment.template else None) or _("Template")
        grouped.setdefault(template_name, []).append({
            "id": assignment.id,
            "label": _copy_source_assignment_label(assignment),
        })
    return [
        {"template_name": name, "assignments": grouped[name]}
        for name in sorted(grouped, key=lambda item: item.lower())
    ]


def _assignment_copy_config(assignment):
    """Settings and entity ids used to prefill the create-assignment form."""
    statuses = AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment.id).all()
    due_days = sorted({
        aes.due_date.date() if isinstance(aes.due_date, datetime) else aes.due_date
        for aes in statuses
        if aes.due_date
    })
    due_date = due_days[0] if due_days else None

    def _date_value(value):
        if not value:
            return ""
        if isinstance(value, datetime):
            return value.date().isoformat()
        return value.isoformat()
    raw_translations = assignment.custom_name_translations
    translations = {}
    if isinstance(raw_translations, dict):
        for key, value in raw_translations.items():
            text = str(value or "").strip()
            if text:
                translations[str(key)] = text
    reviewers = [
        {
            "id": user.id,
            "name": user.name or user.email or "",
            "email": user.email or "",
        }
        for user in (assignment.submission_review_recipient_users or [])
    ]
    return {
        "id": assignment.id,
        "label": _copy_source_assignment_label(assignment),
        "template_id": assignment.template_id,
        "data_owner_id": assignment.data_owner_id,
        "custom_name": assignment.custom_name or "",
        "custom_name_translations": translations,
        "period_name": assignment.period_name or "",
        "due_date": _date_value(due_date),
        "due_dates_vary": len(due_days) > 1,
        "expiry_date": _date_value(assignment.expiry_date),
        "generate_public_url": bool(assignment.has_public_url()),
        "public_url_active": bool(assignment.is_public_active),
        "requires_delegation_review": bool(assignment.requires_delegation_review),
        "enable_page_submission": bool(assignment.enable_page_submission),
        "enable_offline_download": bool(assignment.enable_offline_download),
        "enable_export_excel": bool(assignment.enable_export_excel),
        "enable_import_excel": bool(assignment.enable_import_excel),
        "enable_export_pdf": bool(assignment.enable_export_pdf),
        "email_attach_pdf": bool(assignment.email_attach_pdf),
        "email_attach_excel": bool(assignment.email_attach_excel),
        "submission_review_recipient_mode": (
            assignment.submission_review_recipient_mode or "fds_member"
        ),
        "submission_review_recipient_users": reviewers,
        "allowed_role_ids": assignment.allowed_role_ids,
        "country_ids": [
            aes.entity_id for aes in statuses
            if aes.entity_type == EntityType.country.value
        ],
        "entities": [
            {"entity_type": aes.entity_type, "entity_id": aes.entity_id}
            for aes in statuses
            if aes.entity_type != EntityType.country.value
        ],
    }


# --- Internal utilities ---
def _supported_language_codes():
    """Return configured ISO language codes (includes 'en')."""
    try:
        from app.services.platform.app_settings_service import get_supported_languages

        return list(get_supported_languages(default=Config.LANGUAGES) or [])
    except Exception:
        return list(
            current_app.config.get('SUPPORTED_LANGUAGES')
            or getattr(Config, 'LANGUAGES', ['en'])
            or []
        )


def _parse_custom_name_translations_from_form():
    """Parse custom_name translations from JSON hidden field + explicit code inputs."""
    translations = {}
    supported_codes = _supported_language_codes()

    with suppress((TypeError, json.JSONDecodeError)):
        raw_json = request.form.get('custom_name_translations')
        if raw_json:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                for key, value in parsed.items():
                    if isinstance(key, str) and isinstance(value, str) and value.strip():
                        code = key.strip().lower().split('_', 1)[0]
                        if code in supported_codes and code != 'en':
                            translations[code] = value.strip()

    for code in supported_codes:
        if code == 'en':
            continue
        raw_val = request.form.get(f'custom_name_{code}')
        if isinstance(raw_val, str) and raw_val.strip():
            translations[code] = raw_val.strip()

    return translations or None


def _delete_assignment_entity_status_with_children(aes):
    """
    Safely delete an AssignmentEntityStatus and all dependent rows to avoid FK violations.
    This removes:
      - FormData linked via assignment_entity_status_id
      - DynamicIndicatorData linked via assignment_entity_status_id
      - DynamicSectionContext linked via assignment_entity_status_id
      - RepeatGroupData for RepeatGroupInstances linked via assignment_entity_status_id
      - RepeatGroupInstances linked via assignment_entity_status_id
      - SubmittedDocument linked via assignment_entity_status_id
      - AssignmentEntityStatusNote linked via assignment_entity_status_id
    Then deletes the AES itself. Returns the deleted row counts (for audit details);
    uploaded files are deleted from storage after the transaction commits (PL-13).
    Implementation: ``app.services.assignments.entity_removal``.
    """
    return delete_assignment_entity_status_with_children(aes)


def _removal_protected_message(count: int) -> str:
    return str(_(
        "%(count)s entity(ies) hold submitted, approved or in-review data and were not removed. "
        "Reopen them first, or confirm the forced removal.",
        count=count,
    ))


def _force_removal_requested(data) -> bool:
    """True when the request explicitly asks to force removal AND the actor may do so."""
    if not isinstance(data, dict) or data.get("force") is not True:
        return False
    return can_force_entity_removal(current_user)


def _audit_entity_removal(counts: dict, *, removed: int, refused: int = 0, forced: bool = False) -> None:
    with suppress(Exception):
        set_audit_details(
            removed_entities=removed,
            refused_entities=refused,
            forced=forced,
            deleted_rows=counts,
        )


def _submission_review_recipient_mode_choices():
    return [
        (SUBMISSION_REVIEW_RECIPIENT_FDS, _('Designated FDS member for the submitting country')),
        (SUBMISSION_REVIEW_RECIPIENT_SPECIFIC, _('Specific IFRC admin(s)')),
    ]


def _parse_submission_review_recipient_user_ids(raw) -> list:
    if not raw:
        return []
    seen = set()
    result = []
    for part in str(raw).split(','):
        part = part.strip()
        if part.isdigit():
            uid = int(part)
            if uid not in seen:
                seen.add(uid)
                result.append(uid)
    return result


def _apply_submission_review_recipient_from_form(assignment, form):
    mode = form.submission_review_recipient_mode.data or SUBMISSION_REVIEW_RECIPIENT_FDS
    if mode not in SUBMISSION_REVIEW_RECIPIENT_MODES:
        mode = SUBMISSION_REVIEW_RECIPIENT_FDS
    assignment.submission_review_recipient_mode = mode
    if mode == SUBMISSION_REVIEW_RECIPIENT_SPECIFIC:
        user_ids = _parse_submission_review_recipient_user_ids(
            form.submission_review_recipient_user_ids.data
        )
        users = (
            _admin_capable_user_search_query()
            .filter(User.id.in_(user_ids))
            .all()
            if user_ids
            else []
        )
        users_by_id = {u.id: u for u in users}
        assignment.submission_review_recipient_users = [
            users_by_id[uid] for uid in user_ids if uid in users_by_id
        ]
    else:
        assignment.submission_review_recipient_users = []


def _validate_submission_review_recipient_form(form) -> bool:
    if form.submission_review_recipient_mode.data != SUBMISSION_REVIEW_RECIPIENT_SPECIFIC:
        return True
    user_ids = _parse_submission_review_recipient_user_ids(
        form.submission_review_recipient_user_ids.data
    )
    if not user_ids:
        form.submission_review_recipient_user_ids.errors.append(
            _('Select at least one IFRC admin to notify when submissions arrive.')
        )
        return False
    users = (
        _admin_capable_user_search_query()
        .filter(User.id.in_(user_ids))
        .all()
    )
    valid_ids = {u.id for u in users}
    if len(valid_ids) != len(user_ids):
        form.submission_review_recipient_user_ids.errors.append(
            _('All selected reviewers must be active IFRC admins.')
        )
        return False
    return True


def _submission_review_recipient_users_for_template(form, assignment=None):
    if form.is_submitted() and form.submission_review_recipient_user_ids.data:
        user_ids = _parse_submission_review_recipient_user_ids(
            form.submission_review_recipient_user_ids.data
        )
    elif assignment:
        return list(assignment.submission_review_recipient_users)
    else:
        return []

    if not user_ids:
        return []
    users = User.query.filter(User.id.in_(user_ids)).all()
    users_by_id = {u.id: u for u in users}
    return [users_by_id[uid] for uid in user_ids if uid in users_by_id]


def _admin_capable_user_search_query():
    from sqlalchemy import distinct
    from app.models.rbac import RbacUserRole, RbacRole, RbacRolePermission, RbacPermission

    admin_user_ids = (
        db.session.query(distinct(RbacUserRole.user_id))
        .join(RbacRole, RbacUserRole.role_id == RbacRole.id)
        .join(RbacRolePermission, RbacRole.id == RbacRolePermission.role_id)
        .join(RbacPermission, RbacRolePermission.permission_id == RbacPermission.id)
        .filter(RbacPermission.code.in_([
            "admin.assignments.view",
            "admin.assignments.edit",
            "admin.assignments.create",
        ]))
        .scalar_subquery()
    )
    return User.query.filter(User.active.is_(True), User.id.in_(admin_user_ids))


# --- Assignment-created notification dispatch (async, tracked) ---
#
# See docs/runbooks/incidents/2026-08-12-prod-assignment-create-gateway-timeout.md.
# A synchronous per-country notify loop here previously held the request open for
# ~3s per country (sequential Email API calls), causing Application Gateway 504s on
# assignments covering dozens of countries, so the loop runs on a background worker.
#
# The work is tracked as a job (see app/services/notification/assignment_notification_jobs.py):
# the job rows are written in the request transaction, the worker starts only after commit,
# and per-entity progress/failures are shown in Communication Center -> Background jobs.
def _queue_assignment_notification_job(aes_ids, notify_admins, source):
    """
    Queue a tracked background job that notifies the given AssignmentEntityStatus rows.

    Call after the rows were flushed, inside the request. Returns the job id, or None when
    nothing was queued (callers should warn the user: the assignment itself is unaffected).
    The worker is started via register_post_commit so it only runs once the request's
    transaction (including the job rows) has committed.
    """
    from app.services.notification.assignment_notification_jobs import (
        create_assignment_notification_job,
        start_assignment_notification_job,
    )

    aes_ids = [aid for aid in (aes_ids or []) if aid]
    if not aes_ids:
        return None
    actor_user_id = current_user.id if current_user and current_user.is_authenticated else None
    job_id = create_assignment_notification_job(
        aes_ids, notify_admins, actor_user_id, source=source
    )
    if job_id:
        register_post_commit(start_assignment_notification_job, job_id)
    return job_id


def _start_assignment_notification_job_after_commit(job_id):
    if not job_id:
        return
    from app.services.notification.assignment_notification_jobs import (
        start_assignment_notification_job,
    )

    register_post_commit(start_assignment_notification_job, job_id)


def _create_assignment_page_kwargs(
    form,
    *,
    copy_source_groups,
    enabled_entity_groups,
    scheduled_create=None,
    scheduled_prefill=None,
):
    selected_role_ids = None
    if scheduled_prefill:
        selected_role_ids = scheduled_prefill.get("allowed_role_ids") or []
    title = "Create New Assignment"
    if scheduled_create is not None:
        title = "Edit Scheduled Assignment"
    return dict(
        form=form,
        assignment=None,
        assignment_entity_display={},
        title=title,
        get_localized_country_name=get_localized_country_name,
        enabled_entity_types=enabled_entity_groups,
        copy_source_groups=copy_source_groups,
        submission_review_recipient_users=_submission_review_recipient_users_for_template(form),
        scheduled_create=scheduled_create,
        scheduled_prefill=scheduled_prefill,
        delivery_restriction=delivery_restriction_summary(),
        **_manage_assignment_permission_context(
            is_create=True, selected_role_ids=selected_role_ids
        ),
        **_manage_assignment_country_context(),
    )


# Define the form for editing overall assignment details
class EditAssignmentDetailsForm(AssignmentSharedSettingsMixin, FlaskForm):
    template_id = SelectField("Form Template", coerce=int, validators=[DataRequired()])
    period_name = StringField("Period Name", validators=[DataRequired()])
    due_date = DateField("Due Date", validators=[Optional()])
    expiry_date = DateField("Expiry Date (assignment will be treated as Closed after this date)", format='%Y-%m-%d', validators=[Optional()])
    public_collect_submitter_info = BooleanField(
        "Ask public submitters for their name and email",
        default=True,
    )
    public_form_theme = SelectField(
        "Public form theme",
        choices=[],
        validators=[Optional()],
        default="",
    )
    submit = SubmitField("Update Assignment")

    def validate(self, extra_validators=None):
        if not super().validate(extra_validators):
            return False
        return _validate_submission_review_recipient_form(self)

    def __init__(self, *args, **kwargs):
        super(EditAssignmentDetailsForm, self).__init__(*args, **kwargs)
        # Only allow templates that have a published version
        templates = FormTemplate.query.filter(
            FormTemplate.published_version_id.isnot(None)
        ).all()
        self.template_id.choices = build_template_select_choices(templates)
        self.public_form_theme.choices = public_form_theme_choices()
        # Populate data owner choices
        active_users = User.query.filter_by(active=True).order_by(User.name).all()
        self.data_owner_id.choices = [("", "— Select data owner —")] + [
            (u.id, f"{u.name} ({u.email})") for u in active_users
        ]

def _edit_template_period_is_free(form, assignment) -> bool:
    """False (with a form error) when another assignment already uses the
    submitted template + period; avoids a unique-constraint violation on save."""
    period_name = (form.period_name.data or "").strip()
    clash = (
        AssignedForm.query.filter(
            AssignedForm.template_id == form.template_id.data,
            AssignedForm.period_name == period_name,
            AssignedForm.id != assignment.id,
        )
        .with_entities(AssignedForm.id)
        .first()
    )
    if clash is None:
        return True
    message = _(
        "Another assignment already uses this form template with the period '%(period)s'. "
        "Choose a different period name or template.",
        period=period_name,
    )
    form.period_name.errors = list(form.period_name.errors) + [message]
    flash(message, "danger")
    return False


# Server-side pagination for the list pages whose grids are rendered client-side (DB-5):
# large default page so the grid still shows (almost) everything, but memory stays bounded.
_LIST_PER_PAGE_DEFAULT = 500
_LIST_PER_PAGE_MAX = 2000


def _list_page_args():
    """(page, per_page) from ``?page=`` / ``?per_page=`` with safe clamping."""
    return (
        clamp_int(request.args.get("page"), 1, minimum=1, maximum=100000),
        clamp_int(request.args.get("per_page"), _LIST_PER_PAGE_DEFAULT, minimum=1, maximum=_LIST_PER_PAGE_MAX),
    )


def _public_submission_status_counts(base_query):
    """{'total','pending','approved','rejected'} via one GROUP BY (not by loading rows)."""
    counts = {"total": 0, "pending": 0, "approved": 0, "rejected": 0}
    rows = (
        base_query.order_by(None)
        .with_entities(PublicSubmission.status, func.count(PublicSubmission.id))
        .group_by(PublicSubmission.status)
        .all()
    )
    for status, n in rows:
        key = getattr(status, "value", status)
        n = int(n or 0)
        counts["total"] += n
        if key in counts:
            counts[key] += n
    return counts


# === Assignment Management Routes ===
@bp.route("/assignments", methods=["GET"])
@permission_required_any('admin.assignments.view', 'nsd_funds.pm_overview')
def manage_assignments():
    page, per_page = _list_page_args()
    assignments_pagination = campaign_only(
        apply_assignment_access(
            AssignedForm.query, current_user, AssignedForm.id
        )
    ).options(
        db.joinedload(AssignedForm.template),
    ).order_by(AssignedForm.assigned_at.desc(), AssignedForm.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    assignments = assignments_pagination.items

    # Return JSON for API requests (mobile app)
    if is_json_request():
        # Batch-fetch submission counts to avoid N+1 queries
        assignment_ids = [a.id for a in assignments]
        submission_counts: dict = {}
        if assignment_ids:
            submission_counts = dict(
                db.session.query(
                    PublicSubmission.assigned_form_id,
                    func.count(PublicSubmission.id)
                ).filter(
                    PublicSubmission.assigned_form_id.in_(assignment_ids)
                ).group_by(PublicSubmission.assigned_form_id)
                .all()
            )

        assignments_data = []
        for assignment in assignments:
            template_name = assignment.template.name if assignment.template else None
            public_url = assignment.public_url if hasattr(assignment, 'public_url') and assignment.public_url else None

            public_submission_count = submission_counts.get(assignment.id, 0) if hasattr(assignment, 'public_submissions') else None

            assignments_data.append({
                'id': assignment.id,
                'period_name': assignment.period_name or 'Unnamed Assignment',
                'custom_name': assignment.custom_name or None,
                'display_name': assignment.display_name,
                'template_name': template_name,
                'template_id': assignment.template_id if assignment.template else None,
                'has_public_url': assignment.has_public_url() if hasattr(assignment, 'has_public_url') else False,
                'is_public_active': assignment.is_public_active if hasattr(assignment, 'is_public_active') else False,
                'public_url': public_url,
                'public_submission_count': public_submission_count,
                'requires_delegation_review': bool(getattr(assignment, 'requires_delegation_review', False)),
                'enable_page_submission': bool(getattr(assignment, 'enable_page_submission', False)),
                'enable_offline_download': bool(getattr(assignment, 'enable_offline_download', False)),
                'enable_upr_country_reporting_excel': assignment_uses_upr_country_reporting_excel(assignment),
                'enable_unified_country_plan_excel': assignment_uses_unified_country_plan_excel(assignment),
                'enable_export_excel': bool(getattr(assignment, 'enable_export_excel', False)),
                'enable_import_excel': bool(getattr(assignment, 'enable_import_excel', False)),
                'enable_export_pdf': bool(getattr(assignment, 'enable_export_pdf', False)),
                'email_attach_pdf': bool(getattr(assignment, 'email_attach_pdf', False)),
                'email_attach_excel': bool(getattr(assignment, 'email_attach_excel', False)),
            })
        return json_ok(
            assignments=assignments_data,
            count=len(assignments_data),
            total=assignments_pagination.total,
            page=assignments_pagination.page,
            per_page=assignments_pagination.per_page,
            pages=assignments_pagination.pages,
        )

    from app.routes.admin.project_assignments import project_grid_rows
    from app.services.projects.access import can_manage_projects
    from app.services.assignments.scheduled_create import list_visible_scheduled_creates
    from app.utils.common.datetime_helpers import format_in_org_timezone

    can_create_assignment = _has_assignment_perm("admin.assignments.create")
    scheduled_creates = list_visible_scheduled_creates() if can_create_assignment else []
    for row in scheduled_creates:
        row.scheduled_for_display = format_in_org_timezone(row.scheduled_for)

    return render_template("admin/assignments/assignments.html",
                         assignments=assignments,
                         assignments_pagination=assignments_pagination,
                         scheduled_creates=scheduled_creates,
                         project_rows=project_grid_rows(current_user),
                         can_manage_projects=can_manage_projects(current_user),
                         title="Assignments")


@bp.route("/assignments/api/review-recipients/search", methods=["GET"])
@permission_required('admin.assignments.view')
def api_search_submission_review_recipients():
    """Search admin-capable users for assignment submission review routing."""
    try:
        query = (request.args.get('q') or '').strip()
        if not query or len(query) < 2:
            return json_ok(users=[])

        safe_pattern = safe_ilike_pattern(query)
        users = (
            _admin_capable_user_search_query()
            .filter(db.or_(User.name.ilike(safe_pattern), User.email.ilike(safe_pattern)))
            .order_by(User.name)
            .limit(20)
            .all()
        )
        role_codes_by_user_id = AuthorizationService.prefetch_role_codes([u.id for u in users])
        return json_ok(users=[
            {
                'id': u.id,
                'name': u.name or u.email,
                'email': u.email,
                'rbac_role_codes': role_codes_by_user_id.get(u.id, []),
            }
            for u in users
        ])
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/assignments/gantt", methods=["GET"])
@permission_required('admin.assignments.view')
def assignments_gantt():
    """Display assignments in a Gantt chart timeline view grouped by template."""
    assignments = campaign_only(
        apply_assignment_access(
            AssignedForm.query, current_user, AssignedForm.id
        )
    ).options(
        db.joinedload(AssignedForm.template),
    ).order_by(AssignedForm.assigned_at.asc()).all()

    # Pre-load all country-type statuses in one query to avoid N+1
    assignment_ids = [a.id for a in assignments]
    all_statuses = (
        AssignmentEntityStatus.query
        .filter(
            AssignmentEntityStatus.assigned_form_id.in_(assignment_ids),
            AssignmentEntityStatus.entity_type == 'country',
        )
        .all()
    ) if assignment_ids else []
    statuses_by_assignment = defaultdict(list)
    for aes in all_statuses:
        statuses_by_assignment[aes.assigned_form_id].append(aes)

    # Group assignments by template
    template_groups = {}
    all_unique_countries = set()

    for assignment in assignments:
        template_name = assignment.template.name if assignment.template else 'Template Missing'

        if template_name not in template_groups:
            template_groups[template_name] = {
                'template_name': template_name,
                'assignments': [],
                'unique_countries': set(),
                'active_count': 0
            }

        # Get the earliest due date from country statuses (pre-loaded)
        earliest_due_date = None
        statuses = statuses_by_assignment[assignment.id]
        if statuses:
            due_dates = [aes.due_date for aes in statuses if aes.due_date]
            if due_dates:
                earliest_due_date = min(due_dates)

        if not earliest_due_date:
            earliest_due_date = assignment.assigned_at + timedelta(days=30)

        assignment_country_ids = {aes.entity_id for aes in statuses}

        assignment_data = {
            'id': assignment.id,
            'name': assignment.period_name,
            'template': template_name,
            'start_date': assignment.assigned_at.strftime('%Y-%m-%d'),
            'end_date': earliest_due_date.strftime('%Y-%m-%d'),
            'assigned_at': assignment.assigned_at,
            'due_date': earliest_due_date,
            'countries_count': len(assignment_country_ids),
            'public_active': assignment.is_public_active,
            'has_public_url': assignment.has_public_url()
        }

        template_groups[template_name]['assignments'].append(assignment_data)
        template_groups[template_name]['unique_countries'].update(assignment_country_ids)
        all_unique_countries.update(assignment_country_ids)

        if assignment.is_public_active:
            template_groups[template_name]['active_count'] += 1

    # Convert sets to counts and add to template groups
    for template_group in template_groups.values():
        template_group['total_countries'] = len(template_group['unique_countries'])
        # Remove the set as it's not JSON serializable
        del template_group['unique_countries']

    # Convert to list and sort by template name
    grouped_assignments = list(template_groups.values())
    grouped_assignments.sort(key=lambda x: x['template_name'])

    # Add total unique countries count to the template context
    total_unique_countries = len(all_unique_countries)

    return render_template("admin/assignments/gantt_chart.html",
                         grouped_assignments=grouped_assignments,
                         total_unique_countries=total_unique_countries,
                         title="Assignments Timeline")

def _flash_created_assignment(result):
    new_assignment = result.assignment
    if result.missing_data_owner:
        flash(_("No data owner was set for this assignment. Consider assigning one for governance accountability."), "warning")
    created_aes_list = result.created_aes_list
    if created_aes_list:
        if result.send_notifications:
            if result.notification_job_id:
                current_app.logger.info(
                    "Creating assignment: queued notification job %s for %s entities",
                    result.notification_job_id,
                    len(created_aes_list),
                )
            elif result.notification_queue_failed:
                flash(
                    "The assignment was created, but its notifications could not be queued. "
                    "No notifications were sent.",
                    "warning",
                )
        else:
            current_app.logger.info(
                "Creating assignment: notifications skipped (send_notifications=False)"
            )
        total_entities = len(created_aes_list)
        entity_parts = [
            f"{count} {entity_type.replace('_', ' ')}"
            for entity_type, count in result.entity_counts.items()
        ]
        success_msg = (
            f"Assignment '{new_assignment.period_name}' created successfully with "
            f"{total_entities} entities ({', '.join(entity_parts)})."
        )
        if new_assignment.has_public_url():
            public_status = "active" if new_assignment.is_public_active else "inactive"
            success_msg += f" Public URL generated and is {public_status}."
        if result.send_notifications:
            if result.notification_job_id:
                success_msg += (
                    " Notifications are being sent in the background; follow progress and "
                    "any failures in Communication Center > Background jobs."
                )
        else:
            success_msg += " No notifications were sent."
        flash(success_msg, "success")
    else:
        success_msg = (
            f"Assignment '{new_assignment.period_name}' created successfully. No entities assigned yet."
        )
        if new_assignment.has_public_url():
            public_status = "active" if new_assignment.is_public_active else "inactive"
            success_msg += f" Public URL generated and is {public_status}."
        flash(success_msg, "success")


def _redirect_after_assignment_create(assignment):
    if not user_can_access_assigned_form(current_user, assignment.id):
        flash(
            _("This assignment is restricted to roles you do not hold, so it is hidden from your lists."),
            "info",
        )
        return redirect(url_for("assignment_management.manage_assignments"))
    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment.id))


def _posted_schedule_datetime(form):
    from app.services.assignments.scheduled_create import parse_org_datetime_local

    raw = (getattr(form, "scheduled_for", None) and form.scheduled_for.data) or request.form.get("scheduled_for")
    return parse_org_datetime_local(raw), (str(raw).strip() if raw else "")


@bp.route("/assignments/new", methods=["GET", "POST"])
@permission_required('admin.assignments.create')
def new_assignment():
    from app.services.assignments.create_service import (
        CampaignAssignmentCreateError,
        create_campaign_assignment,
    )
    from app.services.assignments.scheduled_create import (
        ScheduledAssignmentCreateError,
        find_open_scheduled_create,
        payload_from_create_form,
        schedule_campaign_assignment_create,
    )
    from app.utils.common.datetime_helpers import format_in_org_timezone

    form = AssignedFormForm()
    enabled_entity_groups = get_enabled_entity_groups()
    copy_source_groups = _copy_source_assignment_groups()
    page_kwargs = _create_assignment_page_kwargs(
        form,
        copy_source_groups=copy_source_groups,
        enabled_entity_groups=enabled_entity_groups,
    )

    if form.validate_on_submit():
        try:
            selected_template = FormTemplate.query.get(form.template_id.data)
            if not selected_template or not selected_template.published_version_id:
                flash("Cannot create assignment: selected template has no published version.", "warning")
                return render_template("admin/assignments/manage_assignment.html", **page_kwargs)

            period_name = (form.period_name.data or '').strip()
            form.period_name.data = period_name
            payload = payload_from_create_form(
                form,
                custom_name_translations=_parse_custom_name_translations_from_form(),
            )
            scheduled_for_utc, scheduled_raw = _posted_schedule_datetime(form)
            confirm_duplicate = bool(payload.get("confirm_duplicate"))

            existing = AssignedForm.query.filter_by(
                template_id=form.template_id.data,
                period_name=period_name
            ).first() if period_name else None
            if existing and not confirm_duplicate:
                flash(
                    _("An assignment already exists for this template and period (ID %(id)s). Confirm to create a duplicate, or edit/reactivate the existing one instead.",
                      id=existing.id),
                    "warning"
                )
                return redirect(url_for("assignment_management.new_assignment"))

            pending_schedule = find_open_scheduled_create(form.template_id.data, period_name)
            if pending_schedule and not confirm_duplicate:
                flash(
                    _("A scheduled assignment already exists for this template and period. Confirm to continue, or edit the existing schedule instead."),
                    "warning",
                )
                return redirect(url_for("assignment_management.new_assignment"))

            if scheduled_raw:
                if scheduled_for_utc is None:
                    flash(_("Enter a valid schedule date and time."), "warning")
                    return render_template("admin/assignments/manage_assignment.html", **page_kwargs)
                row = schedule_campaign_assignment_create(
                    payload,
                    scheduled_for_utc,
                    actor_user_id=current_user.id,
                )
                flash(
                    _(
                        "Assignment '%(period)s' is scheduled to be created at %(when)s.",
                        period=row.period_name,
                        when=format_in_org_timezone(row.scheduled_for),
                    ),
                    "success",
                )
                return redirect(url_for("assignment_management.manage_assignments"))

            if not _can_manage_assignment_access():
                payload["allowed_roles_submitted"] = False
            result = create_campaign_assignment(
                payload,
                actor_user_id=current_user.id,
                notification_source="create",
                apply_access=_can_manage_assignment_access(),
            )
            _start_assignment_notification_job_after_commit(result.notification_job_id)
            _flash_created_assignment(result)
            return _redirect_after_assignment_create(result.assignment)
        except (CampaignAssignmentCreateError, ScheduledAssignmentCreateError) as exc:
            request_transaction_rollback()
            flash(exc.message, "warning")
            return redirect(url_for("assignment_management.new_assignment"))
        except Exception as e:
            request_transaction_rollback()
            flash("Error creating assignment.", "danger")
            current_app.logger.error(f"Error creating assignment: {e}", exc_info=True)

    return render_template("admin/assignments/manage_assignment.html", **page_kwargs)


def _scheduled_create_or_404(schedule_id):
    row = ScheduledAssignmentCreate.query.get(schedule_id)
    if not row:
        abort(404)
    return row


@bp.route("/assignments/scheduled/<int:schedule_id>", methods=["GET", "POST"])
@permission_required('admin.assignments.create')
def edit_scheduled_assignment_create(schedule_id):
    from app.services.assignments.scheduled_create import (
        ScheduledAssignmentCreateError,
        payload_from_create_form,
        scheduled_create_prefill,
        update_scheduled_assignment_create,
    )
    from app.utils.common.datetime_helpers import format_in_org_timezone

    row = _scheduled_create_or_404(schedule_id)
    if not row.is_editable:
        flash(_("This scheduled assignment can no longer be edited."), "warning")
        return redirect(url_for("assignment_management.manage_assignments"))

    form = AssignedFormForm()
    enabled_entity_groups = get_enabled_entity_groups()
    copy_source_groups = _copy_source_assignment_groups()
    prefill = scheduled_create_prefill(row)
    if request.method == "GET":
        form.scheduled_for.data = prefill.get("scheduled_for_local") or ""
        form.period_name.data = prefill.get("period_name") or ""
        form.custom_name.data = prefill.get("custom_name") or ""
        form.template_id.data = prefill.get("template_id")
    page_kwargs = _create_assignment_page_kwargs(
        form,
        copy_source_groups=copy_source_groups,
        enabled_entity_groups=enabled_entity_groups,
        scheduled_create=row,
        scheduled_prefill=prefill,
    )

    if form.validate_on_submit():
        try:
            payload = payload_from_create_form(
                form,
                custom_name_translations=_parse_custom_name_translations_from_form(),
            )
            scheduled_for_utc, scheduled_raw = _posted_schedule_datetime(form)
            if not scheduled_raw or scheduled_for_utc is None:
                flash(_("Enter a valid schedule date and time."), "warning")
                return render_template("admin/assignments/manage_assignment.html", **page_kwargs)
            update_scheduled_assignment_create(row, payload, scheduled_for_utc)
            flash(
                _(
                    "Scheduled assignment '%(period)s' updated. It will be created at %(when)s.",
                    period=row.period_name,
                    when=format_in_org_timezone(row.scheduled_for),
                ),
                "success",
            )
            return redirect(url_for("assignment_management.manage_assignments"))
        except ScheduledAssignmentCreateError as exc:
            request_transaction_rollback()
            flash(exc.message, "warning")
            return redirect(url_for("assignment_management.edit_scheduled_assignment_create", schedule_id=row.id))
        except Exception as e:
            request_transaction_rollback()
            flash(_("Error updating the scheduled assignment."), "danger")
            current_app.logger.error("Error updating scheduled assignment %s: %s", row.id, e, exc_info=True)

    return render_template("admin/assignments/manage_assignment.html", **page_kwargs)


@bp.route("/assignments/scheduled/<int:schedule_id>/cancel", methods=["POST"])
@permission_required('admin.assignments.create')
def cancel_scheduled_assignment_create_route(schedule_id):
    from app.services.assignments.scheduled_create import (
        ScheduledAssignmentCreateError,
        cancel_scheduled_assignment_create,
    )

    row = _scheduled_create_or_404(schedule_id)
    try:
        cancel_scheduled_assignment_create(row)
        flash(_("Scheduled assignment create cancelled."), "success")
    except ScheduledAssignmentCreateError as exc:
        flash(exc.message, "warning")
    except Exception as e:
        request_transaction_rollback()
        flash(_("Error cancelling the scheduled assignment."), "danger")
        current_app.logger.error("Error cancelling scheduled assignment %s: %s", schedule_id, e, exc_info=True)
    return redirect(url_for("assignment_management.manage_assignments"))


@bp.route("/assignments/scheduled/<int:schedule_id>/create-now", methods=["POST"])
@permission_required('admin.assignments.create')
def create_scheduled_assignment_now_route(schedule_id):
    from app.models.assignments import SCHEDULED_ASSIGNMENT_CREATE_FAILED
    from app.services.assignments.create_service import CampaignAssignmentCreateError
    from app.services.assignments.scheduled_create import (
        ScheduledAssignmentCreateError,
        create_scheduled_assignment_now,
    )
    from app.utils.common.datetime_helpers import naive_utc, utcnow

    row = _scheduled_create_or_404(schedule_id)
    try:
        create_scheduled_assignment_now(row, actor_user_id=current_user.id)
        result = getattr(row, "_create_result", None)
        if result is not None:
            _flash_created_assignment(result)
            return _redirect_after_assignment_create(result.assignment)
        flash(_("Assignment created from the schedule."), "success")
        return redirect(url_for("assignment_management.manage_assignments"))
    except (ScheduledAssignmentCreateError, CampaignAssignmentCreateError) as exc:
        # Roll back the partial assignment write, then persist the failed
        # schedule. request_transaction_rollback() would skip the request commit.
        db.session.rollback()
        failed = ScheduledAssignmentCreate.query.get(schedule_id)
        if failed:
            failed.status = SCHEDULED_ASSIGNMENT_CREATE_FAILED
            failed.last_error = str(exc.message)[:600]
            failed.updated_at = naive_utc(utcnow())
        flash(exc.message, "warning")
        return redirect(url_for("assignment_management.manage_assignments"))
    except Exception as e:
        db.session.rollback()
        failed = ScheduledAssignmentCreate.query.get(schedule_id)
        if failed:
            failed.status = SCHEDULED_ASSIGNMENT_CREATE_FAILED
            from app.utils.common.safe_errors import summarize_exception_for_client

            failed.last_error = summarize_exception_for_client(
                e, _("Error creating the scheduled assignment.")
            )[:600]
            failed.updated_at = naive_utc(utcnow())
        flash(_("Error creating the scheduled assignment."), "danger")
        current_app.logger.error("Error creating scheduled assignment %s: %s", schedule_id, e, exc_info=True)
        return redirect(url_for("assignment_management.manage_assignments"))



@bp.route("/assignments/<int:assignment_id>/copy-config", methods=["GET"])
@permission_required('admin.assignments.create')
def assignment_copy_config(assignment_id):
    """Prefill payload for the create-assignment 'copy configuration' dropdown."""
    assignment = AssignedForm.query.filter_by(id=assignment_id).first()
    if not assignment:
        return json_not_found(_("Assignment not found."))
    template = assignment.template
    if not template or not template.published_version_id:
        return json_bad_request(
            _("This assignment's template has no published version, so it cannot be copied.")
        )
    return json_ok(config=_assignment_copy_config(assignment))


@bp.route("/assignments/check_duplicate", methods=["GET"])
@permission_required_any('admin.assignments.create', ASSIGNMENT_DETAILS_PERMISSION)
def check_assignment_duplicate():
    """Duplicate checker for the create/edit-assignment UI (live warning and submit preflight).

    ``exclude_assignment_id`` skips the assignment being edited.
    ``exclude_schedule_id`` skips the scheduled create being edited.
    """
    from app.services.assignments.scheduled_create import find_open_scheduled_create

    template_id = request.args.get("template_id", type=int)
    period_name = (request.args.get("period_name") or "").strip()
    exclude_assignment_id = request.args.get("exclude_assignment_id", type=int)
    exclude_schedule_id = request.args.get("exclude_schedule_id", type=int)

    if not template_id or not period_name:
        return json_ok(exists=False)

    query = AssignedForm.query.filter_by(template_id=template_id, period_name=period_name)
    if exclude_assignment_id:
        query = query.filter(AssignedForm.id != exclude_assignment_id)
    existing = query.first()
    if not existing:
        pending = find_open_scheduled_create(
            template_id, period_name, exclude_id=exclude_schedule_id
        )
        if pending:
            return json_ok(exists=True, scheduled=True, assignment={
                "id": pending.id,
                "template_id": pending.template_id,
                "template_name": pending.template.name if pending.template else None,
                "period_name": pending.period_name,
                "scheduled": True,
            })
        return json_ok(exists=False)

    if not user_can_access_assigned_form(current_user, existing.id):
        return json_ok(exists=True, assignment={
            "id": None,
            "template_id": existing.template_id,
            "template_name": None,
            "period_name": existing.period_name,
            "restricted": True,
        })

    template_name = None
    with suppress(Exception):
        template_name = existing.template.name if existing.template else None

    return json_ok(exists=True, assignment={
        "id": existing.id,
        "template_id": existing.template_id,
        "template_name": template_name,
        "period_name": existing.period_name,
        "is_active": bool(getattr(existing, "is_active", True)),
        "is_closed": bool(getattr(existing, "is_closed", False)),
        "is_effectively_closed": bool(getattr(existing, "is_effectively_closed", False)),
    })

@bp.route("/assignments/notification-preview", methods=["GET"])
@permission_required('admin.assignments.create')
def assignment_notification_preview():
    """
    Returns a preview of notifications that would be sent when creating an assignment.
    Used by the create-assignment UI to show recipient counts in the confirmation dialog
    and warn when audience settings disable notifications.

    Query params:
        country_ids[] – list of country IDs that will be in the new assignment
    """
    from app.services.platform.app_settings_service import audience_bucket_enabled
    from app.models.enums import NotificationType
    from app.services.notification.audience import (
        collect_entity_admin_audience_recipient_ids,
        get_assignment_editor_submitter_user_ids_for_entity,
    )
    from app.services.notification.creation import (
        get_user_preferences_batch,
        is_notification_type_enabled_for_user,
    )
    # Single source of truth for email eligibility — the exact same filter
    # used when the grouped email is actually sent (send_grouped_entity_email).
    # Reusing it here (instead of a preview-only check) guarantees the counts
    # shown to the admin match what will actually be sent.
    from app.services.notification.emails import filter_instant_email_eligible_user_ids

    focal_enabled = audience_bucket_enabled(NotificationType.assignment_created, "focal_points")
    admins_enabled = (
        audience_bucket_enabled(NotificationType.assignment_created, "admin_users")
        or audience_bucket_enabled(NotificationType.assignment_created, "system_managers")
    )

    country_ids_raw = request.args.getlist('country_ids[]') or request.args.getlist('country_ids')
    try:
        country_ids = list(dict.fromkeys(int(c) for c in country_ids_raw if c))
    except (ValueError, TypeError):
        return json_bad_request("Invalid country_ids")

    notify_admins = request.args.get('notify_admins', '0') in ('1', 'true', 'yes', 'on')
    exclude_ids = [current_user.id] if current_user and current_user.is_authenticated else []

    def _email_batch_country_ids(focal_by_country, email_eligible_ids):
        """
        Countries that would receive a grouped email (matches notify_assignment_created).
        """
        batch: set[int] = set()
        admin_only_by_country: dict[int, list[int]] = {}
        all_admin_only_ids: set[int] = set()

        for cid in country_ids:
            focal_ids = focal_by_country.get(cid, set())
            if any(uid in email_eligible_ids for uid in focal_ids):
                batch.add(cid)
                continue
            if not notify_admins:
                continue
            country_admins = collect_entity_admin_audience_recipient_ids(
                NotificationType.assignment_created,
                EntityType.country.value,
                cid,
                exclude_user_ids=exclude_ids,
            )
            admin_only = [uid for uid in country_admins if uid not in focal_ids]
            if admin_only:
                admin_only_by_country[cid] = admin_only
                all_admin_only_ids.update(admin_only)

        if admin_only_by_country and all_admin_only_ids:
            admin_prefs = get_user_preferences_batch(list(all_admin_only_ids))
            admin_email_eligible = set(filter_instant_email_eligible_user_ids(
                list(all_admin_only_ids),
                NotificationType.assignment_created,
                preferences_cache=admin_prefs,
            ))
            for cid, admin_only in admin_only_by_country.items():
                if any(uid in admin_email_eligible for uid in admin_only):
                    batch.add(cid)
        return batch

    def _admin_preview_for_countries(cids, focal_by_country=None):
        """
        Org/system admin preview using per-country focal exclusion (matches notify_assignment_created).
        A user who is focal for country A but admin-only for country B is counted for B.
        """
        focal_by_country = focal_by_country or {}
        admin_total_union: set[int] = set()
        admin_only_union: set[int] = set()
        for cid in cids:
            country_admins = collect_entity_admin_audience_recipient_ids(
                NotificationType.assignment_created,
                EntityType.country.value,
                cid,
                exclude_user_ids=exclude_ids,
            )
            admin_total_union.update(country_admins)
            focal_cover = focal_by_country.get(cid, set())
            admin_only_union.update(uid for uid in country_admins if uid not in focal_cover)

        if not admin_only_union:
            return 0, 0, len(admin_total_union)

        admin_prefs = get_user_preferences_batch(list(admin_only_union))
        admin_notif_ids = [
            uid for uid in admin_only_union
            if is_notification_type_enabled_for_user(
                uid, NotificationType.assignment_created, preferences_cache=admin_prefs
            )
        ]
        # Matches notify_assignment_created: CC email eligibility is computed on the
        # raw admin-only set (not the in-app-filtered subset), same as send_grouped_entity_email.
        admin_email_count = len(filter_instant_email_eligible_user_ids(
            list(admin_only_union), NotificationType.assignment_created, preferences_cache=admin_prefs
        ))
        return len(admin_notif_ids), admin_email_count, len(admin_total_union)

    if not focal_enabled:
        admin_users, admin_email_users, admin_total_users = (
            _admin_preview_for_countries(country_ids) if country_ids else (0, 0, 0)
        )
        # Focal points get nothing, but admins can still be emailed (as the primary "To",
        # per build_grouped_entity_email_preview's to/cc swap) if notify_admins is ticked —
        # matches notify_assignment_created, which no longer sends to focal_user_ids when
        # this bucket is disabled but still CCs/emails admin_only recipients.
        email_batch_countries = (
            _email_batch_country_ids({}, set()) if country_ids else set()
        )
        return json_ok(
            focal_points_enabled=False,
            total_focal_users=0,
            email_users=0,
            admins_enabled=admins_enabled,
            admin_users=admin_users,
            admin_total_users=admin_total_users,
            admin_email_users=admin_email_users,
            entities_count=len(country_ids),
            email_batch_count=len(email_batch_countries),
            countries_without_focal_count=len(country_ids),
            message="Notifications for 'assignment_created' are disabled in platform settings (Admin → Settings → Notifications)."
        )

    if not country_ids:
        return json_ok(
            focal_points_enabled=True,
            total_focal_users=0,
            email_users=0,
            admins_enabled=admins_enabled,
            admin_users=0,
            admin_total_users=0,
            admin_email_users=0,
            entities_count=0,
            email_batch_count=0,
            countries_without_focal_count=0,
        )

    admin_users, admin_email_users, admin_total_users = (0, 0, 0)

    # Focal points per selected country (role-aware: admins excluded from focal bucket)
    focal_by_country = defaultdict(set)
    for cid in country_ids:
        for uid in get_assignment_editor_submitter_user_ids_for_entity(
            EntityType.country.value,
            cid,
            exclude_user_ids=exclude_ids,
        ):
            focal_by_country[cid].add(uid)

    all_user_ids = sorted(set().union(*focal_by_country.values()) if focal_by_country else set())

    admin_users, admin_email_users, admin_total_users = _admin_preview_for_countries(
        country_ids, focal_by_country
    )

    countries_with_focal = sum(1 for cid in country_ids if focal_by_country.get(cid))
    countries_without_focal_count = len(country_ids) - countries_with_focal

    prefs_cache = get_user_preferences_batch(all_user_ids) if all_user_ids else {}
    email_eligible_ids = set(filter_instant_email_eligible_user_ids(
        all_user_ids, NotificationType.assignment_created, preferences_cache=prefs_cache
    )) if all_user_ids else set()

    email_batch_countries = _email_batch_country_ids(focal_by_country, email_eligible_ids)

    notif_enabled_ids = [
        uid for uid in all_user_ids
        if is_notification_type_enabled_for_user(
            uid, NotificationType.assignment_created, preferences_cache=prefs_cache
        )
    ] if all_user_ids else []

    return json_ok(
        focal_points_enabled=True,
        total_focal_users=len(notif_enabled_ids),
        email_users=len(email_eligible_ids),
        admins_enabled=admins_enabled,
        admin_users=admin_users,
        admin_total_users=admin_total_users,
        admin_email_users=admin_email_users,
        entities_count=len(country_ids),
        email_batch_count=len(email_batch_countries),
        countries_without_focal_count=countries_without_focal_count,
    )


@bp.route("/assignments/notification-email-preview", methods=["GET"])
@permission_required('admin.assignments.create')
def assignment_notification_email_preview():
    """
    Preview grouped assignment-created email for one country (subject, body, To, CC).
    Used by the create-assignment UI before the assignment exists.

    Query params:
        country_id, template_id, period_name
        due_date (optional, YYYY-MM-DD), custom_name (optional)
        notify_admins (0|1, default 0)
    """
    from app.services.notification.notifiers.assignment import preview_assignment_created_grouped_email
    from datetime import datetime

    try:
        country_id = int(request.args.get('country_id', ''))
    except (ValueError, TypeError):
        return json_bad_request("Invalid country_id")

    try:
        template_id = int(request.args.get('template_id', ''))
    except (ValueError, TypeError):
        return json_bad_request("Invalid template_id")

    period_name = (request.args.get('period_name') or '').strip()
    custom_name = (request.args.get('custom_name') or '').strip() or None
    notify_admins = request.args.get('notify_admins', '0') in ('1', 'true', 'yes', 'on')

    due_date = None
    due_date_raw = (request.args.get('due_date') or '').strip()
    if due_date_raw:
        try:
            due_date = datetime.strptime(due_date_raw, '%Y-%m-%d').date()
        except ValueError:
            return json_bad_request("Invalid due_date (use YYYY-MM-DD)")

    exclude_ids = [current_user.id] if current_user and current_user.is_authenticated else None

    preview = preview_assignment_created_grouped_email(
        country_id,
        template_id,
        period_name,
        due_date=due_date,
        custom_name=custom_name,
        notify_admins=notify_admins,
        exclude_user_ids=exclude_ids,
    )
    return json_ok(**preview)


@bp.route("/assignments/edit/<int:assignment_id>", methods=["GET", "POST"])
@permission_required_any(
    ASSIGNMENT_DETAILS_PERMISSION,
    ASSIGNMENT_ENTITIES_MANAGE_PERMISSION,
    ASSIGNMENT_ENTITY_STATUS_PERMISSION,
)
def edit_assignment(assignment_id):
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused
    form = EditAssignmentDetailsForm(obj=assignment)
    if not form.is_submitted():
        form.submission_review_recipient_user_ids.data = (
            assignment.submission_review_recipient_user_ids_csv
        )
        form.public_form_theme.data = normalize_theme_key(assignment.public_form_theme)
        populate_standard_excel_flags_from_legacy(assignment, form)
    enabled_entity_groups = get_enabled_entity_groups()

    if request.method == "POST" and not _can_edit_assignment_details():
        if is_json_request():
            return json_forbidden("Assignment details permission required.")
        flash(_("You do not have permission to update assignment details."), "warning")
        return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

    if form.validate_on_submit() and _edit_template_period_is_free(form, assignment):
        # Snapshot for the audit trail before any mutation; never let audit
        # bookkeeping fail the edit itself.
        audit_before = {}
        audit_due_date_before = None
        with suppress(Exception):
            audit_before = assignment_settings_snapshot(assignment)
            audit_due_date_before = country_due_dates_snapshot(assignment)
        try:
            previous_template_id = assignment.template_id
            previous_page_mode = bool(assignment.enable_page_submission)
            next_page_mode = bool(form.enable_page_submission.data)
            assignment.template_id = form.template_id.data
            assignment.period_name = (form.period_name.data or '').strip()
            ensure_reporting_period_for_label(assignment.period_name)
            sync_assigned_form_reporting_period(assignment)
            assignment.custom_name = (form.custom_name.data or '').strip() or None
            assignment.custom_name_translations = _parse_custom_name_translations_from_form()
            assignment.expiry_date = form.expiry_date.data if form.expiry_date.data else None
            assignment.data_owner_id = form.data_owner_id.data or None
            assignment.requires_delegation_review = bool(form.requires_delegation_review.data)
            assignment.enable_page_submission = next_page_mode
            assignment.enable_offline_download = bool(form.enable_offline_download.data)
            assignment.public_collect_submitter_info = bool(form.public_collect_submitter_info.data)
            if "public_form_theme" in request.form:
                assignment.public_form_theme = normalize_theme_key(form.public_form_theme.data) or None
            assignment.enable_export_excel = bool(form.enable_export_excel.data)
            assignment.enable_import_excel = bool(form.enable_import_excel.data)
            assignment.enable_export_pdf = bool(form.enable_export_pdf.data)
            assignment.email_attach_pdf = bool(form.email_attach_pdf.data)
            assignment.email_attach_excel = bool(form.email_attach_excel.data)
            sync_assignment_custom_excel_flags(assignment)
            _apply_submission_review_recipient_from_form(assignment, form)
            _apply_assignment_access_from_form(assignment)

            template_changed = previous_template_id != assignment.template_id
            page_mode_changed = previous_page_mode != next_page_mode
            if template_changed or page_mode_changed:
                from app.services.assignments.page_submission_service import (
                    apply_page_submission_mode_change,
                    clear_page_statuses_for_assignment,
                )
                if template_changed:
                    clear_page_statuses_for_assignment(assignment)
                if page_mode_changed or (template_changed and next_page_mode):
                    page_mode_summary = apply_page_submission_mode_change(
                        assignment,
                        next_page_mode,
                        getattr(current_user, 'id', None),
                    )
                    _flash_page_mode_change(page_mode_summary, template_changed=template_changed)

            # Warn if active assignment has no data owner
            if assignment.is_active and not assignment.data_owner_id:
                flash(_("This active assignment has no data owner. Consider assigning one for governance accountability."), "warning")

            # Assignment-level due date is only editable while no entity has one.
            # Once any entity has a due date, those stay managed per entity.
            audit_due_date_after = None
            if form.due_date.data:
                if assignment.earliest_due_date is not None:
                    flash(
                        _("Due date was not changed because some entities already have their own due dates."),
                        "warning",
                    )
                else:
                    entity_statuses = assignment.entity_statuses.all()
                    if entity_statuses:
                        for aes in entity_statuses:
                            aes.due_date = form.due_date.data
                        with suppress(Exception):
                            audit_due_date_after = country_due_dates_snapshot(assignment)
                    else:
                        flash(
                            _("Due date was not saved because this assignment has no entities yet."),
                            "warning",
                        )

            db.session.flush()
            with suppress(Exception):
                audit_details, audit_description = build_assignment_update_audit(
                    assignment,
                    audit_before,
                    assignment_settings_snapshot(assignment),
                    country_due_date_before=audit_due_date_before,
                    country_due_date_after=audit_due_date_after,
                )
                if assignment_update_has_field_changes(audit_details):
                    set_audit_details(**audit_details)
                    set_audit_description(audit_description)
                else:
                    # Successful save, identical snapshot — do not write a
                    # "Updated an assignment: no fields changed" audit row.
                    skip_activity_log()
            flash(f"Assignment '{assignment.period_name}' updated successfully.", "success")
            if not user_can_access_assigned_form(current_user, assignment.id):
                flash(
                    _("This assignment is now restricted to roles you do not hold, so it is hidden from your lists."),
                    "info",
                )
            return redirect(url_for("assignment_management.manage_assignments"))
        except Exception as e:
            request_transaction_rollback()
            flash("An error occurred. Please try again.", "danger")
            current_app.logger.error(f"Error updating assignment {assignment_id}: {e}", exc_info=True)

    if request.method == "POST":
        # Re-rendering the form after a POST means nothing was saved. The 200
        # response is still audited, so keep the row from claiming an update.
        with suppress(Exception):
            reason = "form validation failed" if form.errors else "the update could not be saved"
            label = assignment_audit_label(assignment)
            quoted = f" '{label}'" if label else ""
            set_audit_details(
                assignment_title=label,
                changes=[f"Not saved — {reason}"],
            )
            set_audit_description(f"Attempted to update an assignment{quoted}: {reason}")

    # Get assignment country entity statuses (for backward compatibility)
    assignment_countries = assignment.country_statuses.all()
    # Get all assignment entity statuses (for entity management)
    assignment_entities = assignment.entity_statuses.all()

    from app.services.organization.entity_service import EntityService

    aes_name_map = EntityService.batch_entity_names(
        [(aes.entity_type, aes.entity_id) for aes in assignment_entities],
        include_hierarchy=True,
    )
    assignment_entity_display = {
        aes.id: aes_name_map.get((aes.entity_type, aes.entity_id), '')
        for aes in assignment_entities
    }

    setter_ids = {
        aes.status_changed_by_user_id
        for aes in assignment_entities
        if aes.status_changed_by_user_id
    }
    setters_by_id = {}
    if setter_ids:
        for user in User.query.filter(User.id.in_(setter_ids)).all():
            setters_by_id[user.id] = _status_changed_by_user_payload(user)
    assignment_entity_status_setters = {
        aes.id: setters_by_id.get(aes.status_changed_by_user_id)
        for aes in assignment_entities
    }
    assignment_entity_status_notes = note_summaries_by_aes(
        [aes.id for aes in assignment_entities]
    )

    country_ids = [
        aes.entity_id for aes in assignment_entities if aes.entity_type == 'country'
    ]
    # NSD projects: resolve FDS via the project's country (keyed by project id for the UI)
    project_country_map: dict = {}
    from app.models.projects import Project
    project_ids = [
        aes.entity_id for aes in assignment_entities if aes.entity_type == EntityType.project.value
    ]
    if project_ids:
        for proj in Project.query.filter(Project.id.in_(project_ids)).all():
            if proj.country_id:
                project_country_map[proj.id] = proj.country_id
                country_ids.append(proj.country_id)
    assignment_entity_fds_members = {}
    if country_ids:
        countries = (
            Country.query.options(joinedload(Country.fds_member_user))
            .filter(Country.id.in_(set(country_ids)))
            .all()
        )
        by_country = {}
        for country in countries:
            fds_user = country.fds_member_user
            by_country[country.id] = {
                'fds_member_user_id': country.fds_member_user_id,
                'fds_member_name': fds_member_user_display_name(fds_user),
                'fds_member_email': (fds_user.email or '') if fds_user else '',
                'fds_member_active': bool(fds_user.active) if fds_user else True,
                'fds_member_profile_color': (
                    (fds_user.profile_color or '') if fds_user else ''
                ),
            }
        assignment_entity_fds_members.update(by_country)
        for project_id, country_id in project_country_map.items():
            if country_id in by_country:
                assignment_entity_fds_members[project_id] = by_country[country_id]

    # Projects available to attach on the Add Entities → Projects tab
    all_projects = (
        Project.query.options(joinedload(Project.country))
        .order_by(Project.reference.asc())
        .all()
    )
    projects_for_assign = [
        {
            "id": p.id,
            "reference": p.reference,
            "title": p.title or "",
            "country_name": (p.country.name if p.country else "") or "",
        }
        for p in all_projects
    ]
    assignment_project_ids = [
        aes.entity_id for aes in assignment_entities if aes.entity_type == EntityType.project.value
    ]

    # Create form for editing assignment entity status
    edit_aes_form = AssignmentEntityStatusForm()
    assignment_entity_status_choices = AssignmentEntityStatusValue.choices()
    assignment_overview = AssignmentService.build_status_overview(
        assignment, assignment_entities
    )

    return render_template("admin/assignments/manage_assignment.html",
                         assignment=assignment,
                         form=form,
                         assignment_countries=assignment_countries,
                         assignment_entities=assignment_entities,
                         assignment_entity_display=assignment_entity_display,
                         assignment_entity_fds_members=assignment_entity_fds_members,
                         assignment_entity_status_setters=assignment_entity_status_setters,
                         assignment_entity_status_notes=assignment_entity_status_notes,
                         assignment_overview=assignment_overview,
                         edit_aes_form=edit_aes_form,
                         assignment_entity_status_choices=assignment_entity_status_choices,
                         get_localized_country_name=get_localized_country_name,
                         EntityService=EntityService,
                         title=f"Edit Assignment: {assignment.period_name}",
                         enabled_entity_types=enabled_entity_groups,
                         projects_for_assign=projects_for_assign,
                         assignment_project_ids=assignment_project_ids,
                         submission_review_recipient_users=_submission_review_recipient_users_for_template(form, assignment),
                         **_manage_assignment_permission_context(assignment=assignment),
                         **_manage_assignment_country_context())

@bp.route("/assignments/edit/<int:assignment_id>/add_projects", methods=["POST"])
@permission_required('admin.assignments.entities.manage')
def add_projects_to_assignment(assignment_id):
    """Retired: projects are reported through their own project assignment."""
    AssignedForm.query.get_or_404(assignment_id)
    flash(
        _("Projects are no longer added to a campaign. Open the project from the Assignments list to manage its reports."),
        "info",
    )
    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))


@bp.route("/assignments/edit/<int:assignment_id>/add_countries", methods=["POST"])
@permission_required('admin.assignments.entities.manage')
def add_countries_to_assignment(assignment_id):
    assignment = AssignedForm.query.get_or_404(assignment_id)
    selected_country_ids = request.form.getlist('country_ids')

    if not selected_country_ids:
        flash("No countries selected.", "warning")
        return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

    try:
        added_count = 0
        created_aes_list = []
        existing_country_ids = {
            aes.entity_id
            for aes in AssignmentEntityStatus.query.filter(
                AssignmentEntityStatus.assigned_form_id == assignment_id,
                AssignmentEntityStatus.entity_type == EntityType.country.value,
            ).all()
        }
        for country_id in selected_country_ids:
            if country_id not in existing_country_ids:
                aes = AssignmentEntityStatus(
                    assigned_form_id=assignment_id,
                    entity_type=EntityType.country.value,
                    entity_id=country_id,
                    status='pending'
                )
                db.session.add(aes)
                created_aes_list.append(aes)
                existing_country_ids.add(country_id)
                added_count += 1

        db.session.flush()

        # Send notifications to focal points for each newly added country, dispatched
        # asynchronously (after commit) so adding many countries at once can't hold this
        # request open — see docs/runbooks/incidents/2026-08-12-prod-assignment-create-gateway-timeout.md.
        if created_aes_list:
            aes_ids_for_notify = [aes.id for aes in created_aes_list]
            if not _queue_assignment_notification_job(aes_ids_for_notify, False, "add_countries"):
                flash(
                    "The countries were added, but their notifications could not be queued. "
                    "No notifications were sent.",
                    "warning",
                )

        flash(f"Added {added_count} countries to assignment.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("Error adding countries.", "danger")
        current_app.logger.error(f"Error adding countries to assignment {assignment_id}: {e}", exc_info=True)

    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

@bp.route("/assignments/edit/<int:assignment_id>/remove_country/<int:country_id>", methods=["POST"])
@permission_required('admin.assignments.entities.manage')
def remove_country_from_assignment(assignment_id, country_id):
    aes = AssignmentEntityStatus.query.filter_by(
        assigned_form_id=assignment_id,
        entity_type=EntityType.country.value,
        entity_id=country_id
    ).first_or_404()
    if not _assignment_entity_in_actor_scope(aes):
        abort(404)
    if is_protected_for_removal(aes) and not _force_removal_requested(
        {"force": request.form.get("force") == "1"}
    ):
        flash(_removal_protected_message(1), "warning")
        return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

    try:
        country = Country.query.get(country_id)
        country_name = country.name if country else 'Country'
        counts = _delete_assignment_entity_status_with_children(aes)
        _audit_entity_removal(counts, removed=1)
        db.session.flush()
        flash(f"Removed {country_name} from assignment.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        current_app.logger.error(f"Error removing country {country_id} from assignment {assignment_id}: {e}", exc_info=True)

    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

# === Entity-Based Assignment Routes ===

@bp.route("/assignments/<int:assignment_id>/entities", methods=["GET"])
@permission_required_any(
    ASSIGNMENT_DETAILS_PERMISSION,
    ASSIGNMENT_ENTITIES_MANAGE_PERMISSION,
    ASSIGNMENT_ENTITY_STATUS_PERMISSION,
)
def get_assignment_entities(assignment_id):
    """Get all entities assigned to an assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)

    # Get all entity statuses for this assignment
    entity_statuses = AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment_id).all()

    entities_data = []
    pairs = [(aes.entity_type, aes.entity_id) for aes in entity_statuses]
    prefetched = EntityService.prefetch_entities(pairs, include_hierarchy=True)
    hierarchy_names = EntityService.batch_entity_names(
        pairs, include_hierarchy=True, prefetched=prefetched,
    )
    country_ids = [
        aes.entity_id for aes in entity_statuses if aes.entity_type == 'country'
    ]
    fds_by_country_id = {}
    if country_ids:
        countries = (
            Country.query.options(joinedload(Country.fds_member_user))
            .filter(Country.id.in_(country_ids))
            .all()
        )
        for country in countries:
            fds_user = country.fds_member_user
            fds_by_country_id[country.id] = {
                'fds_member_user_id': country.fds_member_user_id,
                'fds_member_name': fds_member_user_display_name(fds_user),
                'fds_member_email': (fds_user.email or '') if fds_user else '',
                'fds_member_active': bool(fds_user.active) if fds_user else True,
                'fds_member_profile_color': (
                    (fds_user.profile_color or '') if fds_user else ''
                ),
            }
    for aes in entity_statuses:
        entity = prefetched.get((aes.entity_type, aes.entity_id))
        if entity:
            fds_info = (
                fds_by_country_id.get(aes.entity_id, {})
                if aes.entity_type == 'country'
                else {}
            )
            entities_data.append({
                'status_id': aes.id,
                'entity_type': aes.entity_type,
                'entity_id': aes.entity_id,
                'entity_name': hierarchy_names.get((aes.entity_type, aes.entity_id), entity.name),
                'status': assignment_display_status(aes),
                'due_date': aes.due_date.strftime('%Y-%m-%d') if aes.due_date else None,
                'is_public_available': aes.is_public_available,
                'fds_member_user_id': fds_info.get('fds_member_user_id'),
                'fds_member_name': fds_info.get('fds_member_name', ''),
                'fds_member_email': fds_info.get('fds_member_email', ''),
                'fds_member_active': fds_info.get('fds_member_active', True),
                'fds_member_profile_color': fds_info.get('fds_member_profile_color', ''),
            })

    return json_ok(entities=entities_data)

@bp.route("/assignments/<int:assignment_id>/entities/add", methods=["POST"])
@permission_required('admin.assignments.entities.manage')
def add_entity_to_assignment(assignment_id):
    """Add an entity to an assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)

    data = get_json_safe()
    entity_type = data.get('entity_type')
    entity_id = data.get('entity_id')
    due_date = data.get('due_date')

    if not entity_type or not entity_id:
        return json_error('entity_type and entity_id are required', 400)
    if entity_type == EntityType.project.value and not assignment.is_project_cycle:
        return json_bad_request(
            str(_("Projects are reported through their project assignment, not added to a campaign."))
        )

    # Validate entity exists
    entity = EntityService.get_entity(entity_type, entity_id)
    if not entity:
        return json_error('Entity not found', 404)

    # Check if entity is already assigned
    existing = AssignmentEntityStatus.query.filter_by(
        assigned_form_id=assignment_id,
        entity_type=entity_type,
        entity_id=entity_id
    ).first()

    if existing:
        return json_error('Entity already assigned to this assignment', 409)

    # Create new assignment entity status
    try:
        due_date_obj = parse_due_date(due_date) if due_date else None
    except InvalidDueDateError:
        return json_bad_request('Invalid due date; expected YYYY-MM-DD.')

    new_aes = AssignmentEntityStatus(
        assigned_form_id=assignment_id,
        entity_type=entity_type,
        entity_id=entity_id,
        status='pending',
        due_date=due_date_obj
    )
    db.session.add(new_aes)
    try:
        db.session.flush()
    except IntegrityError:
        request_transaction_rollback()
        return json_error('Entity already assigned to this assignment', 409)

    # Send notification to focal points for all entity types, dispatched asynchronously
    # (after commit) for consistency with the other assignment-entity routes — see
    # docs/runbooks/incidents/2026-08-12-prod-assignment-create-gateway-timeout.md.
    notifications_queued = bool(_queue_assignment_notification_job([new_aes.id], False, "add_entity"))

    return json_ok(
        status_id=new_aes.id,
        entity_name=EntityService.get_entity_name(entity_type, entity_id, include_hierarchy=True),
        notifications_queued=notifications_queued,
    )

@bp.route("/assignments/<int:assignment_id>/entities/remove/<int:status_id>", methods=["DELETE"])
@permission_required('admin.assignments.entities.manage')
def remove_entity_from_assignment(assignment_id, status_id):
    """Remove an entity from an assignment."""
    aes = AssignmentEntityStatus.query.filter_by(id=status_id, assigned_form_id=assignment_id).first_or_404()
    assignment = AssignedForm.query.get_or_404(assignment_id)
    if aes.entity_type == EntityType.project.value and not assignment.is_project_cycle:
        return json_bad_request(
            str(_("This project is already on the campaign and is kept for its existing data. New project reporting is set up on the project assignment."))
        )

    if not _assignment_entity_in_actor_scope(aes):
        return json_not_found("Assignment entity not found")
    data = get_json_safe()
    forced = False
    if is_protected_for_removal(aes):
        if not _force_removal_requested(data):
            return json_error(_removal_protected_message(1), 409, requires_force=True)
        forced = True

    counts = _delete_assignment_entity_status_with_children(aes)
    _audit_entity_removal(counts, removed=1, forced=forced)
    db.session.flush()

    return json_ok(deleted_rows=counts)

@bp.route("/assignments/<int:assignment_id>/entities/<int:status_id>", methods=["PUT"])
@permission_required_any(ASSIGNMENT_ENTITY_STATUS_PERMISSION, ASSIGNMENT_ENTITIES_MANAGE_PERMISSION)
def update_entity_status(assignment_id, status_id):
    """Update the status of an entity assignment."""
    aes = AssignmentEntityStatus.query.filter_by(id=status_id, assigned_form_id=assignment_id).first_or_404()
    if not _assignment_entity_in_actor_scope(aes):
        return json_not_found("Assignment entity not found")

    data = get_json_safe()
    status = data.get('status')
    due_date = data.get('due_date')
    is_public_available = data.get('is_public_available')

    try:
        due_date_obj = parse_due_date(due_date) if due_date else None
    except InvalidDueDateError:
        return json_bad_request('Invalid due date; expected YYYY-MM-DD.')
    new_status = None
    if status:
        new_status = parse_status_strict(status)
        if new_status is None:
            return json_bad_request('Unknown status.')

    if new_status is not None:
        if not begin_aes_transition(aes, current_user).ok:
            return json_not_found('Assignment entity no longer exists')
        try:
            apply_entity_status_change(
                aes, new_status, current_user.id, actor=current_user, enforce=True
            )
        except StatusTransitionError as exc:
            mapped = exc if isinstance(exc, ClientInputError) else ClientInputError(
                next((a for a in exc.args if isinstance(a, str) and a), "This status change is not allowed.")
            )
            return json_error(client_error_message(mapped, context="entity_status_transition"), 409)

    if due_date_obj is not None:
        aes.due_date = due_date_obj

    if is_public_available is not None and _can_manage_assignment_entities():
        aes.is_public_available = is_public_available

    db.session.flush()

    return json_ok()


@bp.route("/assignments/<int:assignment_id>/entities/bulk-remove", methods=["POST"])
@permission_required('admin.assignments.entities.manage')
def bulk_remove_entities_from_assignment(assignment_id):
    """Remove multiple entities from an assignment by status IDs."""
    data = get_json_safe()
    status_ids = data.get('status_ids') or []
    if not status_ids or not isinstance(status_ids, list):
        return json_bad_request('status_ids array required')
    if len(status_ids) > MAX_BULK_ENTITY_IDS:
        return json_bad_request(f'Too many status_ids (maximum {MAX_BULK_ENTITY_IDS}).')
    AssignedForm.query.get_or_404(assignment_id)
    safe_ids = []
    for sid in status_ids:
        try:
            safe_ids.append(int(sid))
        except (ValueError, TypeError):
            continue
    removed = 0
    refused = 0
    out_of_scope = 0
    force = _force_removal_requested(data)
    totals: dict = {}
    if safe_ids:
        for aes in lock_aes_rows_for_update(safe_ids, assigned_form_id=assignment_id):
            if not _assignment_entity_in_actor_scope(aes):
                out_of_scope += 1
                continue
            if is_protected_for_removal(aes) and not force:
                refused += 1
                continue
            merge_counts(totals, _delete_assignment_entity_status_with_children(aes))
            removed += 1
    _audit_entity_removal(totals, removed=removed, refused=refused + out_of_scope, forced=force)
    db.session.flush()
    return json_ok(removed=removed, refused=refused, skipped_out_of_scope=out_of_scope)


@bp.route(
    "/assignments/<int:assignment_id>/entities/<int:aes_id>/status-notes",
    methods=["GET", "POST"],
)
@permission_required_any(
    ASSIGNMENT_DETAILS_PERMISSION,
    ASSIGNMENT_ENTITIES_MANAGE_PERMISSION,
    ASSIGNMENT_ENTITY_STATUS_PERMISSION,
)
def assignment_entity_status_notes(assignment_id, aes_id):
    """List or add notes linked to one entity's assignment status."""
    aes = AssignmentEntityStatus.query.get_or_404(aes_id)
    if aes.assigned_form_id != assignment_id or not _assignment_entity_in_actor_scope(aes):
        abort(404)
    if request.method == "GET":
        notes = list_status_notes(aes.id)
        return json_ok(
            notes=[serialize_status_note(note) for note in notes],
            status=assignment_status_value(aes.status),
        )
    if not _can_update_assignment_entity_status():
        return json_forbidden("You cannot add a note for this assignment.")
    data = get_json_safe()
    try:
        note = add_status_note(aes, data.get("body"), current_user.id)
    except StatusNoteError as exc:
        return json_bad_request(client_error_message(exc, context="assignment_status_note"))
    if note is None:
        return json_bad_request("Note is required.")
    db.session.flush()
    db.session.refresh(note)
    summary = note_summaries_by_aes([aes.id]).get(aes.id, {})
    return json_ok(note=serialize_status_note(note), summary=summary)


@bp.route("/assignments/<int:assignment_id>/entities/bulk-update-status", methods=["POST"])
@permission_required_any(ASSIGNMENT_ENTITY_STATUS_PERMISSION, ASSIGNMENT_ENTITIES_MANAGE_PERMISSION)
def bulk_update_entity_status(assignment_id):
    """Update the status (and optionally due_date) of multiple entity assignments."""
    data = get_json_safe()
    status_ids = data.get('status_ids') or []
    new_status = (data.get('status') or '').strip()
    due_date_str = data.get('due_date')
    if not status_ids or not isinstance(status_ids, list):
        return json_bad_request('status_ids array required')
    if not new_status:
        return json_bad_request('status required')
    try:
        status_note = normalize_status_note(data.get('note'))
    except StatusNoteError as exc:
        return json_bad_request(client_error_message(exc, context="bulk_status_note"))
    if len(status_ids) > MAX_BULK_ENTITY_IDS:
        return json_bad_request(f'Too many status_ids (maximum {MAX_BULK_ENTITY_IDS}).')
    normalized_status = parse_status_strict(new_status)
    if normalized_status is None:
        return json_bad_request('Unknown status.')
    try:
        due_date_obj = parse_due_date(due_date_str) if due_date_str else None
    except InvalidDueDateError:
        return json_bad_request('Invalid due date; expected YYYY-MM-DD.')
    assignment = AssignedForm.query.get_or_404(assignment_id)
    safe_ids = []
    for sid in status_ids:
        try:
            safe_ids.append(int(sid))
        except (ValueError, TypeError):
            continue
    updated = 0
    rejected = []
    audit_changes = []
    if safe_ids:
        _now = utcnow()
        rows = lock_aes_rows_for_update(safe_ids, assigned_form_id=assignment_id)
        entity_names = {}
        with suppress(Exception):
            entity_names = EntityService.batch_entity_names(
                [(aes.entity_type, aes.entity_id) for aes in rows],
                include_hierarchy=True,
            )
        for aes in rows:
            if not _assignment_entity_in_actor_scope(aes):
                continue
            audit_change = {
                'entity_type': aes.entity_type,
                'entity_id': aes.entity_id,
                'name': entity_names.get((aes.entity_type, aes.entity_id)),
                'status_before': aes.status,
                'status_after': normalized_status,
                'due_before': aes.due_date,
                'due_after': due_date_obj if due_date_obj is not None else aes.due_date,
            }
            try:
                apply_entity_status_change(
                    aes, normalized_status, current_user.id, now=_now,
                    actor=current_user, enforce=True,
                )
            except StatusTransitionError:
                rejected.append(aes.id)
                continue
            if due_date_obj is not None:
                aes.due_date = due_date_obj
            if status_note:
                add_status_note(aes, status_note, current_user.id)
            updated += 1
            audit_changes.append(audit_change)
    db.session.flush()
    with suppress(Exception):
        audit_details, audit_description = build_entity_status_update_audit(
            assignment,
            audit_changes,
            new_status=normalized_status,
            new_due_date=due_date_obj,
        )
        set_audit_details(**audit_details)
        set_audit_description(audit_description)
    if rejected:
        with suppress(Exception):
            set_audit_details(rejected_status_ids=rejected[:100], rejected_count=len(rejected))
    if rejected and not updated:
        return json_error(
            'The status change is not allowed for the selected entities.',
            409,
            rejected=len(rejected),
        )
    return json_ok(updated=updated, rejected=len(rejected))


@bp.route("/assignment_entity_status/edit/<int:aes_id>", methods=["POST"])
@permission_required_any(ASSIGNMENT_ENTITY_STATUS_PERMISSION, ASSIGNMENT_ENTITIES_MANAGE_PERMISSION)
def edit_assignment_entity_status(aes_id):
    aes = AssignmentEntityStatus.query.get_or_404(aes_id)
    if not _assignment_entity_in_actor_scope(aes):
        abort(404)
    form = AssignmentEntityStatusForm(request.form)

    if form.validate():
        try:
            if not begin_aes_transition(aes, current_user).ok:
                flash("This assignment entity no longer exists.", "warning")
                return redirect(url_for("assignment_management.manage_assignments"))
            apply_entity_status_change(
                aes, form.status.data, current_user.id, actor=current_user, enforce=True
            )
            aes.due_date = parse_due_date(form.due_date.data)
            add_status_note(aes, form.status_note.data, current_user.id)
            db.session.flush()
            flash(f"Status updated for {EntityService.get_entity_name(aes.entity_type, aes.entity_id)}.", "success")
        except StatusTransitionError as exc:
            request_transaction_rollback()
            mapped = exc if isinstance(exc, ClientInputError) else ClientInputError(
                next((a for a in exc.args if isinstance(a, str) and a), "This status change is not allowed.")
            )
            flash(client_error_message(mapped, context="edit_entity_status"), "danger")
        except StatusNoteError as exc:
            request_transaction_rollback()
            flash(client_error_message(exc, context="edit_entity_status_note"), "danger")
        except Exception as e:
            request_transaction_rollback()
            flash("Error updating status.", "danger")
            current_app.logger.error(f"Error updating assignment entity status {aes_id}: {e}", exc_info=True)
    else:
        for error in (*form.status.errors, *form.due_date.errors, *form.status_note.errors):
            flash(error, "danger")

    return redirect(url_for("assignment_management.edit_assignment", assignment_id=aes.assigned_form_id))

@bp.route("/assignments/delete/<int:assignment_id>", methods=["POST"])
@permission_required('admin.assignments.delete')
def delete_assignment(assignment_id):
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused

    try:
        # Delete related entity statuses and their children first
        aes_list = AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment_id).all()
        # Deleting the whole assignment is the explicit destructive action behind
        # ``admin.assignments.delete`` (the same permission that authorizes ``force`` on
        # entity removal), so protected statuses do not block it. Entities outside the
        # actor's scope do: they must not be destroyed by a scoped admin.
        if any(not _assignment_entity_in_actor_scope(aes) for aes in aes_list):
            flash("You cannot delete an assignment that includes entities outside your scope.", "danger")
            return redirect(url_for("assignment_management.manage_assignments"))
        totals: dict = {}
        protected = 0
        for aes in aes_list:
            if is_protected_for_removal(aes):
                protected += 1
            merge_counts(totals, _delete_assignment_entity_status_with_children(aes))
        _audit_entity_removal(totals, removed=len(aes_list), forced=bool(protected))
        db.session.delete(assignment)
        db.session.flush()
        flash(f"Assignment '{assignment.period_name}' deleted successfully.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        current_app.logger.error(f"Error deleting assignment {assignment_id}: {e}", exc_info=True)

    return redirect(url_for("assignment_management.manage_assignments"))

@bp.route("/assignments/<int:assignment_id>/toggle_active", methods=["POST"])
@permission_required('admin.assignments.edit')
def toggle_assignment_active(assignment_id):
    """Toggle assignment active state (deactivate / activate)."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused
    try:
        assignment.is_active = not assignment.is_active
        if assignment.is_active:
            assignment.activated_by_user_id = current_user.id
        else:
            assignment.deactivated_by_user_id = current_user.id
        db.session.flush()
        status = "activated" if assignment.is_active else "deactivated"
        flash(f"Assignment '{assignment.period_name}' {status}.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("Error toggling assignment.", "danger")
        current_app.logger.error(f"Error toggling assignment {assignment_id}: {e}", exc_info=True)
    return redirect(url_for("assignment_management.manage_assignments"))


@bp.route("/assignments/<int:assignment_id>/close", methods=["POST"])
@permission_required('admin.assignments.edit')
def close_assignment(assignment_id):
    """Close an assignment (e.g. after one year). Admins can reopen it later."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused
    try:
        assignment.is_closed = True
        AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment_id).update(
            {AssignmentEntityStatus.reopened_after_close: False},
            synchronize_session=False,
        )
        db.session.flush()
        flash(_("Assignment '%(name)s' has been closed.", name=assignment.period_name), "success")
    except Exception as e:
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        current_app.logger.error(f"Error closing assignment {assignment_id}: {e}", exc_info=True)
    return redirect(url_for("assignment_management.manage_assignments"))


@bp.route("/assignments/<int:assignment_id>/reopen_closed", methods=["POST"])
@permission_required('admin.assignments.edit')
def reopen_closed_assignment(assignment_id):
    """Reopen a closed assignment (admin only). Clears explicit close and expiry so it stays open."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused
    try:
        assignment.is_closed = False
        assignment.expiry_date = None  # Clear expiry so assignment stays open until a new expiry is set
        AssignmentEntityStatus.query.filter_by(assigned_form_id=assignment_id).update(
            {AssignmentEntityStatus.reopened_after_close: False},
            synchronize_session=False,
        )
        db.session.flush()
        flash(f"Assignment '{assignment.period_name}' has been reopened.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("Error reopening assignment.", "danger")
        current_app.logger.error(f"Error reopening closed assignment {assignment_id}: {e}", exc_info=True)
    return redirect(url_for("assignment_management.manage_assignments"))


@bp.route("/assignments/<int:assignment_id>/generate_public_url", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def generate_public_url(assignment_id):
    """Generate a public URL for an existing assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused

    try:
        if not assignment.has_public_url():
            assignment.generate_public_url()
            assignment.is_public_active = True
            db.session.flush()
            flash(f"Public URL generated for assignment '{assignment.period_name}'.", "success")
        else:
            flash(f"Assignment '{assignment.period_name}' already has a public URL.", "info")
    except Exception as e:
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        current_app.logger.error(f"Error generating public URL for assignment {assignment_id}: {e}", exc_info=True)

    next_url = get_safe_redirect_url(request.form.get('next'), 'assignment_management.manage_assignments')
    return redirect(next_url)

@bp.route("/assignments/<int:assignment_id>/toggle_public_access", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def toggle_public_access(assignment_id):
    """Toggle public access for an assignment's public URL."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    refused = _refuse_project_cycle_direct_edit(assignment)
    if refused is not None:
        return refused

    try:
        if assignment.has_public_url():
            assignment.toggle_public_access()
            db.session.flush()
            status = "activated" if assignment.is_public_active else "deactivated"
            flash(f"Public URL for assignment '{assignment.period_name}' {status}.", "success")
        else:
            flash(f"Assignment '{assignment.period_name}' does not have a public URL.", "warning")
    except Exception as e:
        request_transaction_rollback()
        flash("Error toggling public access.", "danger")
        current_app.logger.error(f"Error toggling public access for assignment {assignment_id}: {e}", exc_info=True)

    next_url = get_safe_redirect_url(request.form.get('next'), 'assignment_management.manage_assignments')
    return redirect(next_url)

@bp.route("/public-submissions", methods=["GET"])
@permission_required('admin.assignments.public_submissions.manage')
def list_public_submissions():
    """View all public submissions across all assignments."""
    # Public submissions with related data, paginated server-side (DB-5)
    page, per_page = _list_page_args()
    scoped_query = apply_assignment_access(
        PublicSubmission.query, current_user, PublicSubmission.assigned_form_id
    )
    submission_status_counts = _public_submission_status_counts(scoped_query)
    submissions_pagination = scoped_query.options(
        db.joinedload(PublicSubmission.assigned_form).joinedload(AssignedForm.template),
        db.joinedload(PublicSubmission.country)
    ).order_by(PublicSubmission.submitted_at.desc(), PublicSubmission.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    submissions = submissions_pagination.items

    # CSRF form for inline POST actions in the template (status updates, deletes)
    delete_form = DeleteForm()

    return render_template("admin/assignments/public_submissions.html",
                         assignment=None,  # No assignment for "all" view
                         submissions=submissions,
                         submissions_pagination=submissions_pagination,
                         submission_status_counts=submission_status_counts,
                         delete_form=delete_form,
                         title="All Public Submissions")

@bp.route("/assignments/<int:assignment_id>/view_public_submissions", methods=["GET"])
@permission_required('admin.assignments.public_submissions.manage')
def view_public_submissions(assignment_id):
    """View public submissions for an assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)

    if not assignment.has_public_url():
        flash(f"Assignment '{assignment.period_name}' does not have a public URL.", "warning")
        return redirect(url_for("assignment_management.manage_assignments"))

    # Public submissions for this assignment, paginated server-side (DB-5)
    page, per_page = _list_page_args()
    assignment_query = PublicSubmission.query.filter_by(assigned_form_id=assignment_id)
    submission_status_counts = _public_submission_status_counts(assignment_query)
    submissions_pagination = assignment_query.options(
        db.joinedload(PublicSubmission.country)
    ).order_by(PublicSubmission.submitted_at.desc(), PublicSubmission.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    submissions = submissions_pagination.items
    # CSRF form for inline POST actions in the template (status updates, deletes)
    delete_form = DeleteForm()

    return render_template("admin/assignments/public_submissions.html",
                         assignment=assignment,
                         submissions=submissions,
                         submissions_pagination=submissions_pagination,
                         submission_status_counts=submission_status_counts,
                         delete_form=delete_form,
                         title=f"Public Submissions: {assignment.period_name}")

@bp.route("/assignments/<int:assignment_id>/add_country_to_public/<int:country_id>", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def add_country_to_public(assignment_id, country_id):
    """Add a country to public reporting for an assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    country = Country.query.get_or_404(country_id)

    if not assignment.has_public_url():
        flash(f"Assignment '{assignment.period_name}' does not have a public URL.", "warning")
        return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

    try:
        aes = AssignmentEntityStatus.query.filter_by(
            assigned_form_id=assignment_id,
            entity_type=EntityType.country.value,
            entity_id=country_id
        ).first()
        if not aes:
            flash(f"Country '{country.name}' is not assigned to this assignment.", "warning")
            return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))
        aes.is_public_available = True
        db.session.flush()

        flash(f"Country '{country.name}' added to public reporting.", "success")
    except Exception as e:
        request_transaction_rollback()
        flash("An error occurred. Please try again.", "danger")
        current_app.logger.error(f"Error adding country {country_id} to public reporting for assignment {assignment_id}: {e}", exc_info=True)

    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

@bp.route("/assignments/<int:assignment_id>/remove_country_from_public/<int:country_id>", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def remove_country_from_public(assignment_id, country_id):
    """Remove a country from public reporting for an assignment."""
    assignment = AssignedForm.query.get_or_404(assignment_id)
    country = Country.query.get_or_404(country_id)

    if not assignment.has_public_url():
        flash(f"Assignment '{assignment.period_name}' does not have a public URL.", "warning")
        return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

    try:
        aes = AssignmentEntityStatus.query.filter_by(
            assigned_form_id=assignment_id,
            entity_type=EntityType.country.value,
            entity_id=country_id
        ).first()
        if aes:
            aes.is_public_available = False
            db.session.flush()
            flash(f"Country '{country.name}' removed from public reporting.", "success")
        else:
            flash(f"Country '{country.name}' is not assigned to this assignment.", "warning")
    except Exception as e:
        request_transaction_rollback()
        flash("Error removing country from public reporting.", "danger")
        current_app.logger.error(f"Error removing country {country_id} from public reporting for assignment {assignment_id}: {e}", exc_info=True)

    return redirect(url_for("assignment_management.edit_assignment", assignment_id=assignment_id))

@bp.route("/assignments/<int:assignment_id>/bulk-enable-public", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def bulk_enable_public_reporting(assignment_id):
    """Enable public reporting for multiple countries at once."""
    assignment = AssignedForm.query.get_or_404(assignment_id)

    if not assignment.has_public_url():
        return json_bad_request("Assignment does not have a public URL.", success=False)

    try:
        country_ids_str = request.form.get('country_ids', '')
        if not country_ids_str:
            return json_bad_request("No countries selected.", success=False)

        country_ids = [int(id.strip()) for id in country_ids_str.split(',') if id.strip()]
        enabled_count = 0

        if country_ids:
            for aes in AssignmentEntityStatus.query.filter(
                AssignmentEntityStatus.assigned_form_id == assignment_id,
                AssignmentEntityStatus.entity_type == EntityType.country.value,
                AssignmentEntityStatus.entity_id.in_(country_ids),
            ).all():
                if not aes.is_public_available:
                    aes.is_public_available = True
                    enabled_count += 1

        db.session.flush()

        return json_ok(
            message=f"Public reporting enabled for {enabled_count} countries.",
            enabled_count=enabled_count
        )

    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/assignments/<int:assignment_id>/entities/bulk-update-public", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def bulk_update_public_availability(assignment_id):
    """Enable or disable public reporting for selected entity statuses."""
    try:
        assignment = AssignedForm.query.get_or_404(assignment_id)
        if not assignment.has_public_url():
            return json_bad_request("Assignment does not have a public URL.")

        data = get_json_safe()
        status_ids = data.get('status_ids') or []
        enable = data.get('enable', True)

        if not status_ids or not isinstance(status_ids, list):
            return json_bad_request("status_ids array required")

        updated = 0
        for aes in AssignmentEntityStatus.query.filter(
            AssignmentEntityStatus.id.in_(status_ids),
            AssignmentEntityStatus.assigned_form_id == assignment_id
        ):
            if aes.is_public_available != enable:
                aes.is_public_available = enable
                updated += 1

        db.session.flush()
        action = "enabled" if enable else "disabled"
        return json_ok(updated=updated, message=f"Public reporting {action} for {updated} entit{'y' if updated == 1 else 'ies'}.")
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/assignments/<int:assignment_id>/entities/bulk-update-due-date", methods=["POST"])
@permission_required_any(ASSIGNMENT_ENTITY_STATUS_PERMISSION, ASSIGNMENT_ENTITIES_MANAGE_PERMISSION)
def bulk_update_due_date_selected(assignment_id):
    """Update the due_date of selected entity assignments."""
    try:
        AssignedForm.query.get_or_404(assignment_id)
        data = get_json_safe()
        status_ids = data.get('status_ids') or []
        due_date_str = data.get('due_date')

        if not status_ids or not isinstance(status_ids, list):
            return json_bad_request('status_ids array required')
        if not due_date_str:
            return json_bad_request('due_date required')

        if len(status_ids) > MAX_BULK_ENTITY_IDS:
            return json_bad_request(f'Too many status_ids (maximum {MAX_BULK_ENTITY_IDS}).')
        try:
            due_date_obj = parse_due_date(due_date_str)
        except InvalidDueDateError:
            return json_bad_request('Invalid date format')

        safe_ids = []
        for sid in status_ids:
            try:
                safe_ids.append(int(sid))
            except (ValueError, TypeError):
                continue
        updated = 0
        if safe_ids:
            for aes in lock_aes_rows_for_update(safe_ids, assigned_form_id=assignment_id):
                if not _assignment_entity_in_actor_scope(aes):
                    continue
                aes.due_date = due_date_obj
                updated += 1

        db.session.flush()
        return json_ok(updated=updated)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/public-submissions/<int:submission_id>/update-status", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def update_public_submission_status(submission_id):
    """Update the status of a public submission."""
    from app.utils.forms.form_authorization import (
        AUTH_OK,
        PUBLIC_SUBMISSION_ACTION_MANAGE,
        lock_public_submission,
        public_submission_access,
    )

    try:
        submission = lock_public_submission(submission_id)
        if submission is None or public_submission_access(
            submission, current_user, PUBLIC_SUBMISSION_ACTION_MANAGE
        ) != AUTH_OK:
            abort(404)
        new_status = request.form.get('status')

        if new_status not in ['pending', 'approved', 'rejected']:
            flash("Invalid status. Must be pending, approved, or rejected.", "danger")
            return redirect(url_for("assignment_management.list_public_submissions"))

        try:
            apply_review_decision(submission, new_status, current_user.id)
        except InvalidSubmissionTransition as exc:
            mapped = exc if isinstance(exc, ClientInputError) else ClientInputError(
                next((a for a in exc.args if isinstance(a, str) and a), "This status change is not allowed.")
            )
            flash(client_error_message(mapped, context="public_submission_review"), "warning")
            return redirect(url_for("assignment_management.list_public_submissions"))
        db.session.flush()

        flash(f"Submission status updated to {new_status}.", "success")
        return redirect(url_for("assignment_management.list_public_submissions"))

    except HTTPException:
        raise
    except Exception as e:
        request_transaction_rollback()
        current_app.logger.error(f"Error updating public submission status: {e}", exc_info=True)
        flash("Error updating submission status.", "danger")
        return redirect(url_for("assignment_management.list_public_submissions"))

@bp.route("/public-submissions/<int:submission_id>/delete", methods=["POST"])
@permission_required('admin.assignments.public_submissions.manage')
def delete_public_submission(submission_id):
    """Delete a public submission."""
    from app.utils.forms.form_authorization import (
        AUTH_OK,
        PUBLIC_SUBMISSION_ACTION_MANAGE,
        lock_public_submission,
        public_submission_access,
    )

    try:
        submission = lock_public_submission(submission_id)
        if submission is None or public_submission_access(
            submission, current_user, PUBLIC_SUBMISSION_ACTION_MANAGE
        ) != AUTH_OK:
            abort(404)

        # Children are removed explicitly; files are deleted only after the DB commit.
        counts = delete_public_submission_cascade(submission)
        with suppress(Exception):
            set_audit_details(deleted_rows=counts)
        db.session.flush()

        flash("Public submission deleted successfully.", "success")
        return redirect(url_for("assignment_management.list_public_submissions"))

    except HTTPException:
        raise
    except Exception as e:
        request_transaction_rollback()
        current_app.logger.error(f"Error deleting public submission: {e}", exc_info=True)
        flash("An error occurred. Please try again.", "danger")
        return redirect(url_for("assignment_management.list_public_submissions"))
