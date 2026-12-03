from contextlib import suppress

from flask import redirect, url_for, flash, session, current_app, request
from flask_login import login_required, current_user
from app.models import db, User, Country, CountryAccessRequest
from app.models.assignments import AssignmentEntityStatus
from app.models.core import UserEntityPermission
from app.models.enums import AssignmentEntityStatusValue, EntityType
from app.models.system import CountryAccessRequestStatus
from app.utils.common.constants import SELECTED_COUNTRY_ID_SESSION_KEY
from app.forms.assignments import ReopenAssignmentForm, ApproveAssignmentForm
from app.forms.auth_forms import RequestCountryAccessForm
from flask_babel import _
from app.utils.database.transactions import request_transaction_rollback
from app.services.assignments.workflow_service import apply_entity_status_change
from app.utils.forms.form_authorization import (
    TRANSITION_GONE,
    TRANSITION_STALE,
    begin_aes_transition,
)
from app.services.platform.app_settings_service import is_organization_email
from app.utils.audit.audit_context import set_audit_details

from app.routes.main import bp


def _record_country_access_request_audit(
    *,
    country_names,
    request_message,
    created_requests,
    skipped_already_pending,
    skipped_already_has_access,
    skipped_invalid,
):
    """Attach reviewer-facing country / comment details to the audit-trail row."""
    with suppress(Exception):
        fields = {}
        names = [n for n in (country_names or []) if n]
        if names:
            fields["countries"] = names
        comment = (request_message or "").strip()
        if comment:
            fields["comment"] = comment
        if created_requests:
            if all(r.status == CountryAccessRequestStatus.APPROVED for r in created_requests):
                fields["status"] = "Auto-approved"
            elif all(r.status == CountryAccessRequestStatus.PENDING for r in created_requests):
                fields["status"] = "Pending review"
            else:
                fields["status"] = "Submitted"
        if skipped_already_pending:
            fields["already_pending"] = list(skipped_already_pending)
        if skipped_already_has_access:
            fields["already_has_access"] = list(skipped_already_has_access)
        if skipped_invalid:
            fields["invalid_countries"] = list(skipped_invalid)
        if fields:
            set_audit_details(**fields)


def _back_after_status_change(assignment_entity_status):
    """Where to land after approving, reopening or returning a report.

    A project report goes back to the project page when the user has one (project manager, NSD team); everyone else,
    and every other kind of assignment, goes to the dashboard with the selected country as before.
    """
    try:
        from app.services.projects.dashboard_cards import project_overview_url

        url = project_overview_url(assignment_entity_status.assigned_form)
    except Exception:
        url = None
    # project_overview_url falls back to the plain dashboard; then keep the selected country as below
    if url and url != url_for("main.dashboard"):
        return redirect(url)
    selected_country_id = session.get(SELECTED_COUNTRY_ID_SESSION_KEY)
    if selected_country_id:
        return redirect(url_for("main.dashboard", country_id=selected_country_id))
    return redirect(url_for("main.dashboard"))


def _assignment_label(assignment_entity_status) -> str:
    """Name of a report for messages: the project and cycle for a project report, else the template name."""
    form = assignment_entity_status.assigned_form
    if form is not None and getattr(form, "project_id", None) and form.period_name:
        return form.period_name
    return form.template.name if form is not None and form.template else "Template Missing"


@bp.route("/select_country/<int:country_id>", methods=["POST"])
@login_required
def select_country(country_id):
    current_app.logger.warning("select_country route was called, but dashboard route handles POST. This route might be redundant.")
    return redirect(url_for("main.dashboard"))

def _reject_transition(transition, denied_message, *, endpoint="main.dashboard", **endpoint_values):
    """Flash why a locked re-validation refused a status transition and redirect."""
    if transition.changed or transition.reason in (TRANSITION_GONE, TRANSITION_STALE):
        flash(_("This assignment was changed by someone else. Review its current status and try again."), "warning")
    else:
        flash(denied_message, "danger")
    return redirect(url_for(endpoint, **endpoint_values))


