from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable, List, Optional

from flask import current_app


@dataclass(frozen=True)
class EmailProtectionResult:
    enabled: bool
    environment: str
    allowed: List[str]
    requested: List[str]
    allowed_requested: List[str]
    blocked_requested: List[str]
    reason: Optional[str]


def _normalize_emails(emails: Iterable[str]) -> List[str]:
    out: List[str] = []
    for e in emails or []:
        if not e:
            continue
        s = str(e).strip().lower()
        if s:
            out.append(s)
    return out


def _resolve_flask_config() -> str:
    """Resolve FLASK_CONFIG from app config first, then the process environment."""
    try:
        cfg = current_app.config.get("FLASK_CONFIG")
    except RuntimeError:
        cfg = None
    if cfg:
        return str(cfg).lower()
    return (os.environ.get("FLASK_CONFIG") or "").lower()


def _is_production_flask_config() -> bool:
    return _resolve_flask_config() == "production"


def _allowed_recipients_dev() -> List[str]:
    allowed = current_app.config.get("ALLOWED_EMAIL_RECIPIENTS_DEV") or []
    return [str(e).strip().lower() for e in allowed if e and str(e).strip()]


_RESTRICTED_DELIVERY_ENVS = frozenset({"development", "staging", "default"})


def outbound_delivery_restricted() -> bool:
    """True when this process must not contact users outside the allow list.

    Development and staging always restrict outbound email, in-app, and push
    delivery. Testing and production do not, so the suite can notify fixture
    users. Unset or unknown ``FLASK_CONFIG`` fails closed.
    """
    if _is_production_flask_config():
        return False
    env = _resolve_flask_config()
    if env == "testing":
        return False
    if env in _RESTRICTED_DELIVERY_ENVS:
        return True
    # Unset / unknown FLASK_CONFIG: fail closed so a mis-labelled host cannot
    # notify real users.
    return True


def delivery_restriction_summary() -> dict:
    """UI-facing snapshot of the non-production allow list."""
    env = _resolve_flask_config()
    restricted = outbound_delivery_restricted()
    allowed = _allowed_recipients_dev() if restricted else []
    return {
        "restricted": restricted,
        "environment": env or "non-production",
        "allowlist_configured": bool(allowed),
        "allowed_count": len(allowed),
    }


def email_address_allowed(email: Optional[str]) -> bool:
    """True when *email* may receive outbound delivery in this environment."""
    if not outbound_delivery_restricted():
        return True
    normalized = str(email or "").strip().lower()
    if not normalized:
        return False
    return normalized in set(_allowed_recipients_dev())


def allowlist_skip_reason() -> str:
    env = _resolve_flask_config() or "non-production"
    if not _allowed_recipients_dev():
        return (
            f"Skipped in {env}: outbound delivery is limited to "
            "ALLOWED_EMAIL_RECIPIENTS_DEV, and no allow list is configured."
        )
    return (
        f"Skipped in {env}: this recipient is not on ALLOWED_EMAIL_RECIPIENTS_DEV."
    )


def apply_delivery_allowlist(user_ids: Iterable[int], *, subject: str) -> tuple[List[int], List[int]]:
    """Keep allow-listed users and record skipped delivery rows for the rest."""
    allowed, skipped = partition_user_ids_for_delivery(user_ids)
    if skipped:
        from app.models import User
        from app.services.email.delivery import record_allowlist_skipped_deliveries

        skipped_users = User.query.filter(User.id.in_(skipped)).all()
        record_allowlist_skipped_deliveries(skipped_users, subject=subject or "Notification")
    return allowed, skipped


def partition_user_ids_for_delivery(user_ids: Iterable[int]) -> tuple[List[int], List[int]]:
    """Split user ids into those who may be contacted and those who must be skipped."""
    ids: List[int] = []
    seen = set()
    for raw in user_ids or []:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            continue
        if uid in seen:
            continue
        seen.add(uid)
        ids.append(uid)
    if not ids or not outbound_delivery_restricted():
        return ids, []

    from app.models import User

    users = User.query.filter(User.id.in_(ids)).all()
    allowed_ids = {user.id for user in users if email_address_allowed(user.email)}
    allowed = [uid for uid in ids if uid in allowed_ids]
    skipped = [uid for uid in ids if uid not in allowed_ids]
    return allowed, skipped


def check_email_recipients_allowed(requested_emails: Iterable[str]) -> EmailProtectionResult:
    """
    Centralized email protection check used by admin notification/campaign endpoints.

    In production (``FLASK_CONFIG=production``) protection is disabled. In development
    and staging, outbound mail to non-allowlisted addresses is blocked when
    ``ALLOWED_EMAIL_RECIPIENTS_DEV`` is configured; when the allowlist is empty,
    all recipients are blocked so misconfigured staging cannot email real users.
    """
    env = _resolve_flask_config()
    requested = _normalize_emails(requested_emails)

    if _is_production_flask_config():
        return EmailProtectionResult(
            enabled=False,
            environment=env,
            allowed=[],
            requested=requested,
            allowed_requested=requested,
            blocked_requested=[],
            reason=None,
        )

    allowed = _allowed_recipients_dev()
    if not allowed:
        return EmailProtectionResult(
            enabled=True,
            environment=env,
            allowed=[],
            requested=requested,
            allowed_requested=[],
            blocked_requested=requested,
            reason=(
                f"Email sending is restricted in {env or 'non-production'}; "
                "set ALLOWED_EMAIL_RECIPIENTS_DEV (comma-separated)."
            ),
        )

    allowed_set = set(allowed)
    allowed_requested = [e for e in requested if e in allowed_set]
    blocked_requested = [e for e in requested if e not in allowed_set]
    reason = None
    if blocked_requested:
        reason = f"Email sending is restricted in {env or 'non-production'}."

    return EmailProtectionResult(
        enabled=True,
        environment=env,
        allowed=allowed,
        requested=requested,
        allowed_requested=allowed_requested,
        blocked_requested=blocked_requested,
        reason=reason,
    )
