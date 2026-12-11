"""Link registered push devices to the sign-ins they use, and end those sign-ins.

A ``UserDevice`` is identified by its push token and has no notion of authentication, so
"kicking out" a device used to stop notifications while the device stayed signed in. The
mobile app already authenticates every device call with a login, so on registration and
heartbeat we record that login (``UserDeviceLogin``), and a kick-out revokes all of them.

A device can be linked to several logins: a login keeps one family id while its session id
rotates (idle sweep closes it, a refresh opens a new one), and signing in again without
logging out starts a second family that stays valid for the refresh-token lifetime.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional, Tuple

from flask import current_app, g, has_request_context, session as flask_session

from app import db
from app.models import UserDevice, UserDeviceLogin
from app.utils.common.datetime_helpers import ensure_utc, utcnow

DEVICE_KICKOUT_ENDED_BY = 'device_kickout'

# Rewrite ``last_seen_at`` at most this often for an unchanged login (heartbeats are frequent).
_TOUCH_INTERVAL = timedelta(hours=1)


def current_login() -> Tuple[Optional[str], Optional[str]]:
    """``(family_id, session_id)`` of the login behind the current request.

    Bearer-JWT requests carry the family; cookie sessions have none, so the session id stands
    in for it (the same convention ``MobileTokenClaims.family_id`` uses).
    """
    if not has_request_context():
        return None, None
    session_id = getattr(g, '_mobile_jwt_sid', None) or flask_session.get('session_id')
    family_id = getattr(g, '_mobile_jwt_family', None) or session_id
    return family_id, session_id


def _retention() -> timedelta:
    """Links older than any token that could still be valid are dropped."""
    try:
        days = int(current_app.config.get('MOBILE_REFRESH_TOKEN_TTL_DAYS', 30))
    except (TypeError, ValueError):
        days = 30
    return timedelta(days=max(days, 1) + 1)


def link_device_login(device_id: Optional[int], family_id: Optional[str], session_id: Optional[str]) -> bool:
    """Record that ``device_id`` presented the login ``family_id`` (idempotent, cheap when unchanged).

    Returns False when nothing could be recorded. Never raises: a failure here must not break
    registration or the heartbeat, but it is logged because it weakens kick-out for that device.
    """
    if not isinstance(device_id, int) or not device_id or not family_id:
        return False
    try:
        now = utcnow()
        row = UserDeviceLogin.query.filter_by(device_id=device_id, family_id=family_id).first()
        if row is None:
            db.session.add(UserDeviceLogin(
                device_id=device_id, family_id=family_id, session_id=session_id,
                first_seen_at=now, last_seen_at=now,
            ))
            (
                UserDeviceLogin.query
                .filter(UserDeviceLogin.device_id == device_id,
                        UserDeviceLogin.last_seen_at < (now - _retention()).replace(tzinfo=None))
                .delete(synchronize_session=False)
            )
        else:
            stale = (now - ensure_utc(row.last_seen_at)) > _TOUCH_INTERVAL
            if row.session_id == session_id and not stale:
                return True
            row.session_id = session_id or row.session_id
            row.last_seen_at = now
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        current_app.logger.error(
            "Could not link device %s to its login; kick-out will not reach it", device_id, exc_info=True,
        )
        return False


def link_current_login(device_id: Optional[int]) -> bool:
    """Link ``device_id`` to the login that made the current request."""
    family_id, session_id = current_login()
    return link_device_login(device_id, family_id, session_id)


def link_current_login_by_token(user_id: int, device_token: str) -> bool:
    """Heartbeat variant: find the user's device by push token, then link the current login."""
    family_id, session_id = current_login()
    if not family_id or not device_token:
        return False
    device_id = (
        db.session.query(UserDevice.id)
        .filter_by(user_id=user_id, device_token=device_token)
        .scalar()
    )
    return link_device_login(device_id, family_id, session_id)


def kick_out_device(device: UserDevice) -> int:
    """Sign the device out everywhere and stop its notifications; returns logins revoked.

    Revocation runs first: if shared storage is unavailable it raises before anything is
    marked, so the device is never shown as signed out while its login still works.
    """
    revoked = revoke_device_logins(device)
    device.logged_out_at = utcnow()
    db.session.flush()
    return revoked


def kick_out_message(revoked: int) -> str:
    """User-facing result text that says what actually happened."""
    if revoked:
        return 'Device signed out and notifications stopped.'
    return (
        'Notifications stopped. No sign-in is recorded for this device yet (it is recorded the '
        'next time the app opens), so it could not be signed out.'
    )


def revoke_device_logins(device: UserDevice, ended_by: str = DEVICE_KICKOUT_ENDED_BY) -> int:
    """End every sign-in linked to ``device``; returns how many logins were revoked.

    For each login the refresh-token family is revoked (refresh tokens and, via the ``fam``
    claim, unexpired access tokens) and its recorded session is ended and blacklisted on every
    worker. Raises ``AuthStateUnavailable`` when shared storage is down, so the caller can say
    the device was *not* signed out instead of reporting a success that did not happen.
    """
    from app.services.platform.user_analytics_service import (
        add_session_to_blacklist,
        end_user_session,
        revoke_mobile_token_family,
    )

    revoked = 0
    for login in list(device.logins):
        revoke_mobile_token_family(login.family_id)
        # ``family_id`` equals the first session id of a login (or is the cookie session id),
        # so end it too; ``end_user_session`` ignores ids that are not active sessions.
        for session_id in {login.session_id, login.family_id}:
            if session_id:
                end_user_session(session_id, ended_by)
                add_session_to_blacklist(session_id)
        revoked += 1
    return revoked
