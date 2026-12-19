"""Create a campaign assignment from a stored or request payload.

Immediate create, scheduled fire, and Create now all go through this module so
entities, access, public URL, reporting period, and notification jobs stay the
same regardless of when the assignment is written.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from flask import current_app
from flask_babel import _
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import AssignedForm, AssignmentEntityStatus, Country, FormTemplate, User
from app.models.assignments import (
    SUBMISSION_REVIEW_RECIPIENT_FDS,
    SUBMISSION_REVIEW_RECIPIENT_MODES,
    SUBMISSION_REVIEW_RECIPIENT_SPECIFIC,
)
from app.models.enums import EntityType
from app.services.assignments.access_service import set_assignment_allowed_roles
from app.services.assignments.review_recipients import _parse_submission_review_recipient_user_ids
from app.services.forms.reporting_period_service import (
    ensure_reporting_period_for_label,
    sync_assigned_form_reporting_period,
)
from app.services.imports.assignment_excel_access import sync_assignment_custom_excel_flags
from app.services.organization.entity_service import EntityService


class CampaignAssignmentCreateError(Exception):
    """Raised when a campaign assignment cannot be created from a payload."""

    def __init__(self, message: str, *, code: str = "create_failed"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class CampaignAssignmentCreateResult:
    assignment: AssignedForm
    created_aes_list: List[AssignmentEntityStatus] = field(default_factory=list)
    entity_counts: Dict[str, int] = field(default_factory=dict)
    notification_job_id: Optional[str] = None
    send_notifications: bool = False
    notification_queue_failed: bool = False
    missing_data_owner: bool = False


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _as_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _as_int_list(values: Any) -> List[int]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        values = [values]
    result = []
    seen = set()
    for item in values:
        parsed = _as_int(item)
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        result.append(parsed)
    return result


def _admin_capable_users_by_id(user_ids: Iterable[int]) -> Dict[int, User]:
    ids = [int(uid) for uid in user_ids if uid]
    if not ids:
        return {}
    from sqlalchemy import distinct
    from app.models.rbac import RbacPermission, RbacRole, RbacRolePermission, RbacUserRole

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
    users = (
        User.query.filter(User.active.is_(True), User.id.in_(ids), User.id.in_(admin_user_ids))
        .all()
    )
    return {user.id: user for user in users}


def apply_submission_review_recipients(assignment: AssignedForm, payload: dict) -> None:
    mode = payload.get("submission_review_recipient_mode") or SUBMISSION_REVIEW_RECIPIENT_FDS
    if mode not in SUBMISSION_REVIEW_RECIPIENT_MODES:
        mode = SUBMISSION_REVIEW_RECIPIENT_FDS
    assignment.submission_review_recipient_mode = mode
    if mode == SUBMISSION_REVIEW_RECIPIENT_SPECIFIC:
        raw_ids = payload.get("submission_review_recipient_user_ids")
        if isinstance(raw_ids, (list, tuple)):
            user_ids = _as_int_list(raw_ids)
        else:
            user_ids = _parse_submission_review_recipient_user_ids(raw_ids)
        users_by_id = _admin_capable_users_by_id(user_ids)
        assignment.submission_review_recipient_users = [
            users_by_id[uid] for uid in user_ids if uid in users_by_id
        ]
    else:
        assignment.submission_review_recipient_users = []


def find_existing_assignment(template_id: int, period_name: str) -> Optional[AssignedForm]:
    period_name = (period_name or "").strip()
    if not template_id or not period_name:
        return None
    return AssignedForm.query.filter_by(template_id=template_id, period_name=period_name).first()


def queue_assignment_notification_job(aes_ids, notify_admins, actor_user_id, source):
    """Write the tracked notify-created job rows. Callers start the worker after commit."""
    from app.services.notification.assignment_notification_jobs import (
        create_assignment_notification_job,
    )

    aes_ids = [aid for aid in (aes_ids or []) if aid]
    if not aes_ids:
        return None
    return create_assignment_notification_job(
        aes_ids, notify_admins, actor_user_id, source=source
    )


def create_campaign_assignment(
    payload: dict,
    *,
    actor_user_id: Optional[int],
    notification_source: str = "create",
    apply_access: bool = True,
) -> CampaignAssignmentCreateResult:
    """Persist a campaign assignment and its entity rows from *payload*.

    Does not commit. Callers own the transaction. Notification jobs are written
    in the same transaction and started after commit.
    """
    payload = dict(payload or {})
    template_id = _as_int(payload.get("template_id"))
    period_name = (payload.get("period_name") or "").strip()
    selected_template = FormTemplate.query.get(template_id) if template_id else None
    if not selected_template or not selected_template.published_version_id:
        raise CampaignAssignmentCreateError(
            _("Cannot create assignment: selected template has no published version."),
            code="unpublished_template",
        )
    if not period_name:
        raise CampaignAssignmentCreateError(
            _("Reporting period is required."),
            code="missing_period",
        )

    existing = find_existing_assignment(template_id, period_name)
    confirm_duplicate = _as_bool(payload.get("confirm_duplicate"))
    if existing and not confirm_duplicate:
        raise CampaignAssignmentCreateError(
            _(
                "An assignment already exists for this template and period (ID %(id)s). "
                "Confirm to create a duplicate, or edit/reactivate the existing one instead.",
                id=existing.id,
            ),
            code="duplicate",
        )

    custom_name_value = (payload.get("custom_name") or "").strip() or None
    translations = payload.get("custom_name_translations") or None
    if isinstance(translations, dict):
        translations = {
            str(key): str(value).strip()
            for key, value in translations.items()
            if str(value or "").strip()
        } or None
    else:
        translations = None

    new_assignment = AssignedForm(
        template_id=template_id,
        period_name=period_name,
        custom_name=custom_name_value,
        custom_name_translations=translations,
        expiry_date=_as_date(payload.get("expiry_date")),
        data_owner_id=_as_int(payload.get("data_owner_id")),
        requires_delegation_review=_as_bool(payload.get("requires_delegation_review")),
        enable_page_submission=_as_bool(payload.get("enable_page_submission")),
        enable_offline_download=_as_bool(payload.get("enable_offline_download")),
        enable_export_excel=_as_bool(payload.get("enable_export_excel")),
        enable_import_excel=_as_bool(payload.get("enable_import_excel")),
        enable_export_pdf=_as_bool(payload.get("enable_export_pdf")),
        email_attach_pdf=_as_bool(payload.get("email_attach_pdf")),
        email_attach_excel=_as_bool(payload.get("email_attach_excel")),
        activated_by_user_id=actor_user_id,
    )
    apply_submission_review_recipients(new_assignment, payload)
    sync_assignment_custom_excel_flags(new_assignment)
    ensure_reporting_period_for_label(period_name)
    sync_assigned_form_reporting_period(new_assignment)

    if _as_bool(payload.get("generate_public_url")):
        new_assignment.generate_public_url()
        new_assignment.is_public_active = _as_bool(payload.get("public_url_active"))

    db.session.add(new_assignment)
    try:
        db.session.flush()
    except IntegrityError as exc:
        raise CampaignAssignmentCreateError(
            _("An assignment already exists for this template and period."),
            code="duplicate",
        ) from exc

    if apply_access and _as_bool(payload.get("allowed_roles_submitted")):
        set_assignment_allowed_roles(new_assignment, _as_int_list(payload.get("allowed_role_ids")))

    created_aes_list: List[AssignmentEntityStatus] = []
    entity_counts: Dict[str, int] = defaultdict(int)
    due_date = _as_date(payload.get("due_date"))

    selected_country_ids = _as_int_list(payload.get("country_ids") or payload.get("countries"))
    if selected_country_ids:
        valid_country_ids = {
            c.id for c in Country.query.filter(Country.id.in_(selected_country_ids)).all()
        }
        for country_id in selected_country_ids:
            if country_id not in valid_country_ids:
                continue
            aes = AssignmentEntityStatus(
                assigned_form_id=new_assignment.id,
                entity_type=EntityType.country.value,
                entity_id=country_id,
                status="pending",
                due_date=due_date,
            )
            db.session.add(aes)
            created_aes_list.append(aes)
            entity_counts[EntityType.country.value] += 1

    entity_permissions = payload.get("entity_permissions") or []
    if isinstance(entity_permissions, str):
        entity_permissions = [entity_permissions]
    current_app.logger.info(
        "Creating assignment: Received %s entity_permissions: %s",
        len(entity_permissions),
        entity_permissions,
    )
    for entity_permission in entity_permissions:
        try:
            entity_type_str, entity_id_str = str(entity_permission).split(":", 1)
            entity_id = int(entity_id_str)
            try:
                entity_type = EntityType(entity_type_str)
            except ValueError:
                current_app.logger.warning("Invalid entity type in entity_permissions: %s", entity_type_str)
                continue
            if entity_type == EntityType.country:
                continue
            entity = EntityService.get_entity(entity_type.value, entity_id)
            if not entity:
                current_app.logger.warning("Entity not found: %s:%s", entity_type.value, entity_id)
                continue
            existing_aes = AssignmentEntityStatus.query.filter_by(
                assigned_form_id=new_assignment.id,
                entity_type=entity_type.value,
                entity_id=entity_id,
            ).first()
            if existing_aes:
                continue
            aes = AssignmentEntityStatus(
                assigned_form_id=new_assignment.id,
                entity_type=entity_type.value,
                entity_id=entity_id,
                status="pending",
                due_date=due_date,
            )
            db.session.add(aes)
            created_aes_list.append(aes)
            entity_counts[entity_type.value] += 1
        except (ValueError, AttributeError) as exc:
            current_app.logger.warning(
                "Error processing entity_permission '%s': %s",
                entity_permission,
                exc,
                exc_info=True,
            )
            continue

    current_app.logger.info(
        "Creating assignment: Total entities to create: %s (countries: %s, others: %s)",
        len(created_aes_list),
        entity_counts.get(EntityType.country.value, 0),
        sum(v for k, v in entity_counts.items() if k != EntityType.country.value),
    )

    send_notifications = _as_bool(payload.get("send_notifications"))
    notify_admins = _as_bool(payload.get("notify_admins")) if send_notifications else False
    notification_job_id = None
    notification_queue_failed = False
    if created_aes_list:
        db.session.flush()
        if send_notifications:
            aes_ids_for_notify = [aes.id for aes in created_aes_list]
            notification_job_id = queue_assignment_notification_job(
                aes_ids_for_notify, notify_admins, actor_user_id, notification_source
            )
            if notification_job_id:
                current_app.logger.info(
                    "Creating assignment: queued notification job %s for %s entities",
                    notification_job_id,
                    len(aes_ids_for_notify),
                )
            else:
                notification_queue_failed = True
        else:
            current_app.logger.info(
                "Creating assignment: notifications skipped (send_notifications=False)"
            )

    return CampaignAssignmentCreateResult(
        assignment=new_assignment,
        created_aes_list=created_aes_list,
        entity_counts=dict(entity_counts),
        notification_job_id=notification_job_id,
        send_notifications=send_notifications,
        notification_queue_failed=notification_queue_failed,
        missing_data_owner=not new_assignment.data_owner_id,
    )
