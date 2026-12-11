from app.utils.database.transactions import request_transaction_rollback
from contextlib import suppress
# ========== File: app/routes/auth.py ==========
from flask import Blueprint, render_template, redirect, url_for, request, flash, session, abort, make_response, has_app_context
from flask_login import login_user, logout_user, login_required, current_user
from flask_babel import _
# Removed check_password_hash as it's now in the User model method
from app.models import User
from app import db # db instance might not be needed here unless modifying user on login
from sqlalchemy.exc import IntegrityError
from app.forms.auth_forms import LoginForm, AccountSettingsForm, RegisterForm, ForgotPasswordForm, ResetPasswordForm
from urllib.parse import urlencode, urlparse
import os
import requests
import base64
import hashlib
import hmac
import secrets
import json
import jwt
from app.utils.common.datetime_helpers import utcnow, ensure_utc
from app.services.platform.user_analytics_service import (
    log_login_attempt, log_logout, start_user_session, log_user_activity, log_user_activity_for_user,
    create_security_event, get_client_ip, get_client_info, add_session_to_blacklist,
    end_other_active_sessions_for_device,
)
from app.utils.http.redirect_utils import safe_redirect, is_safe_redirect_url
from app.utils.security.client_ip import is_loopback_request
from app.utils.auth.login_security import (
    burn_password_check, clear_login_failures, record_login_failure,
)
from app.utils.security.rate_limiting import auth_rate_limit, password_reset_rate_limit, rate_limit
from app.utils.api.api_responses import json_bad_request, json_ok, json_server_error, json_forbidden
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.auth.password_validator import validate_password_strength
from app.models import PasswordResetToken
import uuid
from datetime import datetime, timedelta
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from flask import current_app
from app.extensions import mail, csrf
from app.services.email.client import send_email
from app.services.platform.app_settings_service import (
    get_access_request_confirmation_email_enabled,
    get_organization_name,
    is_organization_email,
    user_has_ai_beta_access,
)
from app.utils.common.constants import PASSWORD_RESET_TOKEN_MAX_AGE_SECONDS
from app.utils.http.request_utils import clear_mobile_app_embed_cookie
from app.utils.auth.azure_b2c_config import is_azure_b2c_configured
from app.utils.security.csp_nonce import get_style_nonce
from app.services.organization.authorization_service import AuthorizationService

bp = Blueprint("auth", __name__)

_DEV_ACT_AS_ACCESS_LABELS = {
    'system_manager': 'System Manager',
    'admin': 'Admin',
    'focal_point': 'Focal Point',
    'user': 'User',
}

def _is_account_locked_out(email: str, *, privileged: bool = False) -> bool:
    """True when the account is temporarily locked after repeated login failures.

    Backed by the shared failure counter (all workers, Redis or DB) and fail-closed:
    an unreadable counter denies the login. The lock is per (email, client IP) plus a high
    per-email ceiling that never hard-locks ``privileged`` (admin) accounts.
    """
    from app.utils.auth.login_security import is_login_locked_out
    return is_login_locked_out(email, privileged=privileged)


def _user_is_privileged(user) -> bool:
    """Admins / system managers: exempt from the global per-email lockout ceiling."""
    if user is None:
        return False
    try:
        return bool(AuthorizationService.is_admin(user) or AuthorizationService.is_system_manager(user))
    except Exception:
        current_app.logger.debug("privileged check failed; treating as unprivileged", exc_info=True)
        return False


def _flag_deactivated_account_login_attempt(*, user: User, auth_method: str, email: str, password_verified: bool | None = None) -> None:
    """
    Create a high-visibility security event for admins when a deactivated user attempts to log in.
    """
    try:
        create_security_event(
            event_type='deactivated_account_login_attempt',
            severity='high',
            description=f"Deactivated account attempted login ({auth_method}) for {email}",
            context_data={
                'target_user_id': user.id,
                'email': email,
                'auth_method': auth_method,
                'password_verified': password_verified,
                'user_active': bool(getattr(user, 'active', True)),
                'deactivated_at': getattr(user, 'deactivated_at', None).isoformat() if getattr(user, 'deactivated_at', None) else None,
            },
            user_id=user.id,
        )
    except Exception as e:
        current_app.logger.debug("create_security_event failed (non-blocking): %s", e)
        with suppress(Exception):
            current_app.logger.exception("Failed to create security event for deactivated login attempt")

def _flask_config_name() -> str:
    """Effective FLASK_CONFIG (lower-case). The resolved name is exported to the environment at startup
    (config.resolve_flask_config_name) and stored in ``app.config['FLASK_CONFIG']``; the environment value
    stays authoritative so dev-only gates can be driven per test, ``app.config`` is the fallback."""
    env_value = os.environ.get('FLASK_CONFIG')
    if env_value:
        return env_value.lower()
    return str(current_app.config.get('FLASK_CONFIG') or '').lower() if has_app_context() else ''


def _b2c_auto_provision_enabled() -> bool:
    """``AZURE_B2C_AUTO_PROVISION`` as a real boolean (default on). A string such as "false" means off."""
    raw = current_app.config.get("AZURE_B2C_AUTO_PROVISION", True)
    if isinstance(raw, str):
        return raw.strip().lower() not in {"0", "false", "no", "off"}
    return bool(raw)


def _get_test_passwords():
    """Get test passwords for quick login buttons (development only)."""
    flask_config = _flask_config_name()
    test_passwords = {}
    if flask_config in ['development', 'default']:
        # SECURITY: do not provide hardcoded password fallbacks.
        # Quick-login buttons are only enabled when explicit env vars are set.
        admin_pw = (os.environ.get('TEST_ADMIN_PASSWORD') or '').strip()
        focal_pw = (os.environ.get('TEST_FOCAL_PASSWORD') or '').strip()
        sys_pw = (os.environ.get('TEST_SYS_MANAGER_PASSWORD') or '').strip()
        if admin_pw and focal_pw:
            test_passwords['admin'] = admin_pw
            test_passwords['focal'] = focal_pw
        if sys_pw:
            test_passwords['sys_manager'] = sys_pw
    return test_passwords


def _dev_act_as_all_users_enabled() -> bool:
    """True when local Act as may search and sign in as any active user."""
    return bool(current_app.config.get("DEV_ACT_AS_ALL_USERS", False))


def _is_dev_act_as_enabled(*, require_loopback: bool = False) -> bool:
    """True when dev act-as is allowed (development/default config and DEBUG)."""
    flask_config = _flask_config_name()
    if flask_config not in ('development', 'default'):
        return False
    if not current_app.config.get('DEBUG', False):
        return False
    if require_loopback and not is_loopback_request():
        return False
    return True


def _registered_user_ids(user_ids: list[int]) -> set[int]:
    """User ids that have completed a real sign-in (dev act-as does not count)."""
    if not user_ids:
        return set()
    from app.models import UserLoginLog

    rows = (
        db.session.query(UserLoginLog.user_id)
        .filter(
            UserLoginLog.user_id.in_(user_ids),
            UserLoginLog.event_type == 'login_success',
        )
        .distinct()
        .all()
    )
    return {int(uid) for (uid,) in rows if uid is not None}


def _dev_act_as_access_by_user(user_ids: list[int]) -> dict[int, str]:
    """Role label per user from two queries, matching the act-as access buckets."""
    if not user_ids:
        return {}
    from collections import defaultdict

    from app.models.rbac import RbacPermission, RbacRole, RbacRolePermission, RbacUserRole

    codes_by_user: dict[int, set[str]] = defaultdict(set)
    try:
        for uid, code in (
            db.session.query(RbacUserRole.user_id, RbacRole.code)
            .join(RbacRole, RbacUserRole.role_id == RbacRole.id)
            .filter(RbacUserRole.user_id.in_(user_ids))
            .all()
        ):
            if uid is not None and code:
                codes_by_user[int(uid)].add(code)
        admin_ids = {
            int(uid)
            for (uid,) in (
                db.session.query(RbacUserRole.user_id)
                .join(RbacRolePermission, RbacUserRole.role_id == RbacRolePermission.role_id)
                .join(RbacPermission, RbacRolePermission.permission_id == RbacPermission.id)
                .filter(
                    RbacUserRole.user_id.in_(user_ids),
                    RbacPermission.code.like('admin.%'),
                )
                .distinct()
                .all()
            )
            if uid is not None
        }
    except Exception as exc:
        current_app.logger.debug("Dev act-as role labels failed: %s", exc)
        return {}

    labels: dict[int, str] = {}
    for uid in user_ids:
        codes = codes_by_user.get(uid, set())
        if 'system_manager' in codes:
            access = 'system_manager'
        elif uid in admin_ids or 'admin_core' in codes or any(code.startswith('admin_') for code in codes):
            access = 'admin'
        elif 'assignment_editor_submitter' in codes:
            access = 'focal_point'
        else:
            access = 'user'
        labels[uid] = access
    return labels


def _get_dev_act_as_users() -> list[dict]:
    """Every active account, for the gated local dev act-as search.

    The login page does not render this list. Search results are returned only when
    development, DEBUG, a loopback request, and DEV_ACT_AS_ALL_USERS all hold.
    Accounts with no real sign-in are marked so pre-added users stay visible.
    """
    users = (
        User.query.filter(User.active.is_(True))
        .order_by(User.name, User.email)
        .all()
    )
    user_ids = [user.id for user in users]
    registered_ids = _registered_user_ids(user_ids)
    access_by_user = _dev_act_as_access_by_user(user_ids)
    result = []
    for user in users:
        access = access_by_user.get(user.id, 'user')
        result.append({
            'id': user.id,
            'email': user.email,
            'name': user.name or user.email,
            'access_level': access,
            'access_label': _DEV_ACT_AS_ACCESS_LABELS.get(access, access),
            'registered': user.id in registered_ids,
        })
    return result


