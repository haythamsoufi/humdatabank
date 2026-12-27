"""Schedule, edit, cancel, and fire campaign assignment creates."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from flask import current_app, has_request_context, request
from flask_babel import _
from app import db
from app.models import FormTemplate, ScheduledAssignmentCreate, User
from app.models.assignments import (
    SCHEDULED_ASSIGNMENT_CREATE_CANCELLED,
    SCHEDULED_ASSIGNMENT_CREATE_COMPLETED,
    SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES,
    SCHEDULED_ASSIGNMENT_CREATE_FAILED,
    SCHEDULED_ASSIGNMENT_CREATE_OPEN_STATUSES,
    SCHEDULED_ASSIGNMENT_CREATE_PENDING,
    SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
)
from app.services.assignments.create_service import (
    CampaignAssignmentCreateError,
    create_campaign_assignment,
    find_existing_assignment,
)
from app.services.notification.assignment_notification_jobs import (
    start_assignment_notification_job,
)
from app.utils.common.constants import DEFAULT_SCHEDULED_ASSIGNMENT_CREATES_LOCK_ID
from app.utils.common.safe_errors import user_facing_error_text
from app.utils.common.datetime_helpers import (
    ensure_utc,
    format_in_org_timezone,
    get_org_timezone,
    naive_utc,
    utcnow,
)
from app.utils.database.pg_advisory_lock import (
    release_session_advisory_lock,
    try_session_advisory_lock,
)
from app.utils.database.transactions import register_post_commit

STALE_RUNNING_MINUTES = 10
_MAX_ERROR_LENGTH = 600


class ScheduledAssignmentCreateError(Exception):
    def __init__(self, message: str, *, code: str = "schedule_failed"):
        super().__init__(message)
        self.message = message
        self.code = code


def parse_org_datetime_local(value: Any) -> Optional[datetime]:
    """Parse a ``datetime-local`` value as Geneva wall clock and return UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            local = value.replace(tzinfo=get_org_timezone())
            return local.astimezone(timezone.utc)
        return ensure_utc(value)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")) or "+" in text[10:] or text.count("-") > 2:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            return None
        return ensure_utc(parsed)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return ensure_utc(parsed)
    local = parsed.replace(tzinfo=get_org_timezone())
    return local.astimezone(timezone.utc)


def org_datetime_local_value(dt: Optional[datetime]) -> str:
    if not dt:
        return ""
    local = ensure_utc(dt).astimezone(get_org_timezone())
    return local.strftime("%Y-%m-%dT%H:%M")


def _short_error(message: Any) -> str:
    fallback = _("The scheduled assignment could not be created.")
    text = user_facing_error_text(message, fallback, max_len=_MAX_ERROR_LENGTH)
    return text or fallback


def _payload_from_form(form, *, custom_name_translations=None) -> Dict[str, Any]:
    country_ids = []
    for raw in form.countries.data or []:
        try:
            country_ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    entity_permissions = []
    allowed_role_ids = []
    allowed_roles_submitted = False
    confirm_duplicate = False
    if has_request_context():
        entity_permissions = list(request.form.getlist("entity_permissions"))
        allowed_roles_submitted = bool(request.form.get("allowed_roles_submitted"))
        allowed_role_ids = [
            int(v) for v in request.form.getlist("allowed_role_ids") if str(v).strip().isdigit()
        ]
        confirm_duplicate = request.form.get("confirm_duplicate") == "1"

    due_date = form.due_date.data.isoformat() if form.due_date.data else None
    expiry_date = form.expiry_date.data.isoformat() if form.expiry_date.data else None
    send_notifications = bool(getattr(form.send_notifications, "data", False))
    return {
        "template_id": form.template_id.data,
        "period_name": (form.period_name.data or "").strip(),
        "custom_name": (form.custom_name.data or "").strip() or None,
        "custom_name_translations": custom_name_translations,
        "due_date": due_date,
        "expiry_date": expiry_date,
        "data_owner_id": form.data_owner_id.data or None,
        "requires_delegation_review": bool(form.requires_delegation_review.data),
        "enable_page_submission": bool(form.enable_page_submission.data),
        "enable_offline_download": bool(form.enable_offline_download.data),
        "enable_export_excel": bool(form.enable_export_excel.data),
        "enable_import_excel": bool(form.enable_import_excel.data),
        "enable_export_pdf": bool(form.enable_export_pdf.data),
        "email_attach_pdf": bool(form.email_attach_pdf.data),
        "email_attach_excel": bool(form.email_attach_excel.data),
        "generate_public_url": bool(form.generate_public_url.data),
        "public_url_active": bool(form.public_url_active.data),
        "send_notifications": send_notifications,
        "notify_admins": bool(form.notify_admins.data) if send_notifications else False,
        "submission_review_recipient_mode": form.submission_review_recipient_mode.data,
        "submission_review_recipient_user_ids": form.submission_review_recipient_user_ids.data or "",
        "country_ids": country_ids,
        "entity_permissions": entity_permissions,
        "allowed_role_ids": allowed_role_ids,
        "allowed_roles_submitted": allowed_roles_submitted,
        "confirm_duplicate": confirm_duplicate,
    }


