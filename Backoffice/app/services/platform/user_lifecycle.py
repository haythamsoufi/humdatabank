"""User deletion, erasure and data export (PL-4, PL-15).

Principles
----------
* Deleting a user never deletes *other people's* operational data or the user's
  audit trail:
  - ``AdminActionLog`` rows are tombstoned (``admin_user_id`` -> NULL plus an actor
    snapshot), not deleted.
  - NOT NULL ownership columns on shared operational rows (submitted documents,
    repeat-group instances, dynamic indicator rows, indicator bank history) are
    re-pointed to a deactivated "Deleted user" placeholder account.
* ``erase=True`` additionally removes personal data from what remains: the snapshot is
  a pseudonym, IP/user-agent and the user's email/name are scrubbed from login logs,
  security events and from other admins' audit JSON/descriptions.
* A deletion must be confirmed server-side: a signed, short-lived token issued by the
  preview endpoint (bound to actor + target) plus the target's email typed by the actor.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable, Optional

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

DELETED_USER_EMAIL = "deleted-user@deleted.invalid"
DELETED_USER_NAME = "Deleted user"
ANONYMIZED_VALUE = "anonymized"
CONFIRMATION_SALT = "user-delete-confirmation"
CONFIRMATION_MAX_AGE_SECONDS = 15 * 60
_BATCH = 500


# -- confirmation --------------------------------------------------------------------

def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=CONFIRMATION_SALT)


def issue_deletion_token(actor_id: int, target_id: int) -> str:
    """Token returned by the deletion preview; required to execute the deletion."""
    return _serializer().dumps({"actor": int(actor_id), "target": int(target_id)})


def verify_deletion_confirmation(
    token: Optional[str],
    typed_email: Optional[str],
    *,
    actor_id: int,
    target_id: int,
    target_email: str,
) -> Optional[str]:
    """Return ``None`` when confirmed, else a user-facing reason."""
    if not token:
        return "Open the deletion preview and confirm again."
    try:
        payload = _serializer().loads(token, max_age=CONFIRMATION_MAX_AGE_SECONDS)
    except SignatureExpired:
        return "The deletion confirmation expired. Open the preview again."
    except BadSignature:
        return "Invalid deletion confirmation."
    if not isinstance(payload, dict) or payload.get("actor") != int(actor_id) or payload.get("target") != int(target_id):
        return "Invalid deletion confirmation."
    if (typed_email or "").strip().lower() != (target_email or "").strip().lower():
        return "Type the user's email address exactly to confirm."
    return None


# -- pseudonyms and scrubbing --------------------------------------------------------

def erasure_pseudonym(user_id: int) -> str:
    return f"deleted-user-{int(user_id)}"


def email_digest(email: Optional[str]) -> str:
    """Short digest so a deletion can be matched later without storing the address."""
    return hashlib.sha256((email or "").strip().lower().encode("utf-8")).hexdigest()[:16]


def scrub_text(text: Optional[str], replacements: dict) -> Optional[str]:
    """Case-insensitive replacement of each key in ``replacements`` inside ``text``."""
    if not text or not replacements:
        return text
    result = text
    for needle, replacement in replacements.items():
        if not needle:
            continue
        lowered = result.lower()
        needle_l = needle.lower()
        if needle_l not in lowered:
            continue
        out, start = [], 0
        while True:
            idx = lowered.find(needle_l, start)
            if idx < 0:
                out.append(result[start:])
                break
            out.append(result[start:idx])
            out.append(replacement)
            start = idx + len(needle_l)
        result = "".join(out)
        lowered = result.lower()
    return result


def scrub_json(value: Any, replacements: dict) -> Any:
    """Recursively scrub strings (keys and values) in a JSON-like structure."""
    if isinstance(value, str):
        return scrub_text(value, replacements)
    if isinstance(value, list):
        return [scrub_json(v, replacements) for v in value]
    if isinstance(value, dict):
        return {
            (scrub_text(k, replacements) if isinstance(k, str) else k): scrub_json(v, replacements)
            for k, v in value.items()
        }
    return value


def _batched(query, size: int = _BATCH) -> Iterable[list]:
    """Yield lists of rows in id order without loading the whole result."""
    last_id = 0
    model = query.column_descriptions[0]["entity"]
    while True:
        rows = query.filter(model.id > last_id).order_by(model.id).limit(size).all()
        if not rows:
            return
        yield rows
        last_id = rows[-1].id


# -- placeholder ---------------------------------------------------------------------

def get_or_create_deleted_user_placeholder():
    """Deactivated account that owns re-pointed operational rows (no password, no login)."""
    from app import db
    from app.models import User

    placeholder = User.query.filter_by(email=DELETED_USER_EMAIL).first()
    if placeholder is None:
        placeholder = User(email=DELETED_USER_EMAIL, name=DELETED_USER_NAME, active=False)
        db.session.add(placeholder)
        db.session.flush()
    return placeholder


def is_placeholder_user(user) -> bool:
    return (getattr(user, "email", "") or "").lower() == DELETED_USER_EMAIL


# -- audit trail ---------------------------------------------------------------------

def tombstone_admin_actions(user, *, erase: bool) -> int:
    """Keep the user's ``AdminActionLog`` rows: NULL the FK and snapshot the actor.

    Normal delete: the snapshot keeps the real email/name (accountability).
    Erasure: the snapshots are blanked (NULL) and IP/user agent anonymised; the row
    survives only as "an administrator did X at time T" (``__repr__`` shows "deleted user").
    Rows whose FK was already NULLed by the database (``ON DELETE SET NULL``) but whose
    write-time snapshot still carries this user's email are blanked too on erasure.
    """
    from app import db
    from app.models import AdminActionLog

    uid = user.id
    if erase:
        values = {
            "admin_user_id": None,
            "actor_email_snapshot": None,
            "actor_name_snapshot": None,
            "ip_address": ANONYMIZED_VALUE,
            "user_agent": None,
        }
    else:
        values = {
            "admin_user_id": None,
            "actor_email_snapshot": user.email,
            "actor_name_snapshot": user.name,
        }
    count = AdminActionLog.query.filter_by(admin_user_id=uid).update(values, synchronize_session=False)
    email = (user.email or "").strip().lower()
    if erase and email:
        count += AdminActionLog.query.filter(
            AdminActionLog.admin_user_id.is_(None),
            db.func.lower(AdminActionLog.actor_email_snapshot) == email,
        ).update(values, synchronize_session=False)
    return count


def scrub_audit_pii(user) -> int:
    """Remove the user's email/name from audit rows written about or mentioning them."""
    from app import db
    from app.models import AdminActionLog
    from app.utils.database.sql_utils import safe_ilike_pattern

    uid = user.id
    email = (user.email or "").strip()
    name = (user.name or "").strip()
    pseudonym = erasure_pseudonym(uid)

    conditions = [db.and_(AdminActionLog.target_type == "user", AdminActionLog.target_id == uid)]
    if email:
        pattern = safe_ilike_pattern(email)
        conditions += [
            AdminActionLog.target_description.ilike(pattern),
            AdminActionLog.action_description.ilike(pattern),
            db.cast(AdminActionLog.old_values, db.Text).ilike(pattern),
            db.cast(AdminActionLog.new_values, db.Text).ilike(pattern),
        ]

    scrubbed = 0
    for rows in _batched(AdminActionLog.query.filter(db.or_(*conditions))):
        for row in rows:
            replacements = {email: pseudonym}
            # A bare first name would collide with unrelated text; scrub the name only on
            # rows about this user, or when it is a multi-word full name.
            about_user = row.target_type == "user" and row.target_id == uid
            if name and (about_user or " " in name):
                replacements[name] = DELETED_USER_NAME
            row.action_description = scrub_text(row.action_description, replacements) or row.action_description
            row.target_description = scrub_text(row.target_description, replacements)
            row.old_values = scrub_json(row.old_values, replacements)
            row.new_values = scrub_json(row.new_values, replacements)
            scrubbed += 1
    return scrubbed