def _search_dev_act_as_users(query: str, limit: int = 8) -> list[dict]:
    """Active accounts whose name or email contains ``query``. Empty when ``query`` is short."""
    term = (query or "").strip()
    if len(term) < 2:
        return []
    from sqlalchemy import or_

    from app.utils.database.sql_utils import ilike_contains

    users = (
        User.query.filter(User.active.is_(True))
        .filter(or_(
            ilike_contains(User.name, term),
            ilike_contains(User.email, term),
        ))
        .order_by(User.name, User.email)
        .limit(limit)
        .all()
    )
    if not users:
        return []
    user_ids = [user.id for user in users]
    registered_ids = _registered_user_ids(user_ids)
    access_by_user = _dev_act_as_access_by_user(user_ids)
    result = []
    for user in users:
        access = access_by_user.get(user.id, "user")
        result.append({
            "id": user.id,
            "email": user.email,
            "name": user.name or user.email,
            "access_label": _DEV_ACT_AS_ACCESS_LABELS.get(access, access),
            "registered": user.id in registered_ids,
        })
    return result


def _dev_preset_email(preset: str) -> str | None:
    """Return the expected test-account e-mail for a preset key, or None."""
    from app.utils.organization.organization_helpers import get_org_email_domain
    domain = get_org_email_domain()
    return {
        'sys_manager': f'test_sys@{domain}',
        'admin': f'test_admin@{domain}',
        'focal': f'test_focal@{domain}',
    }.get((preset or '').strip().lower())


def _resolve_dev_act_as_preset(preset: str):
    """Resolve a preset key (sys_manager, admin, focal) to the named test User.

    SECURITY: Only resolves to the explicitly-seeded test accounts
    (test_sys@…, test_admin@…, test_focal@…).  There is intentionally NO
    fallback to "first user with that RBAC role" — that path would silently
    return a real production account when a prod DB is restored to dev.

    If the test account does not exist yet, create_default_data is called once
    to seed all three test users, and then the lookup is retried.
    """
    email = _dev_preset_email(preset)
    if not email:
        return None

    user = User.query.filter_by(email=email, active=True).first()
    if user:
        return user

    # Test user missing — seed all test accounts, then retry once.
    try:
        from app.runtime.seeding import create_default_data
        current_app.logger.info(
            "Dev act-as: test user '%s' not found — running create_default_data to seed test accounts.",
            email,
        )
        create_default_data(current_app._get_current_object())
    except Exception as exc:
        current_app.logger.warning("Dev act-as: seeding failed: %s", exc, exc_info=True)

    return User.query.filter_by(email=email, active=True).first()


def _complete_dev_act_as_login(user: User) -> None:
    """Establish a session for a dev-only act-as login."""
    session.clear()

    session_id = str(uuid.uuid4())
    session['session_id'] = session_id
    session['session_start'] = utcnow().isoformat()
    session['last_activity'] = utcnow().isoformat()
    session.permanent = True
    session['dev_act_as'] = True

    login_user(user)
    from app.i18n import seed_session_language_from_user

    seed_session_language_from_user(user)

    if not (user.title and user.title.strip()):
        session['prompt_profile_completion'] = True

    log_login_attempt(
        user.email, success=True, user=user, session_id=session_id, dev_act_as=True,
    )
    client_info = get_client_info()
    end_other_active_sessions_for_device(
        user.id, client_info['ip_address'], client_info.get('browser'), client_info.get('device_type'),
    )
    start_user_session(user, session_id)
    log_user_activity(
        activity_type='login',
        description=f'Dev act-as login as {user.email}',
        context_data={
            'user_id': user.id,
            'session_id': session_id,
            'auth_method': 'dev_act_as',
        },
    )


def _login_page_context(
    *,
    form,
    register_form,
    forgot_form,
    open_modal: str = '',
    title: str | None = None,
    **extra,
) -> dict:
    flask_config = _flask_config_name()
    # require_loopback=True so the UI is never rendered from a non-local IP
    # even when FLASK_CONFIG=development is deployed on a reachable host.
    dev_enabled = _is_dev_act_as_enabled(require_loopback=True)
    ctx = {
        'form': form,
        'register_form': register_form,
        'forgot_form': forgot_form,
        'open_modal': open_modal,
        'flask_config': flask_config,
        'test_passwords': _get_test_passwords(),
        'dev_act_as_enabled': dev_enabled,
        'dev_act_as_all_users': dev_enabled and _dev_act_as_all_users_enabled(),
    }
    if title is not None:
        ctx['title'] = title
    ctx.update(extra)
    return ctx


@bp.route("/login/dev-act-as", methods=["POST"])
@auth_rate_limit()
def dev_act_as_login():
    # Defence-in-depth layers (all must pass):
    #   1. FLASK_CONFIG must be 'development' or 'default'
    #   2. Flask DEBUG must be True (enforced at startup in __init__.py)
    #   3. Request must be a direct loopback connection (no forwarding headers)
    #   4. CSRF token must be valid (enforced by Flask-WTF globally)
    #   5. Session is wiped before binding the new user (prevents fixation)
    # The HTML panel and all JS are also only rendered when conditions 1-3 hold,
    # so non-dev clients never even receive the form markup or endpoint URL.
    if not _is_dev_act_as_enabled(require_loopback=True):
        abort(404)

    user_id = request.form.get('user_id', type=int)
    preset = (request.form.get('preset') or '').strip().lower()

    user = None
    # Preset buttons send name="preset"; honor that before a stale/empty user_id field.
    if preset:
        user = _resolve_dev_act_as_preset(preset)
    if not user and user_id:
        # Presets stay available without this flag. Accepting any active id while the
        # directory is hidden would only conceal the ids.
        if _dev_act_as_all_users_enabled():
            candidate = User.query.filter_by(id=user_id, active=True).first()
            if candidate:
                user = candidate
        else:
            flash(_("Choosing a specific account is turned off. Use a role preset."), "warning")
            next_page = request.form.get('next')
            if next_page and is_safe_redirect_url(next_page):
                return redirect(url_for("auth.login", next=next_page))
            return redirect(url_for("auth.login"))

    if not user:
        if preset:
            # Preset resolution failed even after auto-seeding — tell the developer.
            expected_email = _dev_preset_email(preset)
            if expected_email:
                flash(
                    f"Dev act-as: test account '{expected_email}' could not be found or created. "
                    "Run 'flask seed-test-data' to seed test accounts, then try again.",
                    "warning",
                )
            else:
                flash(f"Dev act-as: unknown preset '{preset}'.", "warning")
        else:
            flash(_("User not found."), "warning")
        next_page = request.form.get('next')
        if next_page and is_safe_redirect_url(next_page):
            return redirect(url_for("auth.login", next=next_page))
        return redirect(url_for("auth.login"))

    _complete_dev_act_as_login(user)
    next_page = request.form.get('next') or request.args.get('next')
    return safe_redirect(next_page, default_route='main.dashboard')


@bp.route("/login/dev-act-as/users", methods=["GET"])
@auth_rate_limit()
def dev_act_as_user_search():
    """Short name/email matches for the local Act as search. Not a full directory."""
    if not _is_dev_act_as_enabled(require_loopback=True) or not _dev_act_as_all_users_enabled():
        abort(404)
    return json_ok(users=_search_dev_act_as_users(request.args.get("q") or ""))


