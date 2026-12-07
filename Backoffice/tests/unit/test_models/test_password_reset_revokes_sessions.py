"""SEC-11: a password reset ends every other session (static wiring check, DB-free)."""
import ast
from pathlib import Path

AUTH_PY = Path(__file__).resolve().parents[3] / "app" / "routes" / "auth.py"


def _reset_password_func():
    tree = ast.parse(AUTH_PY.read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "reset_password")


def test_reset_password_revokes_all_sessions_after_setting_password():
    func = _reset_password_func()
    calls = [
        (n.lineno, ast.unparse(n.func))
        for n in ast.walk(func)
        if isinstance(n, ast.Call)
    ]
    set_pw = [ln for ln, name in calls if name.endswith("set_password")]
    revoke = [ln for ln, name in calls if name == "revoke_all_user_sessions"]
    assert set_pw and revoke, "reset_password must call set_password and revoke_all_user_sessions"
    assert min(revoke) > min(set_pw)


def test_revocation_failure_is_logged_not_swallowed_silently():
    src = ast.unparse(_reset_password_func())
    assert "could not revoke existing sessions" in src
