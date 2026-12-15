"""
API Key Management Module - Admin UI for managing API keys
"""

from flask import Blueprint, render_template, request, flash, redirect, url_for, current_app, abort
from flask_login import current_user
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException
from app import db
from datetime import datetime, timedelta
from sqlalchemy import func, desc, case
from app.models.api_key_management import APIKey, APIKeyUsage
from app.forms.system.api_key_forms import APIKeyForm, APIKeyEditForm, APIKeyRevokeForm
from app.routes.admin.shared import admin_permission_required
from app.services.platform.user_analytics_service import log_admin_action
from app.utils.api.api_responses import json_ok, json_ok_result, json_server_error
from app.utils.database.transactions import request_transaction_rollback
from app.utils.common.datetime_helpers import sql_stored_utc_local_date, utcnow, viewer_wall_clock
from app.utils.database.sql_utils import safe_ilike_pattern
from app.services.security.api_key_permissions import (
    CAPABILITIES,
    PRESETS,
    describe_permissions,
    parse_key_permissions,
)
from app.services.security.api_key_route_catalog import routes_by_capability

bp = Blueprint("api_key_management", __name__, url_prefix="/admin/api-management")


def _get_api_key_or_404(key_id: int) -> APIKey:
    api_key = db.session.get(APIKey, key_id)
    if api_key is None:
        abort(404)
    return api_key


_GROUP_TITLES = (
    ('data', 'Data and structure'),
    ('people', 'People'),
    ('reference', 'Reference and public content'),
    ('indicators', 'Indicator bank'),
    ('clients', 'Client integrations'),
)


def _capability_catalog() -> list[dict]:
    """Every grantable permission with the live endpoints it unlocks (derived from the URL map)."""
    routes = routes_by_capability(current_app)
    catalog = []
    for cap in CAPABILITIES:
        endpoints = []
        seen = set()
        for route in routes.get(cap.code, []):
            key = (route.path, route.methods)
            if key in seen:
                continue
            seen.add(key)
            endpoints.append({'path': route.path, 'methods': ', '.join(route.methods), 'scoped': route.scope_aware})
        catalog.append({
            'code': cap.code,
            'label': cap.label,
            'description': cap.description,
            'sensitivity': cap.sensitivity,
            'scopable': cap.scopable,
            'group': cap.group,
            'usage_note': cap.usage_note,
            'endpoints': endpoints,
        })
    return catalog


def _capability_groups(catalog: list[dict]) -> list[dict]:
    return [
        {'title': title, 'capabilities': [c for c in catalog if c['group'] == group]}
        for group, title in _GROUP_TITLES
        if any(c['group'] == group for c in catalog)
    ]


def _permission_form_context() -> dict:
    catalog = _capability_catalog()
    return {
        'capability_groups': _capability_groups(catalog),
        'capability_catalog': catalog,
        'presets': [
            {'code': p.code, 'label': p.label, 'description': p.description, 'capabilities': list(p.capabilities)}
            for p in PRESETS
        ],
    }


def _permissions_audit_summary(document: dict | None) -> dict:
    perms = parse_key_permissions(document)
    return {
        'capabilities': sorted(perms.capabilities),
        'data_scope': perms.data_scope,
        'allow_query_api_key': perms.allow_query_api_key,
        'legacy_full_access': perms.legacy_full_access,
    }


def _key_daily_chart(key_id: int, days: int = 30) -> list[dict]:
    """Return per-day request counts for a key over the last *days* days."""
    start = utcnow() - timedelta(days=days)
    day_expr = sql_stored_utc_local_date(APIKeyUsage.timestamp)
    rows = (
        db.session.query(
            day_expr.label('d'),
            func.count(APIKeyUsage.id).label('n'),
            func.sum(case((APIKeyUsage.status_code >= 400, 1), else_=0)).label('errors'),
        )
        .filter(APIKeyUsage.api_key_id == key_id, APIKeyUsage.timestamp >= start)
        .group_by(day_expr)
        .all()
    )
    by_day = {str(row.d): (int(row.n), int(row.errors or 0)) for row in rows}
    result = []
    current = viewer_wall_clock(utcnow())
    for i in range(days - 1, -1, -1):
        d = (current - timedelta(days=i)).strftime('%Y-%m-%d')
        n, errors = by_day.get(d, (0, 0))
        result.append({'date': d, 'requests': n, 'errors': errors})
    return result


