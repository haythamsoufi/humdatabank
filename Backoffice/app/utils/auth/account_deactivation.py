"""Cut off every credential of a user who has just been deactivated.

``load_user`` and the mobile/JWT paths reject inactive users, but cookies, refresh-token
families, API keys and push devices issued earlier should not linger either. Called from the
admin "deactivate user" action (``archive_user``); the caller owns the surrounding transaction.
"""
from __future__ import annotations

from typing import Dict, Optional

from flask import current_app

from app import db
from app.utils.common.datetime_helpers import utcnow

DEACTIVATION_REASON = "account_deactivated"


def revoke_user_access_on_deactivation(user_id: int, *, revoked_by_user_id: Optional[int] = None) -> Dict[str, int]:
    """Revoke sessions + mobile token families, API keys and registered devices.

    Returns counts ``{"sessions", "api_keys", "devices"}``. Shared-store revocations take
    effect immediately on every worker; DB changes commit with the caller's transaction.
    """
    from app.models.api_key_management import APIKey
    from app.models.system import UserDevice
    from app.services.platform.user_analytics_service import revoke_all_user_sessions

    sessions = revoke_all_user_sessions(user_id, DEACTIVATION_REASON)

    keys = APIKey.query.filter(APIKey.user_id == user_id, APIKey.is_revoked.is_(False)).all()
    for key in keys:
        key.revoke(reason=DEACTIVATION_REASON, revoked_by_user_id=revoked_by_user_id)

    devices = (
        UserDevice.query
        .filter(UserDevice.user_id == user_id, UserDevice.logged_out_at.is_(None))
        .update({UserDevice.logged_out_at: utcnow()}, synchronize_session=False)
    )
    db.session.flush()

    current_app.logger.info(
        "Revoked access for deactivated user %s: %d session(s), %d API key(s), %d device(s)",
        user_id, sessions, len(keys), devices,
    )
    return {"sessions": sessions, "api_keys": len(keys), "devices": int(devices or 0)}