# -- logs ----------------------------------------------------------------------------

def unassign_login_and_security_logs(user, *, erase: bool) -> dict:
    """NULL ``user_id`` on login/security rows; on erase also drop IP/UA and the email."""
    from app import db
    from app.models import SecurityEvent, UserLoginLog

    uid = user.id
    email = (user.email or "").strip()
    pseudonym = erasure_pseudonym(uid)
    counts = {"login_logs": 0, "security_events": 0}

    login_filter = UserLoginLog.user_id == uid
    if erase and email:
        login_filter = db.or_(login_filter, db.func.lower(UserLoginLog.email_attempted) == email.lower())
    login_values: dict = {"user_id": None}
    if erase:
        login_values.update(
            {
                "email_attempted": pseudonym,
                "ip_address": ANONYMIZED_VALUE,
                "user_agent": None,
                "browser": None,
                "operating_system": None,
                "device_type": None,
                "country": None,
                "city": None,
                "session_id": None,
                "referrer_url": None,
            }
        )
    counts["login_logs"] = UserLoginLog.query.filter(login_filter).update(login_values, synchronize_session=False)

    if erase:
        replacements = {email: pseudonym} if email else {}
        for rows in _batched(
            SecurityEvent.query.filter(db.or_(SecurityEvent.user_id == uid, SecurityEvent.resolved_by_user_id == uid))
        ):
            for event in rows:
                event.ip_address = ANONYMIZED_VALUE
                event.user_agent = None
                event.description = scrub_text(event.description, replacements) or event.description
                event.resolution_notes = scrub_text(event.resolution_notes, replacements)
                event.context_data = scrub_json(event.context_data, replacements)
                counts["security_events"] += 1
    SecurityEvent.query.filter_by(user_id=uid).update({"user_id": None}, synchronize_session=False)
    SecurityEvent.query.filter_by(resolved_by_user_id=uid).update(
        {"resolved_by_user_id": None}, synchronize_session=False
    )
    return counts


