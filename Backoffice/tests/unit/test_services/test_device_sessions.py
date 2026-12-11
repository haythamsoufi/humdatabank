"""Device kick-out ends every sign-in linked to the device.

A device (push token) can be linked to several logins: one login keeps a family id while its
session id rotates, and signing in again without logging out starts another family.
"""
from uuid import uuid4

import pytest
from flask_login import login_user

from app.models import UserDevice, UserDeviceLogin
from app.services.notification import device_sessions as ds
from app.utils.auth.auth_state import AuthStateUnavailable
from app.utils.mobile.mobile_jwt import (
    decode_mobile_token,
    is_session_id_revoked,
    is_token_family_revoked,
    issue_access_token,
    issue_token_pair,
)
from tests.factories import create_test_user

pytestmark = [pytest.mark.unit]


def _fam():
    return f"fam-{uuid4().hex[:10]}"


def _sid():
    return f"sid-{uuid4().hex[:10]}"


@pytest.fixture
def device(app, db_session):
    with app.app_context():
        user = create_test_user(db_session, email=f"dev-{uuid4().hex[:8]}@example.com")
        row = UserDevice(user_id=user.id, device_token=f"tok-{uuid4().hex}", platform="android")
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        yield row


# ---- linking -----------------------------------------------------------------------------

def test_link_is_idempotent(app, device):
    fam, sid = _fam(), _sid()
    with app.app_context():
        assert ds.link_device_login(device.id, fam, sid)
        assert ds.link_device_login(device.id, fam, sid)
        assert UserDeviceLogin.query.filter_by(device_id=device.id).count() == 1


def test_session_rotation_updates_the_session_of_the_same_login(app, device):
    """Idle sweep closes a session and a refresh opens a new one: same family, new sid."""
    fam, first, second = _fam(), _sid(), _sid()
    with app.app_context():
        ds.link_device_login(device.id, fam, first)
        ds.link_device_login(device.id, fam, second)
        rows = UserDeviceLogin.query.filter_by(device_id=device.id).all()
        assert len(rows) == 1 and rows[0].session_id == second and rows[0].family_id == fam


def test_one_device_can_hold_several_logins(app, device):
    """Signing in again without logging out starts a second family."""
    with app.app_context():
        ds.link_device_login(device.id, _fam(), _sid())
        ds.link_device_login(device.id, _fam(), _sid())
        assert UserDeviceLogin.query.filter_by(device_id=device.id).count() == 2


@pytest.mark.parametrize("device_id, family", [(None, "f"), (0, "f"), ("abc", "f"), (1, None), (1, "")])
def test_link_ignores_unusable_input(app, device_id, family):
    with app.app_context():
        assert ds.link_device_login(device_id, family, "s") is False


def test_current_login_prefers_the_jwt_family_and_falls_back_to_the_session_id(app):
    from flask import g

    with app.test_request_context("/"):
        g._mobile_jwt_sid, g._mobile_jwt_family = "sid-2", "fam-1"
        assert ds.current_login() == ("fam-1", "sid-2")
        # pytest-flask keeps an outer app context alive, so ``g`` would leak into the next block.
        del g._mobile_jwt_sid, g._mobile_jwt_family
    with app.test_request_context("/"):
        from flask import session

        session["session_id"] = "cookie-sid"
        assert ds.current_login() == ("cookie-sid", "cookie-sid")
    assert ds.current_login() == (None, None)  # no request context


# ---- revocation --------------------------------------------------------------------------

def test_kick_out_revokes_every_linked_login_and_session(app, device):
    fams = [_fam(), _fam()]
    sids = [_sid(), _sid()]
    with app.app_context():
        for fam, sid in zip(fams, sids):
            ds.link_device_login(device.id, fam, sid)
        db_device = UserDevice.query.get(device.id)

        assert ds.kick_out_device(db_device) == 2

        for fam, sid in zip(fams, sids):
            assert is_token_family_revoked(fam)
            assert is_session_id_revoked(sid)
        assert db_device.logged_out_at is not None