@bp.route("/api-keys", methods=["GET"])
@admin_permission_required('admin.api.manage')
def list_api_keys():
    """List all API keys"""
    try:
        status_filter = request.args.get('status', 'all')
        search_query = request.args.get('search', '').strip()

        query = APIKey.query

        if status_filter == 'active':
            query = query.filter(APIKey.is_active == True, APIKey.is_revoked == False)
            query = query.filter(
                (APIKey.expires_at.is_(None)) | (APIKey.expires_at > utcnow())
            )
        elif status_filter == 'revoked':
            query = query.filter(APIKey.is_revoked == True)
        elif status_filter == 'expired':
            query = query.filter(
                APIKey.expires_at.isnot(None),
                APIKey.expires_at <= utcnow()
            )

        if search_query:
            safe_pattern = safe_ilike_pattern(search_query)
            query = query.filter(
                db.or_(
                    APIKey.client_name.ilike(safe_pattern),
                    APIKey.client_description.ilike(safe_pattern),
                    APIKey.key_prefix.ilike(safe_pattern)
                )
            )

        api_keys = query.order_by(desc(APIKey.created_at)).all()

        now = utcnow()
        total_keys = APIKey.query.count()
        active_keys = APIKey.query.filter(
            APIKey.is_active == True,
            APIKey.is_revoked == False,
            db.or_(APIKey.expires_at.is_(None), APIKey.expires_at > now)
        ).count()
        revoked_keys = APIKey.query.filter(APIKey.is_revoked == True).count()
        expired_keys = APIKey.query.filter(
            APIKey.expires_at.isnot(None),
            APIKey.expires_at <= now
        ).count()

        access_by_key = {k.id: describe_permissions(k.parsed_permissions) for k in api_keys}

        return render_template(
            "admin/api_keys/list.html",
            api_keys=api_keys,
            access_by_key=access_by_key,
            status_filter=status_filter,
            search_query=search_query,
            total_keys=total_keys,
            active_keys=active_keys,
            revoked_keys=revoked_keys,
            expired_keys=expired_keys,
            now=now.replace(tzinfo=None),
            title="API Keys"
        )
    except Exception as e:
        current_app.logger.error(f"Error listing API keys: {e}", exc_info=True)
        flash("Error loading API keys. Please try again.", "danger")
        return redirect(url_for('admin.admin_dashboard'))


def _resolve_create_key_material(form: APIKeyForm) -> tuple[str, str, str, str] | None:
    """Generate a new secret, or hash a pasted one. Sets a form error on hash collision."""
    secret = (form.existing_secret.data or "").strip()
    if not secret:
        return APIKey.generate_key()
    full_key, key_id, key_hash, key_prefix = APIKey.material_from_secret(secret)
    already = db.session.query(APIKey.id).filter_by(key_hash=key_hash).first()
    if already is not None:
        form.existing_secret.errors.append(
            "This secret is already stored as another API key."
        )
        return None
    return full_key, key_id, key_hash, key_prefix