# -- operational rows ----------------------------------------------------------------

# Every FK to ``user.id`` that has NO ``ON DELETE`` action (NOT NULL ownership columns kept
# at NO ACTION by migration ``c4a2b8d3e516``). Deleting the user would be refused by the
# database unless these rows are re-pointed first. ``(label, model name in app.models,
# column)``. A unit test asserts this equals the set of such FKs in the models, so a new
# NOT NULL user FK without handling here fails CI.
REASSIGNED_USER_COLUMNS = (
    ("dynamic_indicator_data", "DynamicIndicatorData", "added_by_user_id"),
    ("repeat_group_instances", "RepeatGroupInstance", "created_by_user_id"),
    ("submitted_documents", "SubmittedDocument", "uploaded_by_user_id"),
    ("indicator_bank_history", "IndicatorBankHistory", "user_id"),
    ("guidance_documents", "GuidanceDocument", "uploaded_by_user_id"),
)


def reassign_operational_rows(user, placeholder_id: int) -> dict:
    """Re-point NOT NULL ownership of shared operational rows to the placeholder user."""
    import app.models as models

    uid = user.id
    counts = {}
    for label, model_name, column in REASSIGNED_USER_COLUMNS:
        model = getattr(models, model_name)
        counts[label] = model.query.filter(getattr(model, column) == uid).update(
            {column: placeholder_id}, synchronize_session=False
        )
    return counts


# -- data export ---------------------------------------------------------------------

def _iso(value) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else None


