"""PL-10: deactivated users lose web sessions and every issued credential (DB-free, mocked)."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask


@pytest.fixture(autouse=True)
def app_ctx():
    with Flask(__name__).app_context():
        yield


# ---- load_user ------------------------------------------------------------------------

def _load_user_with(user):
    import app.models.core as core

    with patch.object(core, "_user_table_exists", True), patch.object(core, "db") as db:
        db.session.get.return_value = user
        return core.load_user("5"), db


def test_load_user_returns_active_user_with_single_lookup():
    user = SimpleNamespace(id=5, active=True)
    result, db = _load_user_with(user)
    assert result is user
    db.session.get.assert_called_once()  # identity-map get: no extra query per request


def test_load_user_rejects_inactive_user():
    result, _db = _load_user_with(SimpleNamespace(id=5, active=False))
    assert result is None


def test_load_user_unknown_id_returns_none():
    result, _db = _load_user_with(None)
    assert result is None


# ---- revoke_user_access_on_deactivation ----------------------------------------------

def test_deactivation_revokes_sessions_keys_and_devices():
    from app.utils.auth import account_deactivation as ad

    key1, key2 = MagicMock(), MagicMock()
    api_key_cls = MagicMock()
    api_key_cls.query.filter.return_value.all.return_value = [key1, key2]
    device_cls = MagicMock()
    device_cls.query.filter.return_value.update.return_value = 3

    with patch("app.models.api_key_management.APIKey", api_key_cls), patch(
        "app.models.system.UserDevice", device_cls
    ), patch(
        "app.services.platform.user_analytics_service.revoke_all_user_sessions", return_value=4
    ) as revoke_sessions, patch.object(ad, "db"):
        counts = ad.revoke_user_access_on_deactivation(9, revoked_by_user_id=1)

    assert counts == {"sessions": 4, "api_keys": 2, "devices": 3}
    revoke_sessions.assert_called_once_with(9, "account_deactivated")
    for key in (key1, key2):
        key.revoke.assert_called_once_with(reason="account_deactivated", revoked_by_user_id=1)
    device_cls.query.filter.return_value.update.assert_called_once()


def test_archive_user_calls_revocation_only_when_deactivating():
    """archive_user wires the helper to the deactivate branch only (source-level check)."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[3] / "app/routes/admin/user_management/crud.py").read_text(encoding="utf-8")
    func = next(
        n for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.FunctionDef) and n.name == "archive_user"
    )
    guarded = [
        n for n in ast.walk(func)
        if isinstance(n, ast.If)
        and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not)
        and isinstance(n.test.operand, ast.Name) and n.test.operand.id == "new_active"
        and "revoke_user_access_on_deactivation" in ast.unparse(n)
    ]
    assert guarded, "archive_user must revoke access inside `if not new_active:`"