# NEW: Route to handle reopening an assignment
@bp.route("/reopen_assignment/<int:aes_id>", methods=["POST"])
@login_required
def reopen_assignment(aes_id):
    """
    Reopens an assignment.  For submitted/validated statuses this rolls the
    status back to 'in_progress'.  For pending/in_progress assignments that
    are only blocked because the global round is closed, the status is left
    unchanged — only the closed-round exception flag is set.
    Uses AuthorizationService for granular RBAC checks.
    """
    from app.services.organization.authorization_service import AuthorizationService

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)

    # Check RBAC permission
    if not AuthorizationService.can_reopen_assignment(assignment_entity_status, current_user):
        flash("You do not have permission to reopen this assignment.", "danger")
        current_app.logger.warning(f"User {current_user.email} attempted to reopen assignment {aes_id} without sufficient permission.")
        return redirect(url_for("main.dashboard"))

    # Validate CSRF token
    form = ReopenAssignmentForm()
    if not form.validate_on_submit():
        flash("Invalid request. Please try again.", "danger")
        current_app.logger.warning(f"CSRF validation failed for reopen assignment {aes_id} for user {current_user.email}.")
        return redirect(url_for("main.dashboard"))

    if assignment_entity_status:
        try:
            transition = begin_aes_transition(
                assignment_entity_status,
                current_user,
                permission=AuthorizationService.can_reopen_assignment,
            )
            if not transition.ok:
                return _reject_transition(transition, "You do not have permission to reopen this assignment.")
            assigned_form = assignment_entity_status.assigned_form
            round_was_closed = bool(
                assigned_form
                and assigned_form.is_effectively_closed
                and not assignment_entity_status.reopened_after_close
            )
            # Only roll back to in_progress when the current status is one of
            # the terminal/submitted states.  Pending and in_progress assignments
            # that are blocked purely because the round is closed should keep
            # their existing status — the admin is lifting the restriction, not
            # undoing a submission.
            _submitted_statuses = {
                AssignmentEntityStatusValue.submitted,
                AssignmentEntityStatusValue.approved,
                AssignmentEntityStatusValue.requires_revision,
                AssignmentEntityStatusValue.sent_for_review,
                AssignmentEntityStatusValue.cancelled,
            }
            if assignment_entity_status.status in _submitted_statuses:
                apply_entity_status_change(
                    assignment_entity_status,
                    AssignmentEntityStatusValue.in_progress,
                    current_user.id,
                )
            if round_was_closed:
                assignment_entity_status.reopened_after_close = True
            from app.services.assignments.page_submission_service import (
                is_page_submission_enabled,
                reset_all_page_statuses,
            )
            if is_page_submission_enabled(assignment_entity_status):
                reset_all_page_statuses(assignment_entity_status.id, current_user.id)
            db.session.flush()

            # Send notification to focal points about reopening
            try:
                from app.services.notification.core import notify_assignment_reopened
                created = notify_assignment_reopened(assignment_entity_status)
            except Exception as e:
                current_app.logger.error(f"Error sending assignment reopened notification: {e}", exc_info=True)

            from app.utils.api.api_serialization import _country_for_aes
            aes_country = _country_for_aes(assignment_entity_status)
            entity_name = aes_country.name if aes_country else "N/A"
            template_name = (
                assignment_entity_status.assigned_form.template.name
                if assignment_entity_status.assigned_form
                and assignment_entity_status.assigned_form.template
                else "Template Missing"
            )
            if getattr(assignment_entity_status.assigned_form, 'project_id', None):
                flash(_("Report '%(name)s' has been reopened.", name=_assignment_label(assignment_entity_status)), "success")
            elif round_was_closed:
                flash(
                    _(
                        "Assignment '%(template)s' has been reopened for %(entity)s only.",
                        template=template_name,
                        entity=entity_name,
                    ),
                    "success",
                )
            else:
                flash(
                    _("Assignment '%(template)s' for %(entity)s has been reopened.", template=template_name, entity=entity_name),
                    "success",
                )
        except Exception as e:
            request_transaction_rollback()
            flash("Error reopening assignment.", "danger")
            current_app.logger.error(f"Error during DB commit for reopening assignment {aes_id}: {e}", exc_info=True)
    else:
        flash("Assignment not found.", "danger")
        current_app.logger.warning(f"Admin {current_user.email} attempted to reopen non-existent assignment {aes_id}.")

    return _back_after_status_change(assignment_entity_status)