@bp.route("/api-keys/create", methods=["GET", "POST"])
@admin_permission_required('admin.api.manage')
def create_api_key():
    """Create a new API key"""
    form = APIKeyForm()

    if form.validate_on_submit():
        try:
            material = _resolve_create_key_material(form)
            if material is not None:
                full_key, key_id, key_hash, key_prefix = material
                imported_existing = bool((form.existing_secret.data or "").strip())
                permissions = form.build_permissions()

                api_key = APIKey(
                    key_id=key_id,
                    key_hash=key_hash,
                    key_prefix=key_prefix,
                    client_name=form.client_name.data,
                    client_description=form.client_description.data or None,
                    rate_limit_per_minute=form.rate_limit_per_minute.data or 60,
                    expires_at=form.expires_at.data if form.expires_at.data else None,
                    permissions=permissions,
                    created_by_user_id=current_user.id,
                    is_active=True,
                    is_revoked=False
                )

                db.session.add(api_key)
                db.session.flush()

                log_admin_action(
                    action_type='api_key_create',
                    description=f'Created API key for client: {form.client_name.data}',
                    target_type='api_key',
                    target_id=api_key.id,
                    target_description=f'Client: {form.client_name.data}, Prefix: {key_prefix}...',
                    new_values={
                        'client_name': form.client_name.data,
                        'key_prefix': key_prefix,
                        'imported_existing': imported_existing,
                        'rate_limit_per_minute': form.rate_limit_per_minute.data or 60,
                        'expires_at': form.expires_at.data.isoformat() if form.expires_at.data else None,
                        'permissions': _permissions_audit_summary(permissions),
                    },
                    risk_level='high',
                )

                return render_template(
                    "admin/api_keys/create_success.html",
                    api_key=api_key,
                    access=describe_permissions(api_key.parsed_permissions),
                    full_key=full_key,
                    title="API Key Created"
                )
        except IntegrityError:
            request_transaction_rollback()
            form.existing_secret.errors.append(
                "This secret is already stored as another API key."
            )
        except Exception as e:
            current_app.logger.error(f"Error creating API key: {e}", exc_info=True)
            request_transaction_rollback()
            flash("Error creating API key. Please try again.", "danger")

    return render_template(
        "admin/api_keys/create.html",
        form=form,
        title="Create API Key",
        **_permission_form_context(),
    )


@bp.route("/api-keys/<int:key_id>", methods=["GET"])
@admin_permission_required('admin.api.manage')
def view_api_key(key_id):
    """View API key details with analytics"""
    try:
        api_key = _get_api_key_or_404(key_id)

        usage_stats = db.session.query(
            func.count(APIKeyUsage.id).label('total_requests'),
            func.min(APIKeyUsage.timestamp).label('first_used'),
            func.max(APIKeyUsage.timestamp).label('last_used'),
            func.avg(APIKeyUsage.response_time_ms).label('avg_response_time'),
            func.sum(case((APIKeyUsage.status_code < 400, 1), else_=0)).label('successful_requests'),
        ).filter(APIKeyUsage.api_key_id == key_id).first()

        success_rate = None
        if usage_stats and usage_stats.total_requests:
            success_rate = round(
                (usage_stats.successful_requests or 0) / usage_stats.total_requests * 100, 1
            )

        recent_usage = APIKeyUsage.query.filter(
            APIKeyUsage.api_key_id == key_id
        ).order_by(desc(APIKeyUsage.timestamp)).limit(100).all()

        usage_by_endpoint = db.session.query(
            APIKeyUsage.endpoint,
            func.count(APIKeyUsage.id).label('count'),
            func.avg(APIKeyUsage.response_time_ms).label('avg_time'),
            func.sum(case((APIKeyUsage.status_code >= 400, 1), else_=0)).label('errors')
        ).filter(
            APIKeyUsage.api_key_id == key_id
        ).group_by(APIKeyUsage.endpoint).order_by(desc('count')).limit(20).all()

        chart_data = _key_daily_chart(key_id, days=30)

        return render_template(
            "admin/api_keys/details.html",
            api_key=api_key,
            usage_stats=usage_stats,
            success_rate=success_rate,
            recent_usage=recent_usage,
            usage_by_endpoint=usage_by_endpoint,
            chart_data=chart_data,
            access=describe_permissions(api_key.parsed_permissions),
            capability_catalog=_capability_catalog(),
            now=utcnow().replace(tzinfo=None),
            title=f"API Key: {api_key.client_name}"
        )
    except HTTPException:
        raise
    except Exception as e:
        current_app.logger.error(f"Error viewing API key: {e}", exc_info=True)
        flash("Error loading API key details. Please try again.", "danger")
        return redirect(url_for('api_key_management.list_api_keys'))