def payload_from_create_form(form, *, custom_name_translations=None) -> Dict[str, Any]:
    payload = _payload_from_form(form, custom_name_translations=custom_name_translations)
    payload["period_name"] = (payload.get("period_name") or "").strip()
    return payload


def find_open_scheduled_create(
    template_id: int,
    period_name: str,
    *,
    exclude_id: Optional[int] = None,
) -> Optional[ScheduledAssignmentCreate]:
    period_name = (period_name or "").strip()
    if not template_id or not period_name:
        return None
    query = ScheduledAssignmentCreate.query.filter(
        ScheduledAssignmentCreate.template_id == template_id,
        ScheduledAssignmentCreate.period_name == period_name,
        ScheduledAssignmentCreate.status.in_(tuple(SCHEDULED_ASSIGNMENT_CREATE_OPEN_STATUSES)),
    )
    if exclude_id:
        query = query.filter(ScheduledAssignmentCreate.id != exclude_id)
    return query.order_by(ScheduledAssignmentCreate.id.asc()).first()


def _require_future_schedule(scheduled_for_utc: Optional[datetime]) -> datetime:
    if scheduled_for_utc is None:
        raise ScheduledAssignmentCreateError(
            _("Enter a valid schedule date and time."),
            code="invalid_schedule",
        )
    if ensure_utc(scheduled_for_utc) <= utcnow():
        raise ScheduledAssignmentCreateError(
            _("Choose a schedule time in the future."),
            code="past_schedule",
        )
    return ensure_utc(scheduled_for_utc)


def _guard_template_and_duplicates(payload: dict, *, exclude_schedule_id: Optional[int] = None):
    template_id = payload.get("template_id")
    period_name = (payload.get("period_name") or "").strip()
    selected_template = FormTemplate.query.get(template_id) if template_id else None
    if not selected_template or not selected_template.published_version_id:
        raise ScheduledAssignmentCreateError(
            _("Cannot create assignment: selected template has no published version."),
            code="unpublished_template",
        )
    existing = find_existing_assignment(template_id, period_name)
    if existing and not payload.get("confirm_duplicate"):
        raise ScheduledAssignmentCreateError(
            _(
                "An assignment already exists for this template and period (ID %(id)s). "
                "Confirm to create a duplicate, or edit/reactivate the existing one instead.",
                id=existing.id,
            ),
            code="duplicate",
        )
    pending = find_open_scheduled_create(
        template_id, period_name, exclude_id=exclude_schedule_id
    )
    if pending and not payload.get("confirm_duplicate"):
        raise ScheduledAssignmentCreateError(
            _(
                "A scheduled assignment already exists for this template and period. "
                "Confirm to schedule another, or edit the existing schedule instead."
            ),
            code="duplicate_schedule",
        )