@bp.route("/login", methods=["GET", "POST"])
@auth_rate_limit()
def login():
    if current_user.is_authenticated:
        # If already authenticated, respect the 'next' parameter if provided
        next_page = request.args.get('next')
        if next_page and is_safe_redirect_url(next_page):
            return redirect(next_page)
        return redirect(url_for("main.dashboard")) # Redirect if already logged in

    # Sent here by the CSRF handler when a request arrived with no usable
    # session. That path cannot flash (writing a session cookie there would
    # clobber a login cookie the browser still holds), so it asks for the
    # notice via the query string instead.
    if request.method == "GET" and request.args.get('session_expired'):
        flash(_("Your session has expired."), "warning")

    form = LoginForm()
    register_form = RegisterForm()
    forgot_form = ForgotPasswordForm()
    if form.validate_on_submit():
        submitted_email = (form.email.data or '').strip().lower()
        submitted_password = form.password.data or ''
        from app.services import UserService
        user = UserService.get_by_email(submitted_email)

        flask_config = _flask_config_name()
        is_development = flask_config in ('development', 'default')

        # SECURITY: Block all test-prefixed and sys-manager accounts outside development.
        _local_part = submitted_email.split('@')[0] if '@' in submitted_email else ''
        _is_test_email = (
            _local_part.startswith('test_')
            or _local_part == 'sys-manager'
        )
        if _is_test_email and not is_development:
            current_app.logger.warning(
                "SECURITY: Blocked test-user login attempt (%s) in %s environment.",
                submitted_email, flask_config,
            )
            log_login_attempt(submitted_email, success=False, failure_reason='test_user_blocked')
            flash(_("Invalid email or password."), "warning")
            return render_template(
                "auth/login.html",
                **_login_page_context(
                    form=form,
                    register_form=register_form,
                    forgot_form=forgot_form,
                    open_modal='',
                ),
            )
        # Re-fetch user after potential creation/update
        from app.services import UserService
        try:
            user = UserService.get_by_email(submitted_email)
        except Exception as e:
            current_app.logger.error(f"Error fetching user after login attempt: {e}", exc_info=True)
            user = None

        if _is_account_locked_out(submitted_email, privileged=_user_is_privileged(user)):
            log_login_attempt(submitted_email, success=False, failure_reason='account_locked')
            flash(_("Too many failed login attempts. Please try again later."), "warning")
            return render_template(
                "auth/login.html",
                **_login_page_context(
                    form=form,
                    register_form=register_form,
                    forgot_form=forgot_form,
                    open_modal='',
                ),
            )

        failure_reason = None

        if user is None:
            burn_password_check(submitted_password)
        password_ok = bool(user and user.check_password(submitted_password))

        if not user:
            failure_reason = 'user_not_found'
        elif not password_ok:
            failure_reason = 'wrong_password'
        if not password_ok:
            record_login_failure(submitted_email)

        # If the account is deactivated, refuse login and show a clear message (only when identity is confirmed).
        if user and not user.is_active:
            if password_ok:
                # Confirmed identity -> inform the user and flag for admin review
                record_login_failure(submitted_email)
                log_login_attempt(submitted_email, success=False, failure_reason='account_disabled')
                _flag_deactivated_account_login_attempt(
                    user=user,
                    auth_method='password',
                    email=submitted_email,
                    password_verified=True,
                )
                flash(_("Your account is deactivated. Please contact an administrator to reactivate it."), "warning")
            else:
                # Avoid user enumeration: keep messaging generic if password is not verified
                log_login_attempt(submitted_email, success=False, failure_reason=failure_reason)
                flash(_("Invalid email or password."), "warning")
            return render_template(
                "auth/login.html",
                **_login_page_context(
                    form=form,
                    register_form=register_form,
                    forgot_form=forgot_form,
                    open_modal='',
                ),
            )

        if user and password_ok:
            clear_login_failures(submitted_email)
            # Prevent session fixation: clear pre-auth session data before binding user
            session.clear()

            session_id = str(uuid.uuid4())
            session['session_id'] = session_id
            session['session_start'] = utcnow().isoformat()
            session['last_activity'] = utcnow().isoformat()
            session.permanent = True

            login_user(user)
            from app.i18n import seed_session_language_from_user

            seed_session_language_from_user(user)

            # Flag incomplete profile so the dashboard shows a completion modal
            if not (user.title and user.title.strip()):
                session['prompt_profile_completion'] = True

            # Log successful login
            log_login_attempt(user.email, success=True, user=user, session_id=session_id)

            # End any other still-active session on this same device (stale tab, second
            # profile, etc.) so re-authenticating doesn't leave duplicate active rows.
            client_info = get_client_info()
            end_other_active_sessions_for_device(
                user.id, client_info['ip_address'], client_info.get('browser'), client_info.get('device_type'),
            )

            # Start session tracking
            start_user_session(user, session_id)

            # Log the login activity
            log_user_activity(
                activity_type='login',
                description=f'User {user.email} logged in successfully',
                context_data={
                    'user_id': user.id,
                    'session_id': session_id
                }
            )

            # Securely redirect to the intended page or dashboard (next can come from URL or form)
            next_page = request.args.get('next') or request.form.get('next')
            if current_app.debug and next_page:
                current_app.logger.debug(f"Login redirect: next_page={next_page}")

            # Use safe redirect utility to prevent open redirect vulnerabilities
            return safe_redirect(next_page, default_route='main.dashboard')

        else:
            # Log failed login attempt with specific reason
            log_login_attempt(form.email.data, success=False, failure_reason=failure_reason)
            flash(_("Invalid email or password."), "warning")

    return render_template(
        "auth/login.html",
        **_login_page_context(
            form=form,
            register_form=register_form,
            forgot_form=forgot_form,
            title="Login",
        ),
    )

# ===== Azure AD B2C (OIDC) Integration =====
def _b2c_get_required_config() -> dict | None:
    """Fetch required Azure B2C config from Flask config/env.
    Returns None if anything important is missing.
    """
    tenant = current_app.config.get("AZURE_B2C_TENANT")  # e.g. ifrcorgb2cprod.onmicrosoft.com
    policy = current_app.config.get("AZURE_B2C_POLICY")  # e.g. B2C_1A_PROD_MASTER_SIGNUP_SIGNIN
    client_id = current_app.config.get("AZURE_B2C_CLIENT_ID")
    client_secret = current_app.config.get("AZURE_B2C_CLIENT_SECRET")
    redirect_uri = current_app.config.get("AZURE_B2C_REDIRECT_URI") or url_for("auth.azure_callback", _external=True)
    scope = current_app.config.get("AZURE_B2C_SCOPE", "openid email profile")
    if not (tenant and policy and client_id and client_secret and redirect_uri):
        return None
    return {
        "tenant": tenant,
        "policy": policy,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "scope": scope,
    }

def _b2c_metadata(tenant: str, policy: str) -> dict:
    """Discovery document (cached 1 h; required keys validated, see ``oidc_cache``)."""
    from app.utils.auth.oidc_cache import get_oidc_metadata

    subdomain = tenant.split(".")[0]
    metadata_url = f"https://{subdomain}.b2clogin.com/{tenant}/{policy}/v2.0/.well-known/openid-configuration"
    return get_oidc_metadata(metadata_url)

def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64).replace("_", "-").replace(".", "-")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge

def _decode_jwt_payload_unverified(id_token: str) -> dict | None:
    try:
        parts = id_token.split(".")
        if len(parts) < 2:
            return None
        payload_b64 = parts[1]
        # add padding
        padding = "=" * (-len(payload_b64) % 4)
        decoded = base64.urlsafe_b64decode(payload_b64 + padding)
        return json.loads(decoded)
    except Exception as e:
        current_app.logger.debug("JWT payload decode failed: %s", e)
        return None