@bp.route("/api-keys/<int:key_id>/edit", methods=["GET", "POST"])
@admin_permission_required('admin.api.manage')
def edit_api_key(key_id):
    """Edit API key metadata and permissions"""
    api_key = _get_api_key_or_404(key_id)

    if api_key.is_revoked:
        flash("Revoked keys cannot be edited.", "danger")
        return redirect(url_for('api_key_management.view_api_key', key_id=key_id))

    current_perms = api_key.parsed_permissions
    form = APIKeyEditForm(obj=api_key, legacy_full_access=current_perms.legacy_full_access)
    form.original_expires_at = api_key.expires_at
    if request.method == 'GET':
        form.load_permissions(current_perms)

    if form.validate_on_submit():
        try:
            old_values = {
                'client_name': api_key.client_name,
                'client_description': api_key.client_description,
                'rate_limit_per_minute': api_key.rate_limit_per_minute,
                'expires_at': api_key.expires_at.isoformat() if api_key.expires_at else None,
                'permissions': _permissions_audit_summary(api_key.permissions),
            }

            api_key.client_name = form.client_name.data
            api_key.client_description = form.client_description.data or None
            api_key.rate_limit_per_minute = form.rate_limit_per_minute.data or 60
            api_key.expires_at = form.expires_at.data if form.expires_at.data else None
            api_key.permissions = form.build_permissions(current=api_key.permissions)

            db.session.flush()

            log_admin_action(
                action_type='api_key_edit',
                description=f'Edited API key for client: {api_key.client_name}',
                target_type='api_key',
                target_id=key_id,
                target_description=f'Client: {api_key.client_name}, Prefix: {api_key.key_prefix}...',
                old_values=old_values,
                new_values={
                    'client_name': api_key.client_name,
                    'client_description': api_key.client_description,
                    'rate_limit_per_minute': api_key.rate_limit_per_minute,
                    'expires_at': api_key.expires_at.isoformat() if api_key.expires_at else None,
                    'permissions': _permissions_audit_summary(api_key.permissions),
                },
                risk_level='high',
            )

            flash(f"API key '{api_key.client_name}' updated successfully.", "success")
            return redirect(url_for('api_key_management.view_api_key', key_id=key_id))
        except Exception as e:
            current_app.logger.error(f"Error editing API key: {e}", exc_info=True)
            request_transaction_rollback()
            flash("Error updating API key. Please try again.", "danger")

    return render_template(
        "admin/api_keys/edit.html",
        api_key=api_key,
        form=form,
        access=describe_permissions(current_perms),
        title=f"Edit API Key: {api_key.client_name}",
        **_permission_form_context(),
    )