@bp.route("/reopen_assignment_page/<int:aes_id>/<int:page_id>", methods=["POST"])
@login_required
def reopen_assignment_page(aes_id, page_id):
    """Reopen a single submitted page without unlocking the other pages."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.assignments.page_submission_service import (
        is_page_submission_enabled,
        reset_page_status,
    )

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)
    if not AuthorizationService.can_reopen_assignment_page(assignment_entity_status, current_user):
        flash(_("You do not have permission to reopen this assignment."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    form = ReopenAssignmentForm()
    if not form.validate_on_submit():
        flash(_("Invalid request. Please try again."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    if not is_page_submission_enabled(assignment_entity_status):
        flash(_("Per-page submission is not enabled for this assignment."), "warning")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    try:
        transition = begin_aes_transition(
            assignment_entity_status,
            current_user,
            permission=AuthorizationService.can_reopen_assignment_page,
        )
        if not transition.ok:
            return _reject_transition(
                transition,
                _("You do not have permission to reopen this assignment."),
                endpoint="assignments.view_assignment",
                aes_id=aes_id,
            )
        row = reset_page_status(aes_id, page_id, current_user.id)
        if row is None:
            flash(_("That page has not been submitted."), "warning")
            return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

        _submitted_statuses = {
            AssignmentEntityStatusValue.submitted,
            AssignmentEntityStatusValue.approved,
            AssignmentEntityStatusValue.requires_revision,
            AssignmentEntityStatusValue.sent_for_review,
            AssignmentEntityStatusValue.cancelled,
        }
        if assignment_entity_status.status in _submitted_statuses:
            apply_entity_status_change(
                assignment_entity_status,
                AssignmentEntityStatusValue.in_progress,
                current_user.id,
                sync_scoped=False,
            )
        db.session.flush()
        try:
            from app.services.notification.core import notify_assignment_reopened
            notify_assignment_reopened(assignment_entity_status)
        except Exception as e:
            current_app.logger.error(
                "Error sending assignment reopened notification: %s", e, exc_info=True
            )
        flash(_("Page reopened. Other submitted pages remain locked."), "success")
    except Exception as e:
        request_transaction_rollback()
        flash(_("Error reopening page."), "danger")
        current_app.logger.error(
            "Error reopening page %s on assignment %s: %s", page_id, aes_id, e, exc_info=True
        )
    return redirect(url_for("assignments.view_assignment", aes_id=aes_id))


@bp.route("/return_assignment_page/<int:aes_id>/<int:page_id>", methods=["POST"])
@login_required
def return_assignment_page_for_revision(aes_id, page_id):
    """Return a single submitted page for revision without unlocking the others."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.assignments.page_submission_service import (
        is_page_submission_enabled,
        mark_page_requires_revision,
    )

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)
    if not AuthorizationService.can_return_assignment_page(assignment_entity_status, current_user):
        flash(_("You do not have permission to return this page for revision."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    form = ReopenAssignmentForm()
    if not form.validate_on_submit():
        flash(_("Invalid request. Please try again."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    if not is_page_submission_enabled(assignment_entity_status):
        flash(_("Per-page submission is not enabled for this assignment."), "warning")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    try:
        transition = begin_aes_transition(
            assignment_entity_status,
            current_user,
            permission=AuthorizationService.can_return_assignment_page,
        )
        if not transition.ok:
            return _reject_transition(
                transition,
                _("You do not have permission to return this page for revision."),
                endpoint="assignments.view_assignment",
                aes_id=aes_id,
            )
        row = mark_page_requires_revision(aes_id, page_id, current_user.id)
        if row is None:
            flash(_("That page cannot be returned for revision."), "warning")
            return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

        if assignment_entity_status.status == AssignmentEntityStatusValue.sent_for_review:
            apply_entity_status_change(
                assignment_entity_status,
                AssignmentEntityStatusValue.requires_revision,
                current_user.id,
                sync_scoped=False,
            )
        db.session.flush()
        try:
            from app.services.notification.core import notify_assignment_returned_for_revision
            notify_assignment_returned_for_revision(assignment_entity_status)
        except Exception as e:
            current_app.logger.error(
                "Error sending assignment returned for revision notification: %s", e, exc_info=True
            )
        flash(_("Page returned for revision. Other submitted pages remain locked."), "success")
    except Exception as e:
        request_transaction_rollback()
        flash(_("Error returning page for revision."), "danger")
        current_app.logger.error(
            "Error returning page %s on assignment %s: %s", page_id, aes_id, e, exc_info=True
        )
    return redirect(url_for("assignments.view_assignment", aes_id=aes_id))


@bp.route("/approve_assignment_page/<int:aes_id>/<int:page_id>", methods=["POST"])
@login_required
def approve_assignment_page(aes_id, page_id):
    """Validate one submitted page. The assignment is approved only when every page is."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.assignments.page_submission_service import (
        all_participating_pages_approved,
        is_page_submission_enabled,
        load_published_sections,
        mark_page_approved,
    )

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)
    if not AuthorizationService.can_approve_assignment_page(assignment_entity_status, current_user):
        flash(_("You do not have permission to validate this page."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    form = ApproveAssignmentForm()
    if not form.validate_on_submit():
        flash(_("Invalid request. Please try again."), "danger")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    if not is_page_submission_enabled(assignment_entity_status):
        flash(_("Per-page submission is not enabled for this assignment."), "warning")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    current_status = assignment_entity_status.status
    if hasattr(current_status, "value"):
        current_status = current_status.value
    if current_status == AssignmentEntityStatusValue.cancelled.value:
        flash(_("This assignment is cancelled and cannot be validated."), "warning")
        return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

    try:
        transition = begin_aes_transition(
            assignment_entity_status,
            current_user,
            permission=AuthorizationService.can_approve_assignment_page,
        )
        if not transition.ok:
            return _reject_transition(
                transition,
                _("You do not have permission to validate this page."),
                endpoint="assignments.view_assignment",
                aes_id=aes_id,
            )
        row = mark_page_approved(aes_id, page_id, current_user.id)
        if row is None:
            flash(_("That page has not been submitted."), "warning")
            return redirect(url_for("assignments.view_assignment", aes_id=aes_id))

        sections = load_published_sections(assignment_entity_status.assigned_form)
        assignment_approved = False
        rolled_status = assignment_entity_status.status
        if hasattr(rolled_status, "value"):
            rolled_status = rolled_status.value
        if all_participating_pages_approved(assignment_entity_status, sections):
            if rolled_status != AssignmentEntityStatusValue.approved.value:
                apply_entity_status_change(
                    assignment_entity_status,
                    AssignmentEntityStatusValue.approved,
                    current_user.id,
                    sync_scoped=False,
                )
                assignment_approved = True
        db.session.flush()
        if assignment_approved:
            try:
                from app.services.notification.core import notify_assignment_approved
                notify_assignment_approved(assignment_entity_status)
            except Exception as e:
                current_app.logger.error(
                    "Error sending assignment approved notification: %s", e, exc_info=True
                )
            flash(_("All pages are validated. The assignment has been approved."), "success")
        else:
            flash(_("Page validated. Other pages stay as they are."), "success")
    except Exception as e:
        request_transaction_rollback()
        flash(_("Error validating page."), "danger")
        current_app.logger.error(
            "Error validating page %s on assignment %s: %s", page_id, aes_id, e, exc_info=True
        )
    return redirect(url_for("assignments.view_assignment", aes_id=aes_id))


# NEW: Route to handle approving an assignment
@bp.route("/approve_assignment/<int:aes_id>", methods=["POST"])
@login_required
def approve_assignment(aes_id):
    """
    Approves an assignment by changing its status to 'approved'.
    Uses AuthorizationService for granular RBAC checks.
    """
    from app.services.organization.authorization_service import AuthorizationService

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)

    # Check RBAC permission
    if not AuthorizationService.can_approve_assignment(assignment_entity_status, current_user):
        flash("You do not have permission to approve this assignment.", "danger")
        current_app.logger.warning(f"User {current_user.email} attempted to approve assignment {aes_id} without sufficient permission.")
        return redirect(url_for("main.dashboard"))

    # Validate CSRF token
    form = ApproveAssignmentForm()
    if not form.validate_on_submit():
        flash("Invalid request. Please try again.", "danger")
        current_app.logger.warning(f"CSRF validation failed for approve assignment {aes_id} for user {current_user.email}.")
        return redirect(url_for("main.dashboard"))

    if assignment_entity_status:
        try:
            transition = begin_aes_transition(
                assignment_entity_status,
                current_user,
                permission=AuthorizationService.can_approve_assignment,
                allowed_from={AssignmentEntityStatusValue.submitted},
            )
            if not transition.ok:
                return _reject_transition(transition, "You do not have permission to approve this assignment.")
            apply_entity_status_change(
                assignment_entity_status,
                AssignmentEntityStatusValue.approved,
                current_user.id,
            )
            db.session.flush()

            # Send notification to focal points about approval
            try:
                from app.services.notification.core import notify_assignment_approved
                notify_assignment_approved(assignment_entity_status)
            except Exception as e:
                current_app.logger.error(f"Error sending assignment approved notification: {e}", exc_info=True)

            from app.utils.api.api_serialization import _country_for_aes
            _approved_country = _country_for_aes(assignment_entity_status)
            if getattr(assignment_entity_status.assigned_form, 'project_id', None):
                flash(_("Report '%(name)s' has been approved.", name=_assignment_label(assignment_entity_status)), "success")
            else:
                flash(f"Assignment '{assignment_entity_status.assigned_form.template.name if assignment_entity_status.assigned_form.template else 'Template Missing'}' for {_approved_country.name if _approved_country else 'N/A'} has been approved.", "success")
            current_app.logger.info(f"AssignmentEntityStatus ID {aes_id} status changed to 'approved' by admin {current_user.email}.")
        except Exception as e:
            request_transaction_rollback()
            flash("An error occurred. Please try again.", "danger")
            current_app.logger.error(f"Error during DB commit for approving assignment {aes_id}: {e}", exc_info=True)
    else:
        flash("Assignment not found.", "danger")
        current_app.logger.warning(f"Admin {current_user.email} attempted to approve non-existent assignment {aes_id}.")

    return _back_after_status_change(assignment_entity_status)


@bp.route("/return_assignment_for_revision/<int:aes_id>", methods=["POST"])
@login_required
def return_assignment_for_revision(aes_id):
    """Delegation returns a sent-for-review assignment to NS focal points for changes."""
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.notification.core import notify_assignment_returned_for_revision

    assignment_entity_status = AssignmentEntityStatus.query.get_or_404(aes_id)

    if not AuthorizationService.can_return_for_revision(assignment_entity_status, current_user):
        flash(_("You do not have permission to return this assignment for revision."), "danger")
        return redirect(url_for("main.dashboard"))

    form = ReopenAssignmentForm()
    if not form.validate_on_submit():
        flash(_("Invalid request. Please try again."), "danger")
        return redirect(url_for("main.dashboard"))

    try:
        transition = begin_aes_transition(
            assignment_entity_status,
            current_user,
            permission=AuthorizationService.can_return_for_revision,
            allowed_from={AssignmentEntityStatusValue.sent_for_review},
        )
        if not transition.ok:
            return _reject_transition(
                transition, _("You do not have permission to return this assignment for revision.")
            )
        apply_entity_status_change(
            assignment_entity_status,
            AssignmentEntityStatusValue.requires_revision,
            current_user.id,
        )
        db.session.flush()
        try:
            notify_assignment_returned_for_revision(assignment_entity_status)
        except Exception as e:
            current_app.logger.error(
                "Error sending assignment returned for revision notification: %s", e, exc_info=True
            )
        flash(_("Assignment returned to the National Society for changes."), "success")
    except Exception as e:
        request_transaction_rollback()
        flash(_("Error returning assignment for revision."), "danger")
        current_app.logger.error(
            "Error returning assignment %s for revision: %s", aes_id, e, exc_info=True
        )

    return _back_after_status_change(assignment_entity_status)


@bp.route("/request_country_access", methods=["POST"])
@login_required
def request_country_access():
    """Handle country access request submission from dashboard. Supports multiple countries."""
    form = RequestCountryAccessForm()
    can_request_multiple_countries = is_organization_email(getattr(current_user, "email", ""))
    return_to = request.form.get('return_to', '').strip()
    redirect_endpoint = 'auth.account_settings' if return_to == 'account_settings' else 'main.dashboard'

    if form.validate_on_submit():
        try:
            # Persist job title with the request (same field collected by the
            # post-login profile modal; skipped there until the user has access).
            title = (form.title.data or '').strip()
            if title:
                current_user.title = title
                session.pop('prompt_profile_completion', None)

            requested_country_ids = form.requested_country_id.data
            if requested_country_ids and len(requested_country_ids) > 0:
                # Ensure we have a list
                if not isinstance(requested_country_ids, list):
                    requested_country_ids = [requested_country_ids]

                if not can_request_multiple_countries and len(requested_country_ids) > 1:
                    flash(
                        _(
                            'Only users with an organization email can request access to multiple countries at once. Please select a single country.'
                        ),
                        'warning'
                    )
                    return redirect(url_for(redirect_endpoint))

                # Non-org users can only ever have one "counting" request
                if not can_request_multiple_countries:
                    existing_requests = CountryAccessRequest.query.filter(
                        CountryAccessRequest.user_id == current_user.id
                    ).filter(
                        (CountryAccessRequest.status == CountryAccessRequestStatus.PENDING) |
                        (CountryAccessRequest.status == CountryAccessRequestStatus.APPROVED)
                    ).all()
                    has_counting_request = False
                    for req in existing_requests:
                        if req.status == CountryAccessRequestStatus.PENDING:
                            has_counting_request = True
                            break
                        if req.status == CountryAccessRequestStatus.APPROVED and req.country_id:
                            if current_user.has_entity_access(EntityType.country.value, req.country_id):
                                has_counting_request = True
                                break
                    if has_counting_request:
                        flash(
                            _('You can only request access to one country in total. You have already submitted a request.'),
                            'warning'
                        )
                        return redirect(url_for(redirect_endpoint))

                created_requests = []
                created_country_names = []
                skipped_already_pending = []
                skipped_already_has_access = []
                skipped_invalid = []

                from app.services.notification.audience import collect_entity_admin_audience_recipient_ids
                from app.models.enums import NotificationType

                user_name = current_user.name or current_user.email

                # Process each country
                for country_id in requested_country_ids:
                    try:
                        country_id_int = int(country_id)

                        # Check if user already has a pending request for this country
                        existing_request = CountryAccessRequest.query.filter_by(
                            user_id=current_user.id,
                            country_id=country_id_int,
                            status=CountryAccessRequestStatus.PENDING
                        ).first()

                        if existing_request:
                            country = Country.query.get(country_id_int)
                            country_name = country.name if country else f'Country ID {country_id_int}'
                            skipped_already_pending.append(country_name)
                            continue

                        # Check if user already has access to this country
                        country = Country.query.get(country_id_int)
                        if not country:
                            skipped_invalid.append(f'ID {country_id_int}')
                            continue

                        user_permissions = UserEntityPermission.query.filter_by(
                            user_id=current_user.id,
                            entity_type='country',
                            entity_id=country.id
                        ).first()

                        if user_permissions:
                            skipped_already_has_access.append(country.name)
                            continue

                        # Check auto-approve setting
                        from app.services.platform.app_settings_service import get_auto_approve_access_requests
                        auto_approve = get_auto_approve_access_requests()

                        access_request = CountryAccessRequest(
                            user_id=current_user.id,
                            country_id=country_id_int,
                            request_message=form.request_message.data or None,
                            status=CountryAccessRequestStatus.PENDING
                        )
                        db.session.add(access_request)
                        db.session.flush()

                        if auto_approve:
                            current_user.add_entity_permission(entity_type='country', entity_id=country.id)
                            access_request.status = CountryAccessRequestStatus.APPROVED
                            access_request.processed_at = db.func.now()
                            access_request.admin_notes = 'Auto-approved'
                            db.session.flush()
                            try:
                                from app.services.notification.core import notify_user_added_to_country
                                notify_user_added_to_country(current_user.id, country.id)
                            except Exception as e:
                                current_app.logger.debug("notify_user_added_to_country failed: %s", e)

                        created_requests.append(access_request)
                        created_country_names.append(country.name)

                        admin_user_ids = collect_entity_admin_audience_recipient_ids(
                            NotificationType.access_request_received,
                            'country',
                            country_id_int,
                            exclude_user_ids=[current_user.id],
                        )

                        # Notify org admins / system managers covering this country (per notification audience settings)
                        if admin_user_ids and not auto_approve:
                            from app.services.notification.core import create_notification

                            try:
                                country_name = country.name if country else 'Unknown Country'

                                notifications = create_notification(
                                    user_ids=admin_user_ids,
                                    notification_type=NotificationType.access_request_received,
                                    title_key='notification.access_request_received.title',
                                    title_params=None,
                                    message_key='notification.access_request_received.message',
                                    message_params={
                                        'user_name': user_name,
                                        'country_name': country_name
                                    },
                                    entity_type='country',
                                    entity_id=country_id_int,
                                    related_object_type='country_access_request',
                                    related_object_id=access_request.id,
                                    related_url=url_for('user_management.access_requests'),
                                    priority='normal',
                                    icon='fas fa-user-plus'
                                )

                                if notifications:
                                    current_app.logger.info(
                                        f"Created {len(notifications)} notifications for admins about access request "
                                        f"from {current_user.email} for country {country_name}"
                                    )
                            except Exception as e:
                                current_app.logger.error(
                                    f"Error creating notifications for access request: {e}",
                                    exc_info=True
                                )
                    except (ValueError, TypeError) as e:
                        current_app.logger.warning(f"Invalid country ID in request: {country_id}, error: {e}")
                        skipped_invalid.append(str(country_id))
                        continue

                db.session.flush()

                # Provide user feedback
                if created_requests:
                    all_auto = all(r.status == CountryAccessRequestStatus.APPROVED for r in created_requests)
                    if all_auto:
                        if len(created_requests) == 1:
                            flash(_('Your country access request has been approved. You now have access.'), 'success')
                        else:
                            flash(_('Your access requests for %(count)d countries have been approved.', count=len(created_requests)), 'success')
                    elif len(created_requests) == 1:
                        flash(_('Your country access request has been submitted. An admin will review it shortly.'), 'success')
                    else:
                        flash(_('Your access requests for %(count)d countries have been submitted. An admin will review them shortly.', count=len(created_requests)), 'success')

                    current_app.logger.info(
                        f"User {current_user.email} requested access to {len(created_requests)} countries: "
                        f"{[r.country_id for r in created_requests]}"
                    )

                    pending_confirmation_ids = [
                        req.id
                        for req in created_requests
                        if req.status == CountryAccessRequestStatus.PENDING and req.id
                    ]
                    if pending_confirmation_ids:
                        try:
                            from app.services.email.access_request_confirmation import (
                                queue_access_request_confirmation_email,
                            )
                            if queue_access_request_confirmation_email(
                                current_user.id,
                                pending_confirmation_ids,
                            ):
                                flash(
                                    _(
                                        "A confirmation email will be sent to %(email)s.",
                                        email=current_user.email,
                                    ),
                                    "info",
                                )
                        except Exception:
                            current_app.logger.exception(
                                "Failed to queue country access request confirmation email for %s",
                                current_user.email,
                            )
                    else:
                        current_app.logger.info(
                            "Country access request confirmation email not sent to %s: "
                            "%d request(s) auto-approved",
                            current_user.email,
                            len(created_requests),
                        )

                # Inform about skipped countries
                if skipped_already_pending:
                    if len(skipped_already_pending) == 1:
                        flash(_('You already have a pending request for: %(country)s', country=skipped_already_pending[0]), 'info')
                    else:
                        flash(_('You already have pending requests for: %(countries)s', countries=', '.join(skipped_already_pending)), 'info')

                if skipped_already_has_access:
                    if len(skipped_already_has_access) == 1:
                        flash(_('You already have access to: %(country)s', country=skipped_already_has_access[0]), 'info')
                    else:
                        flash(_('You already have access to: %(countries)s', countries=', '.join(skipped_already_has_access)), 'info')

                if skipped_invalid:
                    flash(_('Some countries could not be processed. Please try again.'), 'warning')

                # If no requests were created and nothing was skipped, show error
                if not created_requests and not skipped_already_pending and not skipped_already_has_access:
                    flash(_('No valid countries were selected. Please try again.'), 'warning')

                _record_country_access_request_audit(
                    country_names=created_country_names,
                    request_message=form.request_message.data,
                    created_requests=created_requests,
                    skipped_already_pending=skipped_already_pending,
                    skipped_already_has_access=skipped_already_has_access,
                    skipped_invalid=skipped_invalid,
                )
            else:
                flash(_('Please select at least one country.'), 'danger')
        except Exception as e:
            request_transaction_rollback()
            flash(_('Could not submit request. Please try again.'), 'danger')
            current_app.logger.error(f"Error creating country access request: {e}", exc_info=True)
    else:
        # Form validation errors
        for field, errors in form.errors.items():
            for error in errors:
                flash(f"{getattr(form, field).label.text}: {error}", 'danger')

    return redirect(url_for(redirect_endpoint))