def _verify_and_decode_id_token(id_token: str, meta: dict, audience: str, expected_nonce: str | None) -> dict | None:
    """Verify the B2C ID token (signature, iss, aud, exp, nonce). ``None`` means reject.

    The nonce is mandatory: a missing server-side nonce or a token without a matching
    ``nonce`` claim is a failure, never a pass. Every failure is logged at WARNING.
    """
    from app.utils.auth.oidc_cache import OidcMetadataError, get_signing_key

    if not expected_nonce:
        current_app.logger.warning("SECURITY: B2C ID token rejected: no server-side nonce to compare")
        return None
    try:
        jwks_uri = meta.get('jwks_uri')
        issuer = meta.get('issuer')
        if not jwks_uri or not issuer:
            current_app.logger.warning("SECURITY: B2C ID token rejected: metadata lacks jwks_uri/issuer")
            return None
        kid = jwt.get_unverified_header(id_token).get('kid')
        public_key = get_signing_key(jwks_uri, kid) if kid else None
        if public_key is None:
            current_app.logger.warning("SECURITY: B2C ID token rejected: signing key (kid) not found in JWKS")
            return None
        decoded = jwt.decode(
            id_token,
            key=public_key,
            algorithms=["RS256"],
            audience=audience,
            issuer=issuer,
            leeway=60,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except (jwt.PyJWTError, OidcMetadataError, requests.RequestException, ValueError) as e:
        current_app.logger.warning("SECURITY: B2C ID token verification failed: %s: %s", type(e).__name__, e)
        return None
    token_nonce = decoded.get('nonce')
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
        current_app.logger.warning("SECURITY: B2C ID token rejected: nonce missing or mismatched")
        return None
    return decoded

def _mobile_oauth_redirect(user, session_id, code_challenge):
    """Hand a completed mobile Azure sign-in back to the app via its ``humdatabank://`` scheme.

    Current apps send a PKCE ``code_challenge`` and receive a single-use code they redeem at
    ``POST /api/mobile/v1/auth/oauth/exchange``; no JWT ever appears in the URL. Builds that
    predate the code flow send no challenge and still get tokens in the URL while
    ``MOBILE_OAUTH_ALLOW_LEGACY_TOKEN_DEEP_LINK`` is on (deprecated).
    """
    from urllib.parse import urlencode as _urlencode

    from app.utils.auth.auth_state import AuthStateUnavailable
    from app.utils.mobile.mobile_jwt import issue_token_pair
    from app.utils.mobile.mobile_oauth_code import create_oauth_code

    session_id = session_id or session.get('session_id') or secrets.token_urlsafe(16)

    if code_challenge:
        try:
            code = create_oauth_code(user.id, session_id, code_challenge)
        except AuthStateUnavailable:
            return redirect("humdatabank://oauth-error?" + _urlencode({"error": "temporarily_unavailable"}))
        current_app.logger.info("Mobile OAuth: issued single-use code for user %s", user.id)
        return redirect("humdatabank://oauth-success?" + _urlencode({"code": code}))

    if not current_app.config.get("MOBILE_OAUTH_ALLOW_LEGACY_TOKEN_DEEP_LINK"):
        current_app.logger.warning("Mobile OAuth: request without code_challenge rejected (legacy deep link disabled)")
        return redirect("humdatabank://oauth-error?" + _urlencode({"error": "app_update_required"}))

    current_app.logger.warning(
        "DEPRECATED: Mobile OAuth delivered JWTs in the deep-link query string for user %s "
        "(app build without PKCE code flow).", user.id,
    )
    tokens = issue_token_pair(user.id, session_id=session_id)
    return redirect(
        "humdatabank://oauth-success?"
        + _urlencode({
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "expires_in": tokens["expires_in"],
        })
    )


@bp.route("/login/azure")
def azure_login():
    if current_user.is_authenticated:
        if request.args.get("mobile_return_scheme") == "humdatabank":
            # Mobile Chrome Custom Tab OAuth flow.
            #
            # Do NOT short-circuit to _mobile_oauth_redirect here.
            # Chrome Custom Tabs share the system-browser cookie store.  When
            # the user logs out of the mobile app the JWT tokens are cleared
            # locally, but the Flask session cookie that was written during the
            # previous Azure OAuth flow is STILL alive in Chrome's store.  If
            # we honour that stale session and issue fresh JWTs immediately the
            # user never has to re-authenticate with Azure after logging out.
            #
            # Fix: clear the web session now so the browser receives a cleared
            # Set-Cookie in this response.  Subsequent requests in the same CCT
            # tab (Azure redirect → callback) will carry the new empty cookie,
            # causing `current_user.is_authenticated` to be False at callback
            # time, and the full Azure auth code exchange will proceed normally.
            current_app.logger.info(
                "Mobile OAuth: clearing stale web session for user %s before Azure redirect",
                current_user.id,
            )
            logout_user()
            session.clear()
            session.modified = True
            # Fall through to the Azure authorisation redirect below.
        else:
            return redirect(url_for("main.dashboard"))

    cfg = _b2c_get_required_config()
    if not cfg:
        flash("Azure login is not configured. Please set AZURE_B2C_* settings.", "warning")
        return redirect(url_for("auth.login"))

    try:
        meta = _b2c_metadata(cfg["tenant"], cfg["policy"])
    except Exception as e:
        current_app.logger.warning("Azure B2C metadata fetch failed: %s", e)
        flash("Azure login is temporarily unavailable.", "danger")
        return redirect(url_for("auth.login"))

    verifier, challenge = _generate_pkce_pair()
    nonce = secrets.token_urlsafe(16)

    next_url = request.args.get("next")
    if not (next_url and is_safe_redirect_url(next_url)):
        next_url = None

    # Mobile app (Chrome Custom Tabs) passes this to request JWT token delivery
    # via a deep link instead of relying on the session cookie.
    is_mobile_oauth = request.args.get("mobile_return_scheme") == "humdatabank"
    app_code_challenge = None
    if is_mobile_oauth:
        from app.utils.mobile.mobile_oauth_code import is_valid_code_challenge

        candidate = (request.args.get("app_code_challenge") or "").strip()
        method = (request.args.get("app_code_challenge_method") or "S256").strip()
        if candidate and method == "S256" and is_valid_code_challenge(candidate):
            app_code_challenge = candidate
        elif candidate or not current_app.config.get("MOBILE_OAUTH_ALLOW_LEGACY_TOKEN_DEEP_LINK"):
            current_app.logger.warning("Mobile OAuth start rejected: missing or invalid app_code_challenge")
            return redirect("humdatabank://oauth-error?" + urlencode({"error": "invalid_request"}))

    # The PKCE verifier, nonce and hand-off data stay on the server (shared auth-state
    # store, so any worker can finish the callback). B2C only sees an opaque, single-use
    # state; a cookie binds it to this browser (see app.utils.auth.b2c_state).
    from app.utils.auth.auth_state import AuthStateUnavailable
    from app.utils.auth.b2c_state import B2C_BIND_COOKIE, create_b2c_state, state_ttl_seconds

    try:
        state, bind_secret = create_b2c_state(
            verifier=verifier,
            nonce=nonce,
            next_url=next_url,
            mobile=is_mobile_oauth,
            app_code_challenge=app_code_challenge,
        )
    except AuthStateUnavailable:
        current_app.logger.error("Azure login aborted: shared auth-state store unavailable")
        if is_mobile_oauth:
            return redirect("humdatabank://oauth-error?" + urlencode({"error": "temporarily_unavailable"}))
        flash(_("Azure login is temporarily unavailable."), "danger")
        return redirect(url_for("auth.login"))

    auth_url = meta.get("authorization_endpoint")
    if not auth_url:
        current_app.logger.error("Azure B2C metadata has no authorization_endpoint")
        flash(_("Azure login is temporarily unavailable."), "danger")
        return redirect(url_for("auth.login"))
    params = {
        "client_id": cfg["client_id"],
        "response_type": "code",
        "redirect_uri": cfg["redirect_uri"],
        "response_mode": "query",
        "scope": cfg["scope"],
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    # Force re-authentication for mobile flows so that logging out of the app
    # actually requires the user to sign in with Azure again.  Chrome Custom
    # Tabs share the system browser's cookie store, so without this the B2C SSO
    # session silently re-authenticates the user after a mobile logout.
    if is_mobile_oauth:
        params["prompt"] = "login"
    response = redirect(f"{auth_url}?{urlencode(params)}")
    response.set_cookie(
        B2C_BIND_COOKIE,
        bind_secret,
        max_age=state_ttl_seconds(),
        path=urlparse(url_for("auth.azure_callback")).path,
        secure=bool(request.is_secure or current_app.config.get("SESSION_COOKIE_SECURE")),
        httponly=True,
        samesite="Lax",
    )
    return response

@bp.route("/auth/azure/callback", methods=["GET", "POST"])
@csrf.exempt
def azure_callback():
    # CSRF-exempt by necessity (cross-site redirect from B2C). The single-use,
    # browser-bound ``state`` below is the request-forgery protection.
    from flask import after_this_request

    from app.utils.auth.b2c_state import B2C_BIND_COOKIE, STATUS_UNAVAILABLE, consume_b2c_state

    callback_path = urlparse(url_for("auth.azure_callback")).path

    @after_this_request
    def _drop_bind_cookie(response):
        if request.cookies.get(B2C_BIND_COOKIE):
            response.delete_cookie(B2C_BIND_COOKIE, path=callback_path)
        return response

    if current_user.is_authenticated:
        # Chrome Custom Tabs carries the web session cookie, so an already-logged-in
        # user hits this early-exit and never receives the deep-link code. Validate and
        # consume the state to learn whether this is a mobile flow.
        _state_param = request.values.get("state")
        if _state_param:
            _peek = consume_b2c_state(_state_param, request.cookies.get(B2C_BIND_COOKIE))
            # SECURITY: the hand-off issues a code for the *current web user*, so the state
            # must be bound to this browser. An unbound mobile state (one an attacker can
            # create for themselves via /login/azure) must never mint a code for someone
            # else's session.
            if _peek.ok and _peek.mobile and not _peek.bound:
                current_app.logger.warning(
                    "SECURITY: mobile OAuth hand-off refused for authenticated user %s: state not bound to this browser",
                    current_user.id,
                )
            if _peek.ok and _peek.mobile and _peek.bound:
                try:
                    return _mobile_oauth_redirect(
                        current_user, session.get('session_id'), _peek.app_code_challenge,
                    )
                except Exception as e:
                    current_app.logger.error(
                        "Mobile OAuth (already-authed callback): hand-off failed: %s", e, exc_info=True
                    )
        return redirect(url_for("main.dashboard"))

    cfg = _b2c_get_required_config()
    if not cfg:
        flash("Azure login is not configured. Please set AZURE_B2C_* settings.", "warning")
        return redirect(url_for("auth.login"))

    # Handle error from B2C (may arrive via GET query or POST form_post)
    error = request.values.get("error")
    error_description = request.values.get("error_description")
    if error:
        # User canceled from B2C UI — silently return them to login
        if error_description and "AADB2C90091" in error_description:
            return redirect(url_for("auth.login"))
        current_app.logger.warning(
            "Azure B2C auth error: %s — %s", error, error_description or "(no description)"
        )
        flash(
            _(
                "Oops, something went wrong! We weren't able to complete your sign-in. "
                "Please try again or contact support if the problem continues."
            ),
            "danger",
        )
        return redirect(url_for("auth.login"))

    code = request.values.get("code")
    state = request.values.get("state")
    if not code or not state:
        flash(_("Invalid Azure callback."), "warning")
        return redirect(url_for("auth.login"))

    # Single-use, browser-bound state held server-side (verifier/nonce never leave it).
    state_result = consume_b2c_state(state, request.cookies.get(B2C_BIND_COOKIE))
    if state_result.status == STATUS_UNAVAILABLE:
        flash(_("Azure login is temporarily unavailable."), "danger")
        return redirect(url_for("auth.login"))
    if not state_result.ok:
        current_app.logger.warning("SECURITY: Azure callback rejected: %s", state_result.reason)
        flash(_("Login session expired or invalid. Please try signing in again."), "warning")
        return redirect(url_for("auth.login"))
    verifier = state_result.verifier
    nonce = state_result.nonce
    next_page_from_state = state_result.next_url
    _mobile_oauth = state_result.mobile  # True when the mobile app started this flow
    _app_code_challenge = state_result.app_code_challenge

    _nonce_for_verify = nonce
    try:
        meta = _b2c_metadata(cfg["tenant"], cfg["policy"])  # token endpoint, userinfo, etc.
    except Exception as e:
        # Fail closed: no metadata means no token exchange.
        current_app.logger.warning("Azure B2C metadata fetch failed (callback): %s", e)
        flash("Azure login is temporarily unavailable.", "danger")
        return redirect(url_for("auth.login"))
    token_endpoint = meta.get("token_endpoint")
    if not token_endpoint:
        current_app.logger.error("Azure B2C metadata has no token_endpoint")
        flash("Azure login is temporarily unavailable.", "danger")
        return redirect(url_for("auth.login"))

    token_data = {
        "grant_type": "authorization_code",
        "client_id": cfg["client_id"],
        "code": code,
        "redirect_uri": cfg["redirect_uri"],
        "client_secret": cfg["client_secret"],
        "code_verifier": verifier,
    }
    try:
        tr = requests.post(token_endpoint, data=token_data, timeout=10)
        tr.raise_for_status()
        tokens = tr.json()
    except Exception as e:
        # Fail closed on any transport/parse problem; the response body is never logged.
        current_app.logger.warning("Azure token exchange failed: %s", type(e).__name__)
        flash(_("Could not complete Azure sign-in."), "danger")
        return redirect(url_for("auth.login"))

    # The ID token is mandatory: identity comes only from a verified, nonce-bound token,
    # never from an unauthenticated userinfo response.
    id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
    access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
    if not id_token:
        current_app.logger.warning("SECURITY: Azure B2C token response has no id_token — rejecting login")
        flash("Login failed: identity token could not be verified. Please try again.", "danger")
        return redirect(url_for("auth.login"))
    claims = _verify_and_decode_id_token(id_token, meta, cfg["client_id"], _nonce_for_verify)
    if not claims:
        current_app.logger.warning(
            "SECURITY: Azure B2C ID token verification failed — rejecting login. "
            "Check JWKS endpoint, client_id, and nonce configuration."
        )
        flash("Login failed: identity token could not be verified. Please try again.", "danger")
        return redirect(url_for("auth.login"))

    # Claim names only: values (email, name, ...) are personal data and stay out of the logs.
    current_app.logger.debug("Azure B2C ID token claim names: %s", sorted(claims.keys()))

    _email_verified = claims.get("email_verified")
    _verified_true = _email_verified is True or (
        isinstance(_email_verified, str) and _email_verified.strip().lower() == "true"
    )
    _verified_false = _email_verified in (False, 0) or (
        isinstance(_email_verified, str) and _email_verified.strip().lower() == "false"
    )
    _require_verified = current_app.config.get("AZURE_B2C_REQUIRE_EMAIL_VERIFIED", False)
    if isinstance(_require_verified, str):
        _require_verified = _require_verified.strip().lower() in {"1", "true", "yes", "on"}
    if _verified_false or (_require_verified and not _verified_true):
        current_app.logger.warning(
            "SECURITY: Azure B2C login rejected: email_verified is %s",
            "false" if _verified_false else "missing (AZURE_B2C_REQUIRE_EMAIL_VERIFIED is on)",
        )
        flash(_("Your email address has not been verified."), "danger")
        return redirect(url_for("auth.login"))

    email = claims.get("email") or claims.get("preferred_username")
    display_name = claims.get("name")
    given_name = claims.get("given_name")
    family_name = claims.get("family_name")
    sub = claims.get("sub")
    current_app.logger.info("Extracted identity from ID token (email present=%s)", bool(email))

    # Userinfo may fill in a missing email, but only for the same subject as the verified ID token.
    if not email and access_token and meta.get("userinfo_endpoint"):
        try:
            ur = requests.get(meta.get("userinfo_endpoint"), headers={"Authorization": f"Bearer {access_token}"}, timeout=10)
            if ur.ok:
                ui = ur.json()
                if isinstance(ui, dict) and ui.get("sub") == sub:
                    email = ui.get("email") or ui.get("preferred_username")
                    display_name = display_name or ui.get("name")
                    given_name = given_name or ui.get("given_name")
                    family_name = family_name or ui.get("family_name")
                else:
                    current_app.logger.warning("SECURITY: userinfo subject does not match the ID token; ignoring it")
            else:
                current_app.logger.warning("Userinfo endpoint returned status %s", ur.status_code)
        except Exception as e:
            current_app.logger.warning("Error fetching userinfo: %s", type(e).__name__)

    if not email:
        current_app.logger.error("Could not retrieve email from Azure B2C")
        flash(_("We could not retrieve your email from Azure."), "danger")
        return redirect(url_for("auth.login"))

    submitted_email = email.strip().lower()
    current_app.logger.info("Processing Azure login (user id will be logged after lookup)")
    from app.services import UserService
    user = UserService.get_by_email(submitted_email)

    if not user and not _b2c_auto_provision_enabled():
        # Operators who pre-create accounts can turn off just-in-time provisioning. The
        # default (on) relies on the B2C policy itself controlling who may sign up and on
        # its email verification (see docs/setup/security.md).
        current_app.logger.warning("Azure B2C login refused: no local account and auto-provisioning is off")
        flash(_("No account exists for this sign-in. Please contact an administrator."), "warning")
        return redirect(url_for("auth.login"))

    if not user:
        # Create a minimal user (RBAC-only)
        current_app.logger.info("Creating new user account from Azure login")
        user = User(email=submitted_email)
        # Derive a sensible name if available
        if display_name:
            user.name = display_name
        elif given_name or family_name:
            user.name = f"{(given_name or '').strip()} {(family_name or '').strip()}".strip()
        # Persist the language the user was browsing in so that session.clear()
        # (called below to prevent session fixation) does not erase their preference.
        # This ensures welcome notifications and future emails render in their language.
        _reg_lang = session.get('language')
        if _reg_lang:
            from app.i18n import resolve_supported_language
            _resolved_lang = resolve_supported_language(_reg_lang)
            if _resolved_lang:
                user.preferred_language = _resolved_lang
        db.session.add(user)
        try:
            db.session.flush()
            current_app.logger.info(f"Successfully created user {user.id}")
            # Assign baseline RBAC role (best-effort)
            try:
                from app.models.rbac import RbacRole, RbacUserRole
                fp_role = RbacRole.query.filter_by(code="assignment_editor_submitter").first()
                if not fp_role:
                    fp_role = RbacRole(code="assignment_editor_submitter", name="Assignment Editor & Submitter", description="Can enter data and submit assignments.")
                    db.session.add(fp_role)
                    db.session.flush()
                exists = RbacUserRole.query.filter_by(user_id=user.id, role_id=fp_role.id).first()
                if not exists:
                    db.session.add(RbacUserRole(user_id=user.id, role_id=fp_role.id))
                    db.session.flush()
            except Exception as e:
                current_app.logger.warning(f"RBAC: could not assign default role for Azure-created user: {e}", exc_info=True)
            try:
                log_user_activity_for_user(
                    user.id,
                    'account_created',
                    'User account auto-created via Azure AD B2C login',
                    {
                        'email': user.email,
                        'source': 'azure_b2c',
                        'display_name': display_name
                    }
                )
            except Exception as e:
                current_app.logger.warning(f"Failed to log user activity: {e}", exc_info=True)

            # Send welcome email
            try:
                from app.services.email.service import send_welcome_email
                send_welcome_email(user)
            except Exception as e:
                current_app.logger.error(f"Failed to send welcome email to {user.email}: {e}", exc_info=True)
                # Don't fail user creation if email fails
        except IntegrityError as e:
            request_transaction_rollback()
            # After a DB dump/restore, sequences can be behind so INSERT gets duplicate key.
            # Reset the user sequence so future signups work, then re-fetch by email and proceed.
            from app.utils.database.sequence_utils import reset_user_sequence
            if reset_user_sequence():
                current_app.logger.info("Reset user table sequence after duplicate key (e.g. post-dump).")
            dup_user = UserService.get_by_email(submitted_email)
            if dup_user:
                current_app.logger.info(
                    "User already existed (e.g. sequence out of sync after DB restore), proceeding with login."
                )
                user = dup_user
            else:
                current_app.logger.error(f"Failed to create user from Azure login: {e}", exc_info=True)
                flash(_("Could not create user from Azure login."), "danger")
                return redirect(url_for("auth.login"))
        except Exception as e:
            request_transaction_rollback()
            current_app.logger.error(f"Failed to create user from Azure login: {e}", exc_info=True)
            flash(_("Could not create user from Azure login."), "danger")
            return redirect(url_for("auth.login"))

    # Block deactivated users from logging in via Azure and flag for admin review.
    if user and not user.is_active:
        log_login_attempt(submitted_email, success=False, failure_reason='account_disabled')
        _flag_deactivated_account_login_attempt(
            user=user,
            auth_method='azure_b2c',
            email=submitted_email,
            password_verified=None,
        )
        flash(_("Your account is deactivated. Please contact an administrator to reactivate it."), "warning")
        # Clean PKCE vars (best effort) — both dict-based and legacy single-key
        session.pop('b2c_pending', None)
        session.pop('b2c_code_verifier', None)
        session.pop('b2c_state', None)
        session.pop('b2c_nonce', None)
        return redirect(url_for("auth.login"))

    # SECURITY (login CSRF): a mobile state may legitimately arrive without the browser-binding
    # cookie (Android WebViews drop it), so the browser finishing the flow is not proven to be
    # the one that started it. The app's PKCE code is what binds that hand-off to the device,
    # so for such a callback we never attach the signed-in identity to this browser's cookie
    # session: an attacker feeding a victim their own callback URL must not leave the victim
    # browsing as the attacker.
    _attach_web_session = not (_mobile_oauth and not state_result.bound)
    if not _attach_web_session:
        current_app.logger.info(
            "Azure B2C mobile callback without browser binding: issuing app hand-off only, no web session"
        )

    # Prevent session fixation: clear pre-auth session data before binding user
    if _attach_web_session:
        session.clear()

    from app.services.platform.oauth_callback_guard import resolve_azure_b2c_login_session

    client_info = get_client_info()
    session_id, created_new_session = resolve_azure_b2c_login_session(
        user=user,
        ip_address=client_info['ip_address'],
        browser=client_info.get('browser'),
        device_type=client_info.get('device_type'),
    )
    if _attach_web_session:
        session['session_id'] = session_id
        session['session_start'] = utcnow().isoformat()
        session['last_activity'] = utcnow().isoformat()
        session.permanent = True
    # Do not put the Azure ID token in the Flask cookie session. Browsers
    # silently drop cookies over ~4KB (common on mobile), which looks like
    # "Access denied. Please log in." on the next admin click.
    if id_token:
        from app.utils.auth.session_persistence import store_oauth_logout_hint
        store_oauth_logout_hint(session_id, id_token)

    if _attach_web_session:
        login_user(user)
        from app.i18n import seed_session_language_from_user

        seed_session_language_from_user(user)

        # Flag incomplete profile so the dashboard shows a completion modal
        if not (user.title and user.title.strip()):
            session['prompt_profile_completion'] = True

    # Log successful login (skip analytics when callback was deduplicated)
    if created_new_session:
        with suppress(Exception):
            log_login_attempt(user.email, success=True, user=user, session_id=session_id)
            # resolve_azure_b2c_login_session() only reuses a session started in the
            # last OAUTH_LOGIN_DEDUP_SECONDS (90s) -- beyond that window it reports
            # created_new_session=True even if an older same-device session is still
            # is_active=True. Close that one out now instead of leaving two rows.
            end_other_active_sessions_for_device(
                user.id, client_info['ip_address'], client_info.get('browser'), client_info.get('device_type'),
            )
            start_user_session(user, session_id)
            log_user_activity(
                activity_type='login',
                description=f'User {user.email} logged in via Azure AD B2C',
                context_data={'user_id': user.id, 'session_id': session_id, 'idp': 'azure_b2c'}
            )
    else:
        current_app.logger.info(
            "Azure B2C callback deduplicated for %s — bound cookie to existing session %s",
            user.email,
            session_id[:8],
        )

    # Clean up any legacy single-key PKCE vars left from old deployments
    session.pop('b2c_code_verifier', None)
    session.pop('b2c_state', None)
    session.pop('b2c_nonce', None)
    session.pop('b2c_next', None)

    # Mobile app (Chrome Custom Tabs flow): hand back a single-use code, not the tokens.
    if _mobile_oauth:
        try:
            return _mobile_oauth_redirect(user, session_id, _app_code_challenge)
        except Exception as e:
            current_app.logger.error("Mobile OAuth: hand-off failed: %s", e, exc_info=True)
            if not _attach_web_session:
                # No web session exists to fall back to; do not pretend the sign-in worked.
                flash(_("Could not complete Azure sign-in."), "danger")
                return redirect(url_for("auth.login"))
            # Fall through to normal web redirect as a best-effort fallback

    # Keep the established server-side redirect flow. A 200 "Signing you in"
    # interstitial was previously tried here and reverted because it could
    # bounce users back to /login after an otherwise successful B2C callback.
    return safe_redirect(next_page_from_state, default_route='main.dashboard')

@bp.route("/logout")
@login_required # Ensure user is logged in before logging out
def logout():
    # SECURITY (logout CSRF): this is a GET, and SameSite=Lax still sends the session cookie
    # on cross-site top-level navigations, so any page could log a user out with a link or
    # redirect. Browsers label such requests ``Sec-Fetch-Site: cross-site``; refuse those.
    # Same-origin clicks, typed URLs and bookmarks (``same-origin`` / ``none``) and clients
    # that send no header are unaffected.
    if (request.headers.get('Sec-Fetch-Site') or '').strip().lower() == 'cross-site':
        current_app.logger.warning("SECURITY: cross-site logout request ignored for user %s", current_user.id)
        return redirect(url_for("main.dashboard"))

    # Calculate session duration
    session_duration = None
    _sid = session.get('session_id')
    if 'session_start' in session:
        with suppress(Exception):
            session_start = ensure_utc(datetime.fromisoformat(session['session_start']))
            if session_start is not None:
                session_duration = int((utcnow() - session_start).total_seconds() / 60)

    # Log logout activity
    log_user_activity(
        activity_type='logout',
        description=f'User {current_user.email} logged out',
        context_data={
            'user_id': current_user.id,
            'session_duration_minutes': session_duration
        }
    )

    # Log logout event
    log_logout(current_user, session_duration_minutes=session_duration)

    def _logout_redirect(location: str):
        resp = make_response(redirect(location))
        return clear_mobile_app_embed_cookie(resp)

    # Grab the B2C id_token before wiping the session (needed for id_token_hint).
    # Prefer the server-side hint; fall back to a leftover cookie value from
    # sessions issued before the token was moved out of the Flask cookie.
    from app.utils.auth.session_persistence import pop_oauth_logout_hint
    b2c_id_token = pop_oauth_logout_hint(_sid) or session.get('b2c_id_token')

    # Blacklist the session server-side so a replayed cookie is rejected immediately
    # even across workers and after server restarts (DB fallback in is_session_blacklisted).
    if _sid:
        add_session_to_blacklist(_sid)

    logout_user()

    # Fully wipe the local session so no state survives
    session.clear()

    # On localhost/dev, skip B2C logout: B2C often rejects localhost redirect URIs
    # and requires id_token_hint, which can fail in dev. Just redirect to login.
    post_logout_uri = (
        current_app.config.get("AZURE_B2C_POST_LOGOUT_REDIRECT_URI")
        or url_for("auth.login", _external=True)
    )
    if "localhost" in post_logout_uri or "127.0.0.1" in post_logout_uri:
        current_app.logger.info("B2C logout skipped: localhost/development redirect URI")
        return _logout_redirect(url_for("auth.login"))

    # The hint is optional in OIDC. Policies enforcing EnforceIdTokenHintOnLogout
    # may reject a hintless request, but local logout has already completed.
    cfg = _b2c_get_required_config()
    if cfg:
        try:
            meta = _b2c_metadata(cfg["tenant"], cfg["policy"])
            end_session_endpoint = meta.get("end_session_endpoint")
            if end_session_endpoint:
                params = {
                    'post_logout_redirect_uri': post_logout_uri,
                }
                if isinstance(b2c_id_token, str) and b2c_id_token.strip():
                    params['id_token_hint'] = b2c_id_token
                    current_app.logger.info("B2C logout initiated with id_token_hint")
                else:
                    # client_id identifies the app when no token is supplied
                    # (required for application-isolated SSO).
                    params['client_id'] = cfg["client_id"]
                    current_app.logger.warning(
                        "B2C logout initiated without id_token_hint; policies enforcing "
                        "EnforceIdTokenHintOnLogout may reject the request. Local logout is complete."
                    )
                logout_url = f"{end_session_endpoint}?{urlencode(params)}"
                return _logout_redirect(logout_url)
            current_app.logger.warning("B2C logout skipped: metadata has no end_session_endpoint")
        except Exception:
            # Do not log exception details: they may contain credential-bearing URLs.
            current_app.logger.warning("B2C logout skipped: metadata or logout redirect unavailable")
    else:
        current_app.logger.info("B2C logout skipped: configuration unavailable")

    return _logout_redirect(url_for("auth.login"))

def _generate_reset_token(email: str) -> str | None:
    """
    Generate a password reset token and store it in the database.

    Returns:
        The reset token string, or None if DB storage failed (fail-closed).
    """
    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    token = serializer.dumps(email, salt='password-reset-salt')

    # Store token in database for tracking
    from app.services import UserService
    user = UserService.get_by_email(email)
    if user:
        try:
            # Revoke all existing unused tokens for this user
            PasswordResetToken.revoke_all_user_tokens(user.id)

            # Create new token record
            token_hash = PasswordResetToken.hash_token(token)
            expires_at = utcnow() + timedelta(hours=1)

            reset_token = PasswordResetToken(
                token_hash=token_hash,
                user_id=user.id,
                user_email=email,
                expires_at=expires_at,
                ip_address=get_client_ip(),
                user_agent=request.headers.get('User-Agent', '')[:500]  # Limit length
            )
            db.session.add(reset_token)
            db.session.flush()
        except Exception as e:
            current_app.logger.error(f"Failed to store password reset token: {e}", exc_info=True)
            request_transaction_rollback()
            return None

    return token

def _verify_reset_token(token: str, max_age_seconds: int | None = None) -> tuple[str | None, PasswordResetToken | None]:
    """
    Verify a password reset token and check database for validity.

    Returns:
        Tuple of (email, token_record) or (None, None) if invalid
    """
    if max_age_seconds is None:
        max_age_seconds = PASSWORD_RESET_TOKEN_MAX_AGE_SECONDS
    # First verify the token signature
    serializer = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
    try:
        email = serializer.loads(token, salt='password-reset-salt', max_age=max_age_seconds)
    except (BadSignature, SignatureExpired):
        return None, None

    # Check database for token record
    token_hash = PasswordResetToken.hash_token(token)
    reset_token = PasswordResetToken.query.filter_by(
        token_hash=token_hash,
        user_email=email
    ).first()

    # If no record found, token is invalid (not tracked = invalid)
    if not reset_token:
        current_app.logger.warning("Password reset token not found in database")
        return None, None

    # Check if token is valid (not used, not revoked, not expired)
    if not reset_token.is_valid():
        current_app.logger.warning(
            "Invalid password reset token attempted: used=%s, revoked=%s, expired=%s",
            reset_token.is_used,
            reset_token.is_revoked,
            (utcnow() > ensure_utc(reset_token.expires_at)),
        )
        return None, None

    return email, reset_token

def _send_password_reset_email(recipient_email: str, token: str) -> bool:
    try:
        reset_url = url_for('auth.reset_password', token=token, _external=True)
        org_name = get_organization_name()
        subject = f'{org_name} - Password Reset'
        html = f"""
        <p>Hello,</p>
        <p>You requested a password reset. Click the link below to set a new password. This link is valid for 1 hour.</p>
        <p><a href="{reset_url}">Reset your password</a></p>
        <p>If you did not request this, you can safely ignore this email.</p>
        <p>— {org_name}</p>
        """
        return send_email(
            subject=subject,
            recipients=[recipient_email],
            html=html,
            sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config['MAIL_DEFAULT_SENDER'])
        )
    except Exception as e:
        current_app.logger.warning("Password reset email send failed: %s", e)
        return False

def _registration_neutral_message() -> str:
    return _(
        'Registration request received. If this email was not already registered, your account has been '
        'created and your country access request is pending admin approval. If you already have an '
        'account, please sign in or use "Forgot password".'
    )


@bp.route('/register', methods=['GET', 'POST'])
@rate_limit(
    requests_per_minute=5,
    key_func=lambda: f"register_{get_client_ip()}",
    flash_message='Too many registration attempts. Please wait 60 seconds before trying again.',
    redirect_to='auth.login',
    methods=['POST'],
    shared=True,
)
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = RegisterForm()
    if request.method == 'GET':
        # Prefer modal usage
        return redirect(url_for('auth.login'))
    if is_azure_b2c_configured():
        flash(
            _('Self-service registration is not available. Please sign in with your organization account.'),
            'warning',
        )
        return redirect(url_for('auth.login'))
    # POST
    if form.validate_on_submit():
        from app.services import UserService
        existing = UserService.get_by_email(form.email.data.strip().lower())
        reveal_existing = bool(current_app.config.get('REGISTRATION_REVEAL_EXISTING_EMAIL'))
        if existing and reveal_existing:
            flash(_('An account with this email already exists.'), 'warning')
            return render_template(
                'auth/login.html',
                **_login_page_context(
                    form=LoginForm(),
                    register_form=form,
                    forgot_form=ForgotPasswordForm(),
                    open_modal='register',
                    title='Login',
                ),
            )
        # Server-side password strength validation
        is_valid, validation_errors = validate_password_strength(
            form.password.data,
            user_email=form.email.data.strip().lower(),
            user_name=form.name.data
        )

        if not is_valid:
            for error in validation_errors:
                flash(error, 'warning')
            flask_config = _flask_config_name()
            return render_template(
                'auth/login.html',
                **_login_page_context(
                    form=LoginForm(),
                    register_form=form,
                    forgot_form=ForgotPasswordForm(),
                    open_modal='register',
                    title='Login',
                ),
            )

        user = User(email=form.email.data.strip().lower(), name=form.name.data or None, title=form.title.data or None)
        user.set_password(form.password.data)
        if existing:
            # Same response and hashing cost as a real sign-up, without revealing the account.
            flash(_registration_neutral_message(), 'success')
            return redirect(url_for('auth.login'))
        db.session.add(user)
        try:
            # Flush to get user.id without committing
            db.session.flush()
            # Assign baseline RBAC role (best-effort)
            try:
                from app.models.rbac import RbacRole, RbacUserRole
                fp_role = RbacRole.query.filter_by(code="assignment_editor_submitter").first()
                if not fp_role:
                    fp_role = RbacRole(code="assignment_editor_submitter", name="Assignment Editor & Submitter", description="Can enter data and submit assignments.")
                    db.session.add(fp_role)
                    db.session.flush()
                exists = RbacUserRole.query.filter_by(user_id=user.id, role_id=fp_role.id).first()
                if not exists:
                    db.session.add(RbacUserRole(user_id=user.id, role_id=fp_role.id))
                    db.session.flush()
            except Exception as e:
                current_app.logger.warning(f"RBAC: could not assign default role for registered user: {e}", exc_info=True)
            # Create a pending country access request for the selected country
            created_access_request_id = None
            with suppress(Exception):
                from app.models import CountryAccessRequest
                requested_country_id = form.requested_country_id.data
                if requested_country_id:
                    access_request = CountryAccessRequest(
                        user_id=user.id,
                        country_id=int(requested_country_id),
                        request_message=form.request_message.data or None,
                        status='pending'
                    )
                    db.session.add(access_request)
                    db.session.flush()
                    created_access_request_id = access_request.id
            db.session.flush()
            if created_access_request_id:
                try:
                    from app.services.email.access_request_confirmation import (
                        queue_access_request_confirmation_email,
                    )
                    queue_access_request_confirmation_email(user.id, [created_access_request_id])
                except Exception:
                    current_app.logger.exception(
                        "Failed to queue country access request confirmation email for %s",
                        user.email,
                    )
            with suppress(Exception):
                log_user_activity_for_user(
                    user.id,
                    'account_created',
                    'User created account via email/password registration',
                    {
                        'email': user.email,
                        'requested_country_id': form.requested_country_id.data,
                        'source': 'self_service_form'
                    }
                )
            if reveal_existing:
                flash(_('Your account has been created. Your country access request is pending admin approval.'), 'success')
            else:
                flash(_registration_neutral_message(), 'success')
            return redirect(url_for('auth.login'))
        except Exception as e:
            current_app.logger.warning("Account registration failed: %s", e, exc_info=True)
            request_transaction_rollback()
            flash(_('Could not create account. Please try again.'), 'danger')
            return render_template(
                'auth/login.html',
                **_login_page_context(
                    form=LoginForm(),
                    register_form=form,
                    forgot_form=ForgotPasswordForm(),
                    open_modal='register',
                    title='Login',
                ),
            )
    # Validation errors
    flash(_('Please correct the highlighted fields and try again.'), 'warning')
    return render_template(
        'auth/login.html',
        **_login_page_context(
            form=LoginForm(),
            register_form=form,
            forgot_form=ForgotPasswordForm(),
            open_modal='register',
            title='Login',
        ),
    )

@bp.route('/register/check-email', methods=['GET'])
@rate_limit(requests_per_minute=10, key_func=lambda: f"check_email_{get_client_ip()}", shared=True)
def check_register_email():
    """
    Optional helper for the registration modal (``REGISTRATION_EMAIL_CHECK_ENABLED``,
    off by default because it is an account-enumeration oracle). Returns JSON:
      { "ok": true, "exists": true|false }
    """
    if not current_app.config.get('REGISTRATION_EMAIL_CHECK_ENABLED'):
        abort(404)
    if is_azure_b2c_configured():
        return json_forbidden('registration_disabled', success=False, ok=False)
    email = (request.args.get('email') or '').strip().lower()
    if not email:
        return json_bad_request('missing_email', ok=False)
    from app.services import UserService
    exists = UserService.exists(email)
    return json_ok(ok=True, exists=exists)

@bp.route('/forgot-password', methods=['GET', 'POST'])
@password_reset_rate_limit()
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = ForgotPasswordForm()
    if request.method == 'GET':
        # Prefer modal usage
        return redirect(url_for('auth.login'))
    # POST
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        from app.services import UserService
        user = UserService.get_by_email(email)
        # Always show success to avoid revealing account existence
        if user:
            skip_reset = is_azure_b2c_configured() and not user.password_hash
            if not skip_reset:
                token = _generate_reset_token(email)
                if token is None:
                    flash(_('We could not process the reset request at this time. Please try again later.'), 'danger')
                    return redirect(url_for('auth.login'))
                sent = _send_password_reset_email(email, token)
                if not sent:
                    flash(_('We could not send the reset email at this time. Please contact support.'), 'danger')
        flash(_('If an account exists for that email, a reset link has been sent.'), 'info')
        return redirect(url_for('auth.login'))
    # Validation errors
    if is_azure_b2c_configured():
        flash(
            _('Password reset is not available. Please sign in with your organization account.'),
            'warning',
        )
        return redirect(url_for('auth.login'))
    flash(_('Please correct the highlighted fields and try again.'), 'warning')
    return render_template(
        'auth/login.html',
        **_login_page_context(
            form=LoginForm(),
            register_form=RegisterForm(),
            forgot_form=form,
            open_modal='forgot',
            title='Login',
        ),
    )

@bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@password_reset_rate_limit()
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    email, reset_token = _verify_reset_token(token)
    if not email or not reset_token:
        flash(_('This reset link is invalid or has expired.'), 'warning')
        return redirect(url_for('auth.forgot_password'))
    from app.services import UserService
    user = UserService.get_by_email(email)
    if not user:
        flash(_('Invalid reset link.'), 'warning')
        return redirect(url_for('auth.forgot_password'))
    if is_azure_b2c_configured() and not user.password_hash:
        flash(_('This reset link is invalid or has expired.'), 'warning')
        return redirect(url_for('auth.login'))
    form = ResetPasswordForm()
    if form.validate_on_submit():
        # Server-side password strength validation
        is_valid, validation_errors = validate_password_strength(
            form.password.data,
            user_email=user.email,
            user_name=user.name
        )

        if not is_valid:
            for error in validation_errors:
                flash(error, 'warning')
            return render_template('auth/reset_password.html', form=form, title='Reset Password')

        # Claim the token and change the password in ONE transaction: both persist together or
        # neither does. The claim is an atomic "unused -> used" update, so a concurrent second
        # submission of the same link loses the race instead of also resetting the password.
        # (Previously a failure to mark the token rolled the password change back while the
        # user was still told the reset succeeded.)
        try:
            claimed = PasswordResetToken.claim_for_use(reset_token.id)
            if claimed:
                user.set_password(form.password.data)
                db.session.flush()
        except Exception as e:
            current_app.logger.error("Password reset failed to persist: %s", e, exc_info=True)
            request_transaction_rollback()
            flash(_('We could not reset your password at this time. Please request a new link and try again.'), 'danger')
            return render_template('auth/reset_password.html', form=form, title='Reset Password')
        if not claimed:
            request_transaction_rollback()
            flash(_('This reset link is invalid or has expired.'), 'warning')
            return redirect(url_for('auth.forgot_password'))

        # A reset usually follows a suspected compromise: end every other web session and
        # revoke every mobile refresh-token family, so the old credentials stop working
        # everywhere (SEC-11). Failure is logged loudly but does not undo the reset.
        try:
            from app.services.platform.user_analytics_service import revoke_all_user_sessions
            revoke_all_user_sessions(user.id, 'password_reset')
        except Exception:
            current_app.logger.error(
                "SECURITY: could not revoke existing sessions after password reset for user %s",
                user.id, exc_info=True,
            )

        with suppress(Exception):
            log_user_activity_for_user(
                user.id,
                'password_reset',
                'User reset password via reset link',
                {
                    'email': user.email,
                    'initiated_by': 'self_service_reset',
                    'token_id': reset_token.id
                }
            )
        flash(_('Your password has been reset. You can now log in.'), 'success')
        return redirect(url_for('auth.login'))
    return render_template('auth/reset_password.html', form=form, title='Reset Password')
@bp.route("/account-settings", methods=["GET", "POST"])
@login_required
def account_settings():
    """Account settings page for users to update their name and title."""
    form = AccountSettingsForm()
    from sqlalchemy.orm import joinedload

    from app.models import CountryAccessRequest
    from app.models.core import UserEntityPermission
    from app.models.enums import EntityType
    from app.models.system import CountryAccessRequestStatus
    from app.services.organization.authorization_service import AuthorizationService
    from app.services.organization.entity_service import EntityService
    from app.forms.auth_forms import RequestCountryAccessForm
    from app.services.translation_review.assignment_service import user_has_manage_translations

    # The translation-review opt-in toggle is only meaningful (and shown) for users
    # who already have manage-level permission via a role/grant (e.g. system
    # managers, admin.translations.manage) but no explicit per-language
    # assignment; real translators get the tool automatically without this toggle.
    translation_review_toggle_visible = (
        current_app.config.get('TRANSLATION_REVIEW_ENABLED', True)
        and user_has_manage_translations(current_user)
    )

    if form.validate_on_submit():
        # Update user information
        current_user.name = form.name.data if form.name.data else None
        current_user.title = form.title.data if form.title.data else None
        current_user.chatbot_enabled = form.chatbot_enabled.data
        if translation_review_toggle_visible:
            current_user.translation_review_tool_enabled = form.translation_review_tool_enabled.data
        current_user.profile_color = form.profile_color.data if form.profile_color.data else '#3B82F6'

        try:
            db.session.flush()
            flash(_("Your account settings have been updated successfully."), "success")

            # Log the activity
            log_user_activity(
                activity_type='profile_update',
                description=f'User {current_user.email} updated their profile information',
                context_data={
                    'user_id': current_user.id,
                    'updated_fields': {
                        'name': form.name.data,
                        'title': form.title.data,
                        'chatbot_enabled': form.chatbot_enabled.data,
                        'translation_review_tool_enabled': (
                            form.translation_review_tool_enabled.data if translation_review_toggle_visible else None
                        ),
                        'profile_color': form.profile_color.data
                    }
                }
            )

            return redirect(url_for('auth.account_settings'))
        except Exception as e:
            request_transaction_rollback()
            flash(_("An error occurred while updating your account settings. Please try again."), "danger")

    # Pre-populate form with current user data for GET request
    if request.method == 'GET':
        form.name.data = current_user.name
        form.title.data = current_user.title
        form.chatbot_enabled.data = current_user.chatbot_enabled
        form.translation_review_tool_enabled.data = current_user.translation_review_tool_enabled
        form.profile_color.data = current_user.profile_color if current_user.profile_color else '#3B82F6'

    # Get user's registered devices (mobile push only)
    from app.models.system import UserDevice
    from app.utils.notifications.notification_push import is_notifications_push_enabled

    registered_devices = []
    if is_notifications_push_enabled():
        registered_devices = UserDevice.query.filter_by(user_id=current_user.id) \
            .order_by(UserDevice.last_active_at.desc().nullslast(), UserDevice.created_at.desc().nullslast()) \
            .all()

    # Entity permissions for display in Entity Access tab
    entity_permissions = []
    entity_access_list = []
    try:
        entity_permissions = UserEntityPermission.query.filter_by(user_id=current_user.id).all()
        permission_pairs = [(perm.entity_type, perm.entity_id) for perm in entity_permissions]
        prefetched_entities = EntityService.prefetch_entities(permission_pairs, include_hierarchy=True)
        hierarchy_names = EntityService.batch_entity_names(
            permission_pairs, include_hierarchy=True, prefetched=prefetched_entities,
        )
        for perm in entity_permissions:
            entity = prefetched_entities.get((perm.entity_type, perm.entity_id))
            if not entity:
                continue
            entity_access_list.append({
                'entity_type': perm.entity_type,
                'entity_id': perm.entity_id,
                'entity_name': hierarchy_names.get((perm.entity_type, perm.entity_id), entity.name),
            })
        entity_access_list.sort(key=lambda x: (x['entity_type'], x['entity_name']))
    except Exception as e:
        current_app.logger.error("Failed to load entity access for account settings: %s", e, exc_info=True)
        entity_permissions = []
        entity_access_list = []

    # Country access request form and request history
    request_access_form = RequestCountryAccessForm(
        user_id=current_user.id,
        default_title=(current_user.title or '').strip() or None,
    )
    all_access_requests = []
    pending_access_requests = []
    try:
        from app.services.organization.country_access_request_service import (
            is_auto_resolved_country_access_request,
            reconcile_fulfilled_pending_country_access_requests,
        )

        reconcile_fulfilled_pending_country_access_requests(user_id=current_user.id)
        all_access_requests = (
            CountryAccessRequest.query.filter_by(user_id=current_user.id)
            .options(joinedload(CountryAccessRequest.country))
            .order_by(CountryAccessRequest.created_at.desc())
            .all()
        )
        entity_permission_keys = {(p.entity_type, p.entity_id) for p in entity_permissions}
        user_is_system_manager = AuthorizationService.is_system_manager(current_user)
        for req in all_access_requests:
            req._auto_resolved = is_auto_resolved_country_access_request(req)
            if req.status == CountryAccessRequestStatus.APPROVED and req.country_id:
                country_key = (EntityType.country.value, req.country_id)
                has_access = user_is_system_manager or country_key in entity_permission_keys
                req._access_revoked = not has_access
            else:
                req._access_revoked = False
        pending_access_requests = [
            req for req in all_access_requests if req.status == CountryAccessRequestStatus.PENDING
        ]
    except Exception as e:
        current_app.logger.error("Failed to load access requests for account settings: %s", e, exc_info=True)
        all_access_requests = []
        pending_access_requests = []

    from app.routes.notifications import (
        get_locked_notification_types,
        get_notification_type_labels,
        get_notification_types_for_user,
    )
    from app.services.notification.service import NotificationService

    notification_types_info = get_notification_types_for_user(current_user)
    notification_preferences = NotificationService.get_notification_preferences(current_user.id)

    return render_template("auth/account_settings.html", form=form, title="Account Settings",
                         chatbot_feature_enabled=(current_app.config.get('CHATBOT_ENABLED', True) and user_has_ai_beta_access(current_user)),
                         translation_review_toggle_visible=translation_review_toggle_visible,
                         registered_devices=registered_devices,
                         entity_access_list=entity_access_list,
                         request_access_form=request_access_form,
                         all_access_requests=all_access_requests,
                         pending_access_requests=pending_access_requests,
                         can_request_multiple_countries=is_organization_email(getattr(current_user, 'email', '')),
                         access_request_confirmation_email_enabled=get_access_request_confirmation_email_enabled(),
                         notification_preferences=notification_preferences,
                         notification_types=notification_types_info['for_user'],
                         notification_type_labels=get_notification_type_labels(),
                         locked_notification_types=get_locked_notification_types())


@bp.route("/complete-profile", methods=["POST"])
@login_required
def complete_profile():
    """AJAX endpoint: save name/title from the post-login profile-completion modal."""
    name = (request.form.get('name') or '').strip()
    title = (request.form.get('title') or '').strip()

    if not title:
        return json_bad_request(_('Job title is required.'))

    if name:
        current_user.name = name
    current_user.title = title

    try:
        db.session.flush()
        log_user_activity(
            activity_type='profile_update',
            description=f'User {current_user.email} completed their profile via post-login modal',
            context_data={'user_id': current_user.id, 'updated_fields': {'name': name, 'title': title}},
        )
        return json_ok(message=_('Profile updated successfully.'))
    except Exception as e:
        return handle_json_view_exception(
            e,
            _('Failed to save profile. Please try again.'),
            log_message=f"complete_profile: failed to save: {e}",
        )


@bp.route("/debug/profile-picture", methods=["GET"])
@login_required
def debug_profile_picture():
    """Debug endpoint retained for backward compatibility."""
    # SECURITY: Only allow this endpoint in DEBUG mode to prevent information leakage
    if not current_app.config.get('DEBUG', False):
        abort(404)

    # Check if user likely uses Azure login (no password hash)
    uses_azure_login = current_user.password_hash is None

    debug_data = {
        'user_info': {
            'user_id': current_user.id,
            'email': current_user.email,
            'name': current_user.name,
            'has_password': current_user.password_hash is not None,
            'uses_azure_login': uses_azure_login,
        },
        'profile_picture': {
            'enabled': False,
            'message': 'Profile picture fields were removed; initials-based avatars are always used.'
        },
    }
    return json_ok(**debug_data)


@bp.route("/account-settings/devices/<int:device_id>/kickout", methods=["POST"])
@login_required
def kickout_own_device(device_id):
    """Kick out (end session) for user's own device. Keeps device registered."""
    try:
        from app.models.system import UserDevice
        from app.utils.notifications.notification_push import (
            is_notifications_push_enabled,
            PUSH_NOT_ENABLED_MESSAGE,
        )

        if not is_notifications_push_enabled():
            return json_bad_request(PUSH_NOT_ENABLED_MESSAGE, success=False)

        # Verify device exists and belongs to current user
        device = UserDevice.query.filter_by(id=device_id, user_id=current_user.id).first_or_404()

        # Already logged out and nothing signed in is linked to it: nothing left to end.
        # (A device whose push was unregistered can still hold a live sign-in, so that
        # case proceeds.)
        if device.logged_out_at and not device.logins:
            return json_bad_request(
                'Device is already logged out',
                success=False,
                error='Device is already logged out'
            )

        # End every sign-in linked to the device, then mark it logged out.
        from app.services.notification.device_sessions import kick_out_device, kick_out_message
        revoked = kick_out_device(device)

        current_app.logger.info(
            f"User {current_user.id} kicked out their own device {device_id} (sign-ins revoked: {revoked})"
        )

        return json_ok(message=kick_out_message(revoked), sessions_revoked=revoked)

    except Exception as e:
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            raise
        from app.utils.auth.auth_state import AuthStateUnavailable
        if isinstance(e, AuthStateUnavailable):
            # Shared revocation store is down: the device was NOT signed out. Say so.
            request_transaction_rollback()
            current_app.logger.error("Device kick-out aborted: shared auth-state store unavailable")
            return json_server_error(
                'Could not sign the device out right now. Please try again shortly.', success=False,
            )
        from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
        return handle_json_view_exception(
            e,
            GENERIC_ERROR_MESSAGE,
            log_message=f"Error kicking out device {device_id} for user {current_user.id}: {e}",
        )


@bp.route("/account-settings/devices/<int:device_id>/remove", methods=["DELETE"])
@login_required
def remove_own_device(device_id):
    """Remove user's own device from the registry. Permanently deletes the device record."""
    try:
        from app.models.system import UserDevice
        from app.utils.notifications.notification_push import (
            is_notifications_push_enabled,
            PUSH_NOT_ENABLED_MESSAGE,
        )

        if not is_notifications_push_enabled():
            return json_bad_request(PUSH_NOT_ENABLED_MESSAGE, success=False)

        # Verify device exists and belongs to current user
        device = UserDevice.query.filter_by(id=device_id, user_id=current_user.id).first_or_404()

        # Delete the device
        db.session.delete(device)
        db.session.flush()

        current_app.logger.info(
            f"User {current_user.id} removed their own device {device_id}"
        )

        return json_ok(message='Device removed successfully')

    except Exception as e:
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            raise
        return handle_json_view_exception(
            e,
            'An internal error occurred.',
            log_message=f"Error removing device {device_id} for user {current_user.id}: {e}",
        )