def schedule_campaign_assignment_create(
    payload: dict,
    scheduled_for_utc: datetime,
    *,
    actor_user_id: Optional[int],
) -> ScheduledAssignmentCreate:
    scheduled_for_utc = _require_future_schedule(scheduled_for_utc)
    payload = dict(payload or {})
    payload["period_name"] = (payload.get("period_name") or "").strip()
    _guard_template_and_duplicates(payload)
    row = ScheduledAssignmentCreate(
        created_by_user_id=actor_user_id,
        scheduled_for=naive_utc(scheduled_for_utc),
        status=SCHEDULED_ASSIGNMENT_CREATE_PENDING,
        payload=payload,
        template_id=payload.get("template_id"),
        period_name=payload["period_name"],
        created_at=naive_utc(utcnow()),
        updated_at=naive_utc(utcnow()),
    )
    db.session.add(row)
    db.session.flush()
    return row


def update_scheduled_assignment_create(
    row: ScheduledAssignmentCreate,
    payload: dict,
    scheduled_for_utc: datetime,
) -> ScheduledAssignmentCreate:
    if row.status not in SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES:
        raise ScheduledAssignmentCreateError(
            _("This scheduled assignment can no longer be edited."),
            code="not_editable",
        )
    scheduled_for_utc = _require_future_schedule(scheduled_for_utc)
    payload = dict(payload or {})
    payload["period_name"] = (payload.get("period_name") or "").strip()
    _guard_template_and_duplicates(payload, exclude_schedule_id=row.id)
    row.payload = payload
    row.template_id = payload.get("template_id")
    row.period_name = payload["period_name"]
    row.scheduled_for = naive_utc(scheduled_for_utc)
    row.status = SCHEDULED_ASSIGNMENT_CREATE_PENDING
    row.last_error = None
    row.updated_at = naive_utc(utcnow())
    db.session.flush()
    return row


def cancel_scheduled_assignment_create(row: ScheduledAssignmentCreate) -> ScheduledAssignmentCreate:
    if row.status not in SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES:
        raise ScheduledAssignmentCreateError(
            _("This scheduled assignment can no longer be cancelled."),
            code="not_cancellable",
        )
    row.status = SCHEDULED_ASSIGNMENT_CREATE_CANCELLED
    row.updated_at = naive_utc(utcnow())
    row.completed_at = naive_utc(utcnow())
    db.session.flush()
    return row


def _start_notification_job(job_id: Optional[str], *, after_commit: bool = False) -> None:
    if not job_id:
        return
    if after_commit or not has_request_context():
        db.session.commit()
        start_assignment_notification_job(job_id)
        return
    register_post_commit(start_assignment_notification_job, job_id)


def execute_scheduled_assignment_create(
    row: ScheduledAssignmentCreate,
    *,
    actor_user_id: Optional[int] = None,
    notification_source: str = "scheduled_create",
    start_notifications_after_commit: bool = False,
) -> ScheduledAssignmentCreate:
    """Create the assignment from a claimed or pending schedule row."""
    actor_id = actor_user_id if actor_user_id is not None else row.created_by_user_id
    payload = dict(row.payload or {})
    result = create_campaign_assignment(
        payload,
        actor_user_id=actor_id,
        notification_source=notification_source,
        apply_access=True,
    )

    row.status = SCHEDULED_ASSIGNMENT_CREATE_COMPLETED
    row.created_assignment_id = result.assignment.id
    row.last_error = None
    row.completed_at = naive_utc(utcnow())
    row.updated_at = naive_utc(utcnow())
    db.session.flush()
    _start_notification_job(
        result.notification_job_id,
        after_commit=start_notifications_after_commit,
    )
    row._create_result = result  # noqa: SLF001 — callers read flash details
    return row


def create_scheduled_assignment_now(
    row: ScheduledAssignmentCreate,
    *,
    actor_user_id: Optional[int],
) -> ScheduledAssignmentCreate:
    if row.status not in SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES:
        raise ScheduledAssignmentCreateError(
            _("This scheduled assignment can no longer be created."),
            code="not_runnable",
        )
    row.status = SCHEDULED_ASSIGNMENT_CREATE_RUNNING
    row.started_at = naive_utc(utcnow())
    row.updated_at = naive_utc(utcnow())
    db.session.flush()
    try:
        return execute_scheduled_assignment_create(
            row,
            actor_user_id=actor_user_id,
            notification_source="scheduled_create_now",
        )
    except CampaignAssignmentCreateError as exc:
        raise ScheduledAssignmentCreateError(exc.message, code=exc.code) from exc


