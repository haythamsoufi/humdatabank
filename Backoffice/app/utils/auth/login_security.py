"""Shared login-abuse controls: account lockout counters and constant-time credential checks.

Failure counters live in the shared auth-state store (Redis or ``auth_state_entry``), not in
``UserLoginLog`` rows: the transaction middleware rolls back every >= 400 response, so a
mobile ``401`` used to discard its own failure record and the lockout never engaged. The
store also makes the counter visible to every worker.

Lockout is keyed on two counters so an attacker cannot lock a victim out from anywhere just by
failing logins for the victim's email:

* per (email, client IP): ``ACCOUNT_LOCKOUT_THRESHOLD`` failures lock that email *for that IP*;
* per email across all IPs: a much higher ``GLOBAL_LOCKOUT_CEILING`` stops distributed
  guessing. Privileged accounts (``privileged=True``, i.e. admins / system managers) are never
  hard-locked by the global counter, so a flood from many IPs cannot take administrators offline;
  they stay protected by the per-IP lock and the route rate limits.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Optional

from flask import current_app

from app.utils.auth.auth_state import NS_LOGIN_FAILURES, AuthStateUnavailable, get_auth_state
from app.utils.security.client_ip import get_client_ip

logger = logging.getLogger(__name__)

ACCOUNT_LOCKOUT_THRESHOLD = 10
GLOBAL_LOCKOUT_CEILING = 50
ACCOUNT_LOCKOUT_WINDOW_SECONDS = 15 * 60

_dummy_password_hash: Optional[str] = None


def _email_key(email: str) -> str:
    """Counter key for failures against ``email`` from every IP (global ceiling)."""
    return hashlib.sha256((email or "").strip().lower().encode("utf-8")).hexdigest()


def _email_ip_key(email: str, ip: Optional[str]) -> str:
    """Counter key for failures against ``email`` from one client IP (neither is stored in clear)."""
    material = f"{(email or '').strip().lower()}\x00{ip or get_client_ip()}"
    return "ip:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def is_login_locked_out(email: str, ip: Optional[str] = None, *, privileged: bool = False) -> bool:
    """True when this (email, IP) is over its limit, or the email is over the global ceiling.

    ``ip`` defaults to the current client. ``privileged`` accounts ignore the global ceiling.
    Fails closed: if the shared store cannot be read the login is refused.
    """
    state = get_auth_state()
    try:
        if state.get_counter(NS_LOGIN_FAILURES, _email_ip_key(email, ip)) >= ACCOUNT_LOCKOUT_THRESHOLD:
            return True
        if privileged:
            return False
        return state.get_counter(NS_LOGIN_FAILURES, _email_key(email)) >= GLOBAL_LOCKOUT_CEILING
    except AuthStateUnavailable as exc:
        current_app.logger.error("SECURITY: login lockout check failed; denying login: %s", exc)
        return True


def record_login_failure(email: str, ip: Optional[str] = None) -> None:
    try:
        state = get_auth_state()
        state.incr(NS_LOGIN_FAILURES, _email_ip_key(email, ip), ACCOUNT_LOCKOUT_WINDOW_SECONDS)
        state.incr(NS_LOGIN_FAILURES, _email_key(email), ACCOUNT_LOCKOUT_WINDOW_SECONDS)
    except AuthStateUnavailable as exc:
        current_app.logger.error("SECURITY: could not record login failure: %s", exc)


def clear_login_failures(email: str, ip: Optional[str] = None) -> None:
    """Reset both counters after a successful login (the caller proved the password)."""
    try:
        state = get_auth_state()
        state.delete(NS_LOGIN_FAILURES, _email_ip_key(email, ip))
        state.delete(NS_LOGIN_FAILURES, _email_key(email))
    except AuthStateUnavailable as exc:
        current_app.logger.error("SECURITY: could not clear login failures: %s", exc)


def burn_password_check(password: str) -> None:
    """Spend the time of one password hash verification when no user matched.

    Without it, "unknown email" answers measurably faster than "wrong password",
    which is an account-enumeration oracle.
    """
    global _dummy_password_hash
    try:
        from argon2 import PasswordHasher
        from argon2.exceptions import VerificationError, InvalidHashError

        hasher = PasswordHasher()
        if _dummy_password_hash is None:
            _dummy_password_hash = hasher.hash("dummy-password-for-timing-equalisation")
        try:
            hasher.verify(_dummy_password_hash, password or "")
        except (VerificationError, InvalidHashError):
            pass
    except ImportError:
        from werkzeug.security import check_password_hash, generate_password_hash

        if _dummy_password_hash is None:
            _dummy_password_hash = generate_password_hash(
                "dummy-password-for-timing-equalisation", method="pbkdf2:sha256"
            )
        check_password_hash(_dummy_password_hash, password or "")