def export_user_data(user) -> dict:
    """Machine-readable JSON export of the personal data held about ``user``.

    Covers the profile, role/entity grants, notifications, login/session/activity logs,
    admin actions performed, documents uploaded and AI conversations. Credentials and
    secrets (password hash, API key hashes, tokens) are never exported.
    """
    from app.models import (
        AdminActionLog, AIConversation, AIMessage, Notification, SubmittedDocument,
        UserActivityLog, UserEntityPermission, UserLoginLog, UserSessionLog,
    )
    from app.utils.common.datetime_helpers import utcnow

    uid = user.id
    cap = 5000  # per section; exports of very active accounts are truncated, flagged below
    truncated: list = []

    def _rows(query, label, mapper):
        rows = query.limit(cap + 1).all()
        if len(rows) > cap:
            truncated.append(label)
            rows = rows[:cap]
        return [mapper(r) for r in rows]

    roles: list = []
    try:
        from app.models.rbac import RbacRole, RbacUserRole

        roles = [
            {"code": code, "name": name}
            for code, name in RbacUserRole.query.join(RbacRole, RbacUserRole.role_id == RbacRole.id)
            .with_entities(RbacRole.code, RbacRole.name)
            .filter(RbacUserRole.user_id == uid)
            .all()
        ]
    except Exception as exc:  # RBAC tables may be absent in minimal setups
        current_app.logger.debug("export_user_data roles failed: %s", exc)

    return {
        "exported_at": _iso(utcnow()),
        "profile": {
            "id": uid,
            "email": user.email,
            "name": user.name,
            "title": user.title,
            "active": bool(user.active),
            "created_at": _iso(getattr(user, "created_at", None)),
            "deactivated_at": _iso(getattr(user, "deactivated_at", None)),
            "preferred_language": getattr(user, "preferred_language", None),
        },
        "roles": roles,
        "entity_permissions": _rows(
            UserEntityPermission.query.filter_by(user_id=uid).order_by(UserEntityPermission.id),
            "entity_permissions",
            lambda p: {"entity_type": p.entity_type, "entity_id": p.entity_id},
        ),
        "notifications": _rows(
            Notification.query.filter_by(user_id=uid).order_by(Notification.id),
            "notifications",
            lambda n: {"title": n.title, "message": n.message, "created_at": _iso(getattr(n, "created_at", None))},
        ),
        "login_logs": _rows(
            UserLoginLog.query.filter_by(user_id=uid).order_by(UserLoginLog.id),
            "login_logs",
            lambda r: {
                "event_type": r.event_type,
                "timestamp": _iso(r.timestamp),
                "ip_address": r.ip_address,
                "user_agent": r.user_agent,
            },
        ),
        "session_logs": _rows(
            UserSessionLog.query.filter_by(user_id=uid).order_by(UserSessionLog.id),
            "session_logs",
            lambda r: {"session_start": _iso(r.session_start), "ip_address": getattr(r, "ip_address", None)},
        ),
        "activity_logs": _rows(
            UserActivityLog.query.filter_by(user_id=uid).order_by(UserActivityLog.id),
            "activity_logs",
            lambda r: {
                "activity_type": r.activity_type,
                "timestamp": _iso(r.timestamp),
                "endpoint": r.endpoint,
                "ip_address": r.ip_address,
            },
        ),
        "admin_actions": _rows(
            AdminActionLog.query.filter_by(admin_user_id=uid).order_by(AdminActionLog.id),
            "admin_actions",
            lambda r: {
                "action_type": r.action_type,
                "description": r.action_description,
                "timestamp": _iso(r.timestamp),
                "target_type": r.target_type,
                "target_id": r.target_id,
                "ip_address": r.ip_address,
            },
        ),
        "uploaded_documents": _rows(
            SubmittedDocument.query.filter_by(uploaded_by_user_id=uid).order_by(SubmittedDocument.id),
            "uploaded_documents",
            lambda d: {"id": d.id, "filename": d.filename, "uploaded_at": _iso(d.uploaded_at)},
        ),
        "ai_conversations": _rows(
            AIConversation.query.filter_by(user_id=uid).order_by(AIConversation.id),
            "ai_conversations",
            lambda c: {"id": str(c.id), "created_at": _iso(getattr(c, "created_at", None))},
        ),
        "ai_message_count": AIMessage.query.filter_by(user_id=uid).count(),
        "truncated_sections": truncated,
    }