def list_visible_scheduled_creates() -> List[ScheduledAssignmentCreate]:
    return (
        ScheduledAssignmentCreate.query.filter(
            ScheduledAssignmentCreate.status.in_(
                (
                    SCHEDULED_ASSIGNMENT_CREATE_PENDING,
                    SCHEDULED_ASSIGNMENT_CREATE_FAILED,
                    SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
                )
            )
        )
        .order_by(ScheduledAssignmentCreate.scheduled_for.asc(), ScheduledAssignmentCreate.id.asc())
        .all()
    )


def scheduled_create_prefill(row: ScheduledAssignmentCreate) -> Dict[str, Any]:
    """Copy-config shaped payload used to refill the create form."""
    payload = dict(row.payload or {})
    translations = payload.get("custom_name_translations") or {}
    if not isinstance(translations, dict):
        translations = {}
    reviewer_ids = payload.get("submission_review_recipient_user_ids") or ""
    reviewers = []
    if reviewer_ids:
        from app.services.assignments.review_recipients import (
            _parse_submission_review_recipient_user_ids,
        )

        ids = (
            [int(v) for v in reviewer_ids]
            if isinstance(reviewer_ids, (list, tuple))
            else _parse_submission_review_recipient_user_ids(reviewer_ids)
        )
        users = User.query.filter(User.id.in_(ids)).all() if ids else []
        users_by_id = {user.id: user for user in users}
        reviewers = [
            {
                "id": uid,
                "name": (users_by_id[uid].name or users_by_id[uid].email or ""),
                "email": users_by_id[uid].email or "",
            }
            for uid in ids
            if uid in users_by_id
        ]
    entities = []
    for item in payload.get("entity_permissions") or []:
        try:
            entity_type, entity_id = str(item).split(":", 1)
            entities.append({"entity_type": entity_type, "entity_id": int(entity_id)})
        except (TypeError, ValueError):
            continue
    template = row.template
    label = payload.get("custom_name") or payload.get("period_name") or ""
    if template and template.name:
        label = f"{template.name} — {payload.get('period_name') or ''}".strip(" —")
    return {
        "id": row.id,
        "label": label,
        "template_id": payload.get("template_id"),
        "data_owner_id": payload.get("data_owner_id"),
        "custom_name": payload.get("custom_name") or "",
        "custom_name_translations": translations,
        "period_name": payload.get("period_name") or "",
        "due_date": payload.get("due_date") or "",
        "due_dates_vary": False,
        "expiry_date": payload.get("expiry_date") or "",
        "generate_public_url": bool(payload.get("generate_public_url")),
        "public_url_active": bool(payload.get("public_url_active")),
        "requires_delegation_review": bool(payload.get("requires_delegation_review")),
        "enable_page_submission": bool(payload.get("enable_page_submission")),
        "enable_offline_download": bool(payload.get("enable_offline_download")),
        "enable_export_excel": bool(payload.get("enable_export_excel")),
        "enable_import_excel": bool(payload.get("enable_import_excel")),
        "enable_export_pdf": bool(payload.get("enable_export_pdf")),
        "email_attach_pdf": bool(payload.get("email_attach_pdf")),
        "email_attach_excel": bool(payload.get("email_attach_excel")),
        "send_notifications": bool(payload.get("send_notifications")),
        "notify_admins": bool(payload.get("notify_admins")),
        "submission_review_recipient_mode": payload.get("submission_review_recipient_mode")
        or "fds_member",
        "submission_review_recipient_users": reviewers,
        "allowed_role_ids": payload.get("allowed_role_ids") or [],
        "country_ids": payload.get("country_ids") or [],
        "entities": entities,
        "confirm_duplicate": bool(payload.get("confirm_duplicate")),
        "scheduled_for_local": org_datetime_local_value(row.scheduled_for),
        "scheduled_for_display": format_in_org_timezone(row.scheduled_for),
    }