@bp.route("/api-keys/<int:key_id>/rotate", methods=["POST"])
@admin_permission_required('admin.api.manage')
def rotate_api_key(key_id):
    """
    Rotate key material for an existing API key.

    Generates fresh cryptographic key material, replaces the stored hash and
    prefix, and preserves all usage history and metadata.  The new full key is
    shown once.  The old key is immediately invalidated.
    """
    api_key = _get_api_key_or_404(key_id)

    if api_key.is_revoked:
        flash("Revoked keys cannot be rotated.", "danger")
        return redirect(url_for('api_key_management.view_api_key', key_id=key_id))

    try:
        old_prefix = api_key.key_prefix
        full_key, new_key_id, key_hash, key_prefix = APIKey.generate_key()

        api_key.key_id = new_key_id
        api_key.key_hash = key_hash
        api_key.key_prefix = key_prefix
        # Rotation replaces the secret only. A disabled key stays disabled (re-enabling is a
        # separate decision); revoked keys were already refused above.

        db.session.flush()

        log_admin_action(
            action_type='api_key_rotate',
            description=f'Rotated API key for client: {api_key.client_name}',
            target_type='api_key',
            target_id=key_id,
            target_description=f'Client: {api_key.client_name}',
            old_values={'key_prefix': old_prefix},
            new_values={'key_prefix': key_prefix},
            risk_level='high',
        )

        return render_template(
            "admin/api_keys/rotate_success.html",
            api_key=api_key,
            full_key=full_key,
            title="API Key Rotated"
        )
    except Exception as e:
        current_app.logger.error(f"Error rotating API key: {e}", exc_info=True)
        request_transaction_rollback()
        flash("Error rotating API key. Please try again.", "danger")
        return redirect(url_for('api_key_management.view_api_key', key_id=key_id))


@bp.route("/api-keys/<int:key_id>/revoke", methods=["GET", "POST"])
@admin_permission_required('admin.api.manage')
def revoke_api_key(key_id):
    """Revoke an API key"""
    api_key = _get_api_key_or_404(key_id)
    form = APIKeyRevokeForm()

    if form.validate_on_submit():
        try:
            api_key.revoke(
                reason=form.revocation_reason.data or None,
                revoked_by_user_id=current_user.id,
            )

            db.session.flush()

            log_admin_action(
                action_type='api_key_revoke',
                description=f'Revoked API key for client: {api_key.client_name}',
                target_type='api_key',
                target_id=key_id,
                target_description=f'Client: {api_key.client_name}, Prefix: {api_key.key_prefix}...',
                old_values={'is_revoked': False, 'is_active': True},
                new_values={'is_revoked': True, 'is_active': False}
            )

            flash(f"API key '{api_key.client_name}' has been revoked.", "success")
            return redirect(url_for('api_key_management.list_api_keys'))
        except Exception as e:
            current_app.logger.error(f"Error revoking API key: {e}", exc_info=True)
            request_transaction_rollback()
            flash("Error revoking API key. Please try again.", "danger")

    return render_template(
        "admin/api_keys/revoke.html",
        api_key=api_key,
        form=form,
        title=f"Revoke API Key: {api_key.client_name}"
    )


@bp.route("/api-keys/<int:key_id>/usage", methods=["GET"])
@admin_permission_required('admin.api.manage')
def api_key_usage(key_id):
    """Get API key usage statistics (JSON endpoint)"""
    try:
        api_key = _get_api_key_or_404(key_id)

        days = min(max(int(request.args.get('days', 30)), 1), 365)
        start_date = utcnow() - timedelta(days=days)

        day_expr = sql_stored_utc_local_date(APIKeyUsage.timestamp)
        usage_data = db.session.query(
            day_expr.label('date'),
            func.count(APIKeyUsage.id).label('requests'),
            func.avg(APIKeyUsage.response_time_ms).label('avg_response_time'),
            func.sum(case((APIKeyUsage.status_code >= 400, 1), else_=0)).label('errors')
        ).filter(
            APIKeyUsage.api_key_id == key_id,
            APIKeyUsage.timestamp >= start_date
        ).group_by(day_expr).order_by('date').all()

        result = {
            'key_id': key_id,
            'client_name': api_key.client_name,
            'period_days': days,
            'usage': [
                {
                    'date': row.date.isoformat(),
                    'requests': row.requests,
                    'avg_response_time': float(row.avg_response_time) if row.avg_response_time else 0,
                    'errors': row.errors or 0
                }
                for row in usage_data
            ]
        }

        return json_ok(result=result)
    except HTTPException:
        raise
    except Exception as e:
        current_app.logger.error(f"Error getting API key usage: {e}", exc_info=True)
        return json_server_error('Error loading usage statistics')