def test_kick_out_does_not_touch_other_devices(app, device, db_session):
    mine, theirs = _fam(), _fam()
    with app.app_context():
        other = UserDevice(user_id=device.user_id, device_token=f"tok-{uuid4().hex}", platform="ios")
        db_session.add(other)
        db_session.commit()
        ds.link_device_login(device.id, mine, _sid())
        ds.link_device_login(other.id, theirs, _sid())

        ds.kick_out_device(UserDevice.query.get(device.id))

        assert is_token_family_revoked(mine)
        assert not is_token_family_revoked(theirs)


def test_kick_out_without_recorded_logins_only_stops_notifications(app, device):
    with app.app_context():
        db_device = UserDevice.query.get(device.id)
        assert ds.kick_out_device(db_device) == 0
        assert db_device.logged_out_at is not None
        assert "No sign-in is recorded" in ds.kick_out_message(0)
        assert "signed out" in ds.kick_out_message(2)


def test_kick_out_does_not_mark_the_device_when_the_store_is_down(app, device, monkeypatch):
    """If revocation cannot be recorded the device must not look signed out."""
    def boom(_family):
        raise AuthStateUnavailable("down")

    with app.app_context():
        ds.link_device_login(device.id, _fam(), _sid())
        db_device = UserDevice.query.get(device.id)
        monkeypatch.setattr(
            "app.services.platform.user_analytics_service.revoke_mobile_token_family", boom,
        )
        with pytest.raises(AuthStateUnavailable):
            ds.kick_out_device(db_device)
        assert db_device.logged_out_at is None


def test_links_are_removed_with_the_device(app, device, db_session):
    with app.app_context():
        ds.link_device_login(device.id, _fam(), _sid())
        row = UserDevice.query.get(device.id)
        db_session.delete(row)
        db_session.commit()
        assert UserDeviceLogin.query.filter_by(device_id=device.id).count() == 0


# ---- access tokens carry the login -------------------------------------------------------

def test_token_pair_shares_one_family_in_both_tokens(app):
    with app.app_context():
        pair = issue_token_pair(1, session_id="sid-9", family_id="fam-9")
        assert decode_mobile_token(pair["access_token"]).fam == "fam-9"
        assert decode_mobile_token(pair["refresh_token"], expected_type="refresh").fam == "fam-9"


def test_new_login_family_defaults_to_the_session_id_in_both_tokens(app):
    with app.app_context():
        pair = issue_token_pair(1, session_id="sid-first")
        assert decode_mobile_token(pair["access_token"]).fam == "sid-first"
        assert decode_mobile_token(pair["refresh_token"], expected_type="refresh").fam == "sid-first"


def _authenticate(app, access_token):
    from app.utils.mobile.mobile_auth import _try_jwt_auth

    with app.test_request_context("/", headers={"Authorization": f"Bearer {access_token}"}):
        return _try_jwt_auth()


def test_revoking_a_family_kills_unexpired_access_tokens_even_after_session_rotation(app, db_session):
    """The point of the ``fam`` claim: the token below was minted under a *new* session id that
    the device link may never have seen, yet it dies with its login."""
    from app.services.platform.user_analytics_service import revoke_mobile_token_family

    fam = _fam()
    with app.app_context():
        user = create_test_user(db_session, email=f"fam-{uuid4().hex[:8]}@example.com")
        token = issue_token_pair(user.id, session_id=_sid(), family_id=fam)["access_token"]
        assert _authenticate(app, token) is True

        revoke_mobile_token_family(fam)

        assert _authenticate(app, token) is False


def test_other_logins_of_the_user_survive_a_family_revocation(app, db_session):
    from app.services.platform.user_analytics_service import revoke_mobile_token_family

    with app.app_context():
        user = create_test_user(db_session, email=f"keep-{uuid4().hex[:8]}@example.com")
        killed = issue_token_pair(user.id, session_id=_sid(), family_id=_fam())
        kept = issue_token_pair(user.id, session_id=_sid(), family_id=_fam())
        revoke_mobile_token_family(decode_mobile_token(killed["access_token"]).fam)

        assert _authenticate(app, killed["access_token"]) is False
        assert _authenticate(app, kept["access_token"]) is True