def _reclaim_stale_running_rows() -> None:
    cutoff = naive_utc(utcnow() - timedelta(minutes=STALE_RUNNING_MINUTES))
    stale = ScheduledAssignmentCreate.query.filter(
        ScheduledAssignmentCreate.status == SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
        ScheduledAssignmentCreate.started_at.isnot(None),
        ScheduledAssignmentCreate.started_at <= cutoff,
    ).all()
    for row in stale:
        row.status = SCHEDULED_ASSIGNMENT_CREATE_PENDING
        row.last_error = _("The previous create attempt did not finish and will be retried.")
        row.updated_at = naive_utc(utcnow())
    if stale:
        db.session.flush()


def process_due_scheduled_assignment_creates() -> int:
    """Create due scheduled assignments. Returns the number completed."""
    lock_acquired = False
    lock_id = None
    use_pg_lock = False
    processed = 0
    try:
        use_pg_lock = db.engine.dialect.name == "postgresql"
        if use_pg_lock:
            lock_id = int(
                current_app.config.get(
                    "SCHEDULED_ASSIGNMENT_CREATES_LOCK_ID",
                    DEFAULT_SCHEDULED_ASSIGNMENT_CREATES_LOCK_ID,
                )
            )
            lock_acquired = try_session_advisory_lock(db.session, lock_id)
            if not lock_acquired:
                current_app.logger.debug(
                    "Skipping scheduled assignment creates — another run is in progress"
                )
                return 0

        _reclaim_stale_running_rows()
        now = naive_utc(utcnow())
        due_rows = (
            ScheduledAssignmentCreate.query.filter(
                ScheduledAssignmentCreate.status == SCHEDULED_ASSIGNMENT_CREATE_PENDING,
                ScheduledAssignmentCreate.scheduled_for <= now,
            )
            .order_by(ScheduledAssignmentCreate.scheduled_for.asc(), ScheduledAssignmentCreate.id.asc())
            .all()
        )
        for row in due_rows:
            claimed = (
                ScheduledAssignmentCreate.query.filter_by(
                    id=row.id, status=SCHEDULED_ASSIGNMENT_CREATE_PENDING
                ).update(
                    {
                        "status": SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
                        "started_at": naive_utc(utcnow()),
                        "updated_at": naive_utc(utcnow()),
                    },
                    synchronize_session=False,
                )
            )
            db.session.commit()
            if not claimed:
                continue
            claimed_row = ScheduledAssignmentCreate.query.get(row.id)
            if not claimed_row:
                continue
            try:
                execute_scheduled_assignment_create(
                    claimed_row,
                    start_notifications_after_commit=True,
                )
                db.session.commit()
                processed += 1
            except CampaignAssignmentCreateError as exc:
                db.session.rollback()
                failed = ScheduledAssignmentCreate.query.get(row.id)
                if failed:
                    failed.status = SCHEDULED_ASSIGNMENT_CREATE_FAILED
                    failed.last_error = _short_error(exc.message)
                    failed.updated_at = naive_utc(utcnow())
                    db.session.commit()
                current_app.logger.warning(
                    "Scheduled assignment create %s failed: %s", row.id, exc.message
                )
            except Exception as exc:
                db.session.rollback()
                failed = ScheduledAssignmentCreate.query.get(row.id)
                if failed:
                    failed.status = SCHEDULED_ASSIGNMENT_CREATE_FAILED
                    failed.last_error = _short_error(exc)
                    failed.updated_at = naive_utc(utcnow())
                    db.session.commit()
                current_app.logger.error(
                    "Scheduled assignment create %s crashed: %s", row.id, exc, exc_info=True
                )
        return processed
    finally:
        if use_pg_lock and lock_id is not None:
            try:
                release_session_advisory_lock(db.session, lock_id, acquired=lock_acquired)
            except Exception:
                pass