def test_access_token_without_a_family_claim_is_still_accepted(app, db_session):
    """Tokens issued before the claim existed keep working until they expire."""
    with app.app_context():
        user = create_test_user(db_session, email=f"old-{uuid4().hex[:8]}@example.com")
        legacy = issue_access_token(user.id, session_id=_sid())
        assert decode_mobile_token(legacy).fam is None
        assert _authenticate(app, legacy) is True


def test_family_check_fails_closed_when_the_store_is_down(app, monkeypatch):
    from app.services.platform import user_analytics_service as uas

    def boom(_family):
        raise AuthStateUnavailable("down")

    monkeypatch.setattr("app.utils.mobile.mobile_jwt.is_token_family_revoked", boom)
    with app.app_context():
        assert uas.is_mobile_token_family_blocked("anything") is True
        assert uas.is_mobile_token_family_blocked(None) is False


# ---- the kick-out routes -----------------------------------------------------------------

def _view_result(result):
    """Normalize a direct view return (Response or ``(body, status)``)."""
    if isinstance(result, tuple):
        return result[0], result[1]
    return result, result.status_code


def _post_kickout(app, user_id, device_id):
    from app.models import User
    from app.routes.auth import kickout_own_device

    with app.test_request_context(f"/account-settings/devices/{device_id}/kickout", method="POST"):
        login_user(User.query.get(user_id))
        return _view_result(kickout_own_device(device_id))


@pytest.fixture
def push_enabled(monkeypatch):
    monkeypatch.setattr(
        "app.utils.notifications.notification_push.is_notifications_push_enabled", lambda: True,
    )


def test_own_kickout_revokes_linked_logins(app, device, push_enabled):
    fam, sid = _fam(), _sid()
    with app.app_context():
        ds.link_device_login(device.id, fam, sid)
        resp, status = _post_kickout(app, device.user_id, device.id)
        body = resp.get_json()
        assert status == 200 and body["success"] is True and body["sessions_revoked"] == 1
        assert is_token_family_revoked(fam) and is_session_id_revoked(sid)


def test_own_kickout_of_an_unlinked_device_is_honest_about_it(app, device, push_enabled):
    with app.app_context():
        resp, status = _post_kickout(app, device.user_id, device.id)
        body = resp.get_json()
        assert status == 200 and body["sessions_revoked"] == 0
        assert "No sign-in is recorded" in body["message"]


def test_own_kickout_still_works_for_a_push_unregistered_device_with_a_live_login(app, device, push_enabled):
    """App logout unregisters push (logged_out_at set) but a linked login may still be valid."""
    from app.utils.common.datetime_helpers import utcnow

    fam = _fam()
    with app.app_context():
        ds.link_device_login(device.id, fam, _sid())
        UserDevice.query.get(device.id).logged_out_at = utcnow()
        resp, status = _post_kickout(app, device.user_id, device.id)
        assert status == 200 and is_token_family_revoked(fam)


def test_own_kickout_reports_failure_when_the_store_is_down(app, device, push_enabled, monkeypatch):
    def boom(_family):
        raise AuthStateUnavailable("down")

    with app.app_context():
        ds.link_device_login(device.id, _fam(), _sid())
        monkeypatch.setattr(
            "app.services.platform.user_analytics_service.revoke_mobile_token_family", boom,
        )
        resp, status = _post_kickout(app, device.user_id, device.id)
        assert status == 500
        assert resp.get_json()["success"] is False
        assert UserDevice.query.get(device.id).logged_out_at is None


def test_a_user_cannot_kick_out_someone_elses_device(app, device, db_session, push_enabled):
    from werkzeug.exceptions import NotFound

    with app.app_context():
        intruder = create_test_user(db_session, email=f"intruder-{uuid4().hex[:8]}@example.com")
        ds.link_device_login(device.id, (fam := _fam()), _sid())
        with pytest.raises(NotFound):
            _post_kickout(app, intruder.id, device.id)
        assert not is_token_family_revoked(fam)
