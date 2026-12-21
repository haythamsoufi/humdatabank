# File: Backoffice/app/routes/admin/communication.py
"""
Admin Communication Module - Communication Center for admins (view notifications and email delivery, send campaigns).
"""

import csv
import io

from flask import Blueprint, Response, render_template, request, flash, current_app, url_for
from flask_login import current_user
from app.extensions import csrf, db
from app.models import User, NotificationType, Notification, NotificationCampaign
from app.routes.admin.shared import permission_required
from app.utils.common.datetime_helpers import ensure_utc
from app.utils.files.export_safety import safe_csv_writer
from app.utils.database.sql_utils import safe_ilike_pattern
from app.services.notification.core import create_notification, get_default_icon_for_notification_type
from app.utils.http.request_validation import enforce_api_or_csrf_protection
from app.services.notification.push import PushNotificationService
from app.services.email.client import send_email as send_email_message
from app.services.communication.center_service import (
    DEFAULT_CENTER_PAGE_SIZE,
    MAX_CENTER_PAGE_SIZE,
    fetch_communications_center_page,
)
from app.services.communication.insights_service import (
    ALLOWED_INSIGHTS_DAYS,
    build_communications_insights,
    clamp_insights_days,
    empty_communications_insights,
)
from app.utils.api.api_pagination import validate_pagination_params
from app.services.email.delivery import (
    log_email_attempt,
    mark_email_sent,
    mark_email_failed,
)
from app.services.email.protection import delivery_restriction_summary
from app.services.organization.authorization_service import AuthorizationService
from app.services.platform.app_settings_service import get_email_template
from app.services.communication.campaign_email_templates_service import (
    CAMPAIGN_EMAIL_TEMPLATE_KEYS,
    get_all_campaign_email_templates,
    get_campaign_compose_templates,
    set_all_campaign_email_templates,
)
from app.utils.organization.organization_helpers import get_org_name
from app.utils.api.api_errors import client_error_message
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE, get_json_safe
from app.utils.common.error_handling import handle_json_view_exception
from app.utils.api.api_responses import (
    json_accepted,
    json_bad_request,
    json_forbidden,
    json_not_found,
    json_ok,
    json_server_error,
)
from app.services.email.campaign_broadcast import (
    audit_preference_override,
    can_override_preferences,
    max_broadcast_recipients,
    normalize_user_ids,
    resolve_active_recipients,
)
from flask_babel import gettext as _
from datetime import datetime, timedelta
from sqlalchemy import cast, String
from contextlib import suppress
from app.utils.common.datetime_helpers import utcnow

bp = Blueprint("admin_communication", __name__, url_prefix="/admin")


def _communications_center_filters_from_request(args):
    """Parse shared Communication Center list filters from query args."""
    unread_only = args.get('unread_only', 'false').lower() == 'true'
    notification_type = args.get('type', None)
    user_id = args.get('user_id', None, type=int)
    priority = args.get('priority', None)
    archived_only = args.get('archived_only', 'false').lower() == 'true'
    include_archived = args.get('include_archived', 'false').lower() == 'true'

    date_from = None
    date_to = None
    if args.get('date_from'):
        with suppress(ValueError):
            date_from = datetime.fromisoformat(args.get('date_from'))
    if args.get('date_to'):
        with suppress(ValueError):
            date_to = datetime.fromisoformat(args.get('date_to'))

    return {
        'unread_only': unread_only,
        'notification_type': notification_type,
        'user_id': user_id,
        'priority': priority,
        'archived_only': archived_only,
        'include_archived': include_archived,
        'date_from': date_from,
        'date_to': date_to,
    }


def _attach_rbac_role_codes(rows):
    """Fill rbac_role_codes on serialized Communication Center rows."""
    user_ids = list({row.get('user_id') for row in rows if row.get('user_id') is not None})
    rbac_role_codes_by_user_id = AuthorizationService.prefetch_role_codes(user_ids)
    for row in rows:
        uid = row.get('user_id')
        if uid is not None:
            row['rbac_role_codes'] = rbac_role_codes_by_user_id.get(uid, [])
    return rows


@bp.route("/communication/center", methods=["GET"])
@permission_required("admin.communication.manage")
def communication_center():
    """Render the admin Communication Center page"""
    # Get all notification types for the filter dropdown
    notification_types = [nt.value for nt in NotificationType]

    page, per_page = validate_pagination_params(
        request.args, default_per_page=DEFAULT_CENTER_PAGE_SIZE, max_per_page=MAX_CENTER_PAGE_SIZE
    )
    center_page = fetch_communications_center_page(
        page=page,
        per_page=per_page,
        **_communications_center_filters_from_request(request.args),
    )
    notifications_data = center_page['rows']
    total_count = center_page['total_count']
    failed_email_delivery_count = center_page['failed_email_delivery_count']
    comms_has_more = center_page['has_more']
    comms_page = center_page['page']
    comms_per_page = center_page['per_page']

    # Fetch campaigns for the campaigns tab
    campaigns = NotificationCampaign.query.order_by(NotificationCampaign.created_at.desc()).all()
    creator_ids = {campaign.created_by for campaign in campaigns if campaign.created_by}
    creators_by_id = {}
    if creator_ids:
        creators_by_id = {u.id: u for u in User.query.filter(User.id.in_(creator_ids)).all()}
    campaigns_data = []
    for campaign in campaigns:
        creator = creators_by_id.get(campaign.created_by)
        # Format priority for display
        campaign_priority = campaign.priority or 'normal'
        campaign_priority_display = campaign_priority.title()

        # Format status for display
        campaign_status = campaign.status or 'draft'
        campaign_status_display = campaign_status.title()

        campaigns_data.append({
            'id': campaign.id,
            'name': campaign.name,
            'description': campaign.description or '',
            'title': campaign.title,
            'message': campaign.message,
            'priority': campaign_priority,
            'priority_display': campaign_priority_display,  # Formatted priority
            'category': campaign.category or '',
            'tags': campaign.tags or [],
            'send_email': campaign.send_email,
            'send_push': campaign.send_push,
            'override_preferences': campaign.override_preferences,
            'redirect_type': campaign.redirect_type or '',
            'redirect_url': campaign.redirect_url or '',
            'scheduled_for': ensure_utc(campaign.scheduled_for).isoformat() if campaign.scheduled_for else '',
            'scheduled_for_display': ensure_utc(campaign.scheduled_for).isoformat() if campaign.scheduled_for else None,
            'status': campaign_status,
            'status_display': campaign_status_display,  # Formatted status
            'user_selection_type': campaign.user_selection_type,
            'user_ids': campaign.user_ids or [],
            'created_by': campaign.created_by,
            'created_by_id': campaign.created_by,
            'created_by_name': creator.name if creator else 'Unknown',
            'created_by_email': creator.email if creator else '',
            'created_by_title': creator.title if creator else '',
            'created_by_active': bool(creator.active) if creator else True,
            'created_by_profile_color': (creator.profile_color if creator else '') or '',
            'created_at': ensure_utc(campaign.created_at).isoformat() if campaign.created_at else '',
            'updated_at': ensure_utc(campaign.updated_at).isoformat() if campaign.updated_at else '',
            'sent_at': ensure_utc(campaign.sent_at).isoformat() if campaign.sent_at else '',
            'sent_count': campaign.sent_count,
            'failed_count': campaign.failed_count,
            'recipients_count': len(campaign.user_ids) if campaign.user_ids else 0
        })

    campaign_compose_templates = get_campaign_compose_templates()
    campaign_email_templates = get_all_campaign_email_templates()

    insights_days = clamp_insights_days(request.args.get('insights_days', type=int))
    try:
        communications_insights = build_communications_insights(insights_days)
    except Exception:
        current_app.logger.exception('Failed to build Communication Center insights')
        communications_insights = empty_communications_insights(insights_days)

    try:
        from app.services.notification import assignment_notification_jobs as notification_jobs

        notification_jobs.resume_orphaned_jobs(current_app._get_current_object())
        background_jobs_summary = notification_jobs.get_banner_summary()
    except Exception:
        current_app.logger.exception('Failed to load background job summary')
        db.session.rollback()
        background_jobs_summary = {"active": 0, "failed": 0}

    return render_template(
        "admin/communication/center.html",
        background_jobs_summary=background_jobs_summary,
        notification_types=notification_types,
        notifications=notifications_data,
        total_count=total_count,
        page=comms_page,
        per_page=comms_per_page,
        total_pages=(total_count + comms_per_page - 1) // comms_per_page if comms_per_page else 0,
        comms_has_more=comms_has_more,
        campaigns=campaigns_data,
        failed_email_delivery_count=failed_email_delivery_count,
        delivery_restriction=delivery_restriction_summary(),
        campaign_compose_templates=campaign_compose_templates,
        campaign_email_templates=campaign_email_templates,
        communications_insights=communications_insights,
        insights_days=insights_days,
        insights_day_options=ALLOWED_INSIGHTS_DAYS,
    )


@bp.route("/communication/registry")
@permission_required("admin.communication.manage")
def communication_registry():
    """
    Read-only catalog of NotificationType keys: labels, priorities, TTL, and descriptions.

    Mirrors the Activity endpoint catalog pattern (search + optional CSV export).
    """
    from app.services.platform.app_settings_service import get_notification_priority
    from app.services.notification.service import NotificationService
    from app.utils.notifications.notification_registry import build_registry_rows

    ttl_map = current_app.config.get("NOTIFICATION_TTL_DAYS", {}) or {}

    def ttl_resolve(type_key: str) -> int:
        try:
            return int(ttl_map.get(type_key, 90))
        except (TypeError, ValueError):
            return 90

    raw_rows = build_registry_rows(ttl_resolve, lambda tk: get_notification_priority(tk, "normal"))

    nt_by_value = {nt.value: nt for nt in NotificationType}

    q = (request.args.get("q") or "").strip().lower()

    rows_out = []
    for r in raw_rows:
        tk = r["type_key"]
        nt = nt_by_value.get(tk)
        icon_cls = (
            get_default_icon_for_notification_type(nt)
            if nt is not None
            else "fas fa-bell"
        )
        label = NotificationService._get_translated_notification_type_label(tk)
        hay_parts = [
            r["group"],
            tk,
            r["description"],
            label,
            str(r["ttl_days"]),
            r["default_priority"],
            icon_cls,
            "active" if r.get("emitter_active") else "hypothetical",
        ]
        hay = " ".join(hay_parts).lower()
        if q and q not in hay:
            continue
        rows_out.append(
            {
                **r,
                "label": label,
                "group_display": _(r["group"]),
                "description_display": _(r["description"]),
                "icon_class": icon_cls,
                "emitter_status_display": _("Active") if r.get("emitter_active") else _("Hypothetical"),
            }
        )

    total_specs = len(raw_rows)

    if request.args.get("export") == "csv":
        buf = io.StringIO()
        writer = safe_csv_writer(buf)
        writer.writerow(
            [
                _("Group"),
                _("Type key"),
                _("Label"),
                _("Emitter active"),
                _("Default priority"),
                _("TTL (days)"),
                _("Description"),
                _("Icon"),
            ]
        )
        for rw in rows_out:
            writer.writerow(
                [
                    rw["group_display"],
                    rw["type_key"],
                    rw["label"],
                    _("Yes") if rw.get("emitter_active") else _("No"),
                    rw["default_priority"],
                    rw["ttl_days"],
                    rw["description_display"],
                    rw["icon_class"],
                ]
            )
        data = buf.getvalue()
        return Response(
            "\ufeff" + data,
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": "attachment; filename=notification_type_registry.csv"
            },
        )

    from app.services.notification.preview import preview_variants_by_type_key

    return render_template(
        "admin/communication/registry.html",
        rows=rows_out,
        total_catalog=total_specs,
        filtered_count=len(rows_out),
        q=request.args.get("q") or "",
        preview_variants_by_type=preview_variants_by_type_key(),
    )


@bp.route("/api/communication/notification-type-preview", methods=["POST"])
@permission_required("admin.communication.manage")
def api_notification_type_preview():
    """Render sample in-app copy and instant notification email HTML for a registry type."""
    from app.services.email.rendering import sanitize_admin_email_html_for_api
    from app.services.notification.preview import render_notification_preview

    data = request.get_json(silent=True) or {}
    type_key = (data.get("type_key") or "").strip()
    variant_id = (data.get("variant_id") or "default").strip() or "default"
    locale = (data.get("locale") or "en").strip() or "en"

    if not type_key:
        return json_bad_request("type_key is required.")

    try:
        preview = render_notification_preview(
            type_key,
            variant_id=variant_id,
            locale=locale,
            user_name=getattr(current_user, "name", None) or "Preview User",
        )
    except ValueError as exc:
        return json_bad_request(client_error_message(exc, context="notification_type_preview"))

    email_html = preview.pop("email_html", None)
    if email_html:
        preview["email_html"] = sanitize_admin_email_html_for_api(email_html)

    return json_ok(preview=preview)


@bp.route("/api/notifications/send", methods=["POST"])
@csrf.exempt  # Exempt from CSRF protection for API endpoints used by mobile app
@permission_required("admin.communication.manage")
def api_send_notifications():
    """Send custom notifications (email and/or push) to selected users (admin only)"""
    enforce_api_or_csrf_protection()
    try:
        data = get_json_safe()
        user_ids = data.get('user_ids', [])
        title = (data.get('title') or '').strip()
        message = (data.get('message') or '').strip()
        priority = data.get('priority', 'normal')
        redirect_url = (data.get('redirect_url') or '').strip()
        send_email = data.get('send_email', False)
        send_push = data.get('send_push', False)
        override_preferences = data.get('override_preferences', False)

        from app.utils.notifications.notification_push import (
            is_notifications_push_enabled,
            PUSH_NOT_ENABLED_MESSAGE,
        )
        if send_push and not is_notifications_push_enabled():
            return json_bad_request(PUSH_NOT_ENABLED_MESSAGE)
        send_push = send_push and is_notifications_push_enabled()

        # Validation
        if not user_ids:
            return json_bad_request('No users selected')

        if not send_email and not send_push:
            return json_bad_request('Please select at least one delivery method (Email or Push Notification)')

        if not title:
            return json_bad_request('Title is required')

        if not message:
            return json_bad_request('Message is required')

        if len(title) > 100:
            return json_bad_request('Title must be 100 characters or less')

        if len(message) > 500:
            return json_bad_request('Message must be 500 characters or less')

        if priority not in ['normal', 'high']:
            priority = 'normal'

        # Sanitize HTML/script tags from admin-provided content to prevent XSS
        # While templates auto-escape, it's safer to sanitize at input
        from markupsafe import escape
        from html import unescape
        import re

        # Remove script tags and other dangerous HTML
        def sanitize_html(text):
            """Remove potentially dangerous HTML while preserving basic formatting."""
            if not text:
                return ''
            # Remove script tags and their content
            text = re.sub(r'<script[^>]*>.*?</script>', '', text, flags=re.IGNORECASE | re.DOTALL)
            # Remove event handlers (onclick, onerror, etc.)
            text = re.sub(r'\s*on\w+\s*=\s*["\'][^"\']*["\']', '', text, flags=re.IGNORECASE)
            # Remove javascript: URLs. A blanket ``data:`` strip used to corrupt ordinary text
            # ("data: 12 items"); escape() below already neutralises any markup, so data: URLs
            # cannot become active links.
            text = re.sub(r'javascript:', '', text, flags=re.IGNORECASE)
            # Escape remaining HTML (this will be unescaped by templates if needed)
            return escape(text)

        # Sanitize title and message
        title = sanitize_html(title)
        message = sanitize_html(message)

        # Validate redirect URL if provided
        if redirect_url:
            # Import validation function
            from app.services.notification.core import validate_notification_url

            if len(redirect_url) > 500:
                return json_bad_request('Redirect URL must be 500 characters or less')

            # Validate URL safety to prevent open redirects and XSS
            if not validate_notification_url(redirect_url):
                return json_bad_request('Redirect URL contains unsafe content (potential security risk). Only relative paths or whitelisted domains are allowed.')

        # Bypassing a user's opt-out is a separate privilege and is always audited.
        override_preferences = bool(override_preferences)
        if override_preferences and not can_override_preferences(current_user):
            return json_forbidden('You do not have permission to override user notification preferences.')

        user_ids = normalize_user_ids(user_ids)
        if len(user_ids) > max_broadcast_recipients():
            return json_bad_request(f'Too many recipients (maximum {max_broadcast_recipients()} per send).')

        # One query, active accounts only
        recipients = resolve_active_recipients(user_ids)
        valid_user_ids = [u.id for u in recipients]
        user_emails = {u.id: u.email for u in recipients}

        if not valid_user_ids:
            return json_bad_request('No valid users found')

        if override_preferences:
            audit_preference_override(
                'communication_send', len(valid_user_ids), send_email=bool(send_email), send_push=bool(send_push)
            )
        elif send_email:
            # Honour explicit email opt-outs unless the admin holds the override permission.
            from app.models import NotificationPreferences

            opted_out = {
                row.user_id
                for row in NotificationPreferences.query.filter(
                    NotificationPreferences.user_id.in_(valid_user_ids),
                    NotificationPreferences.email_notifications.is_(False),
                ).all()
            }
            user_emails = {uid: email for uid, email in user_emails.items() if uid not in opted_out}

        # Create notification records when email and/or push is requested
        if send_email or send_push:
            notifications = create_notification(
                user_ids=valid_user_ids,
                notification_type=NotificationType.admin_message,
                title_key='notification.admin_message.title',
                title_params={'custom_title': title},
                message_key='notification.admin_message.message',
                message_params={'message': message},
                related_url=redirect_url if redirect_url else None,
                priority=priority,
                respect_preferences=False,
                send_email_notifications=False,
                send_push_notifications=False,
            )

            if not notifications:
                error_message = 'No notifications created. All notifications were duplicates - the same notification was already sent to the selected user(s) within the last few minutes. Please wait a moment before sending again, or modify the title/message to create a unique notification.'
                current_app.logger.warning(
                    f"Failed to create notification records for admin communication from {current_user.id} ({current_user.email}). "
                    f"All notifications were likely duplicates"
                )
                flash(error_message, 'danger')
                return json_bad_request(
                    error_message,
                    success=False,
                    flash_message=error_message,
                    flash_category='danger'
                )

        # The notifications create_notification just returned (no time-window matching).
        notification_by_user = {}
        for created in (notifications if (send_email or send_push) else None) or []:
            created_user_id = created.get('user_id') if isinstance(created, dict) else getattr(created, 'user_id', None)
            if created_user_id is not None:
                notification_by_user.setdefault(created_user_id, created)

        # Track results
        email_results = {'success': False, 'sent': 0, 'failed': 0}
        push_results = {'success': False, 'devices': 0, 'sent': 0, 'failed': 0}

        # Send emails if requested
        if send_email:
            email_sent_count = 0
            email_failed_count = 0

            # Create HTML email content using DB template with fallback
            from app.services.email.rendering import render_admin_email_template

            default_email_template = """
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1.0">
                <title>{{ title }}</title>
                <style>
                    body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
                      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                      line-height: 1.65; -webkit-font-smoothing: antialiased; }
                    .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
                    .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
                    .email-header { background: #0d9488; color: #ffffff; padding: 28px 40px; text-align: center; }
                    .email-header h1 { margin: 0; font-size: 24px; font-weight: 600; letter-spacing: -0.02em; }
                    .email-body { padding: 32px 40px; background: #ffffff; }
                    .message { background: #f8fafc; border: 1px solid #e2e8f0; border-left: 4px solid #0d9488;
                      padding: 22px 24px; white-space: pre-wrap; font-size: 15px; color: #334155; }
                    .email-footer { padding: 22px 40px; text-align: center; font-size: 12px; color: #64748b;
                      background: #f8fafc; border-top: 1px solid #e2e8f0; }
                    .email-footer p { margin: 0; }
                </style>
            </head>
            <body>
                <div class="email-outer">
                    <div class="email-card">
                        <div style="background-color:#0d9488;color:#ffffff;padding:28px 40px;text-align:center;">
                            <h1 style="margin:0;font-size:24px;font-weight:600;line-height:1.3;color:#ffffff;">{{ title }}</h1>
                        </div>
                        <div class="email-body">
                            <div class="message">{{ message }}</div>
                        </div>
                        <div class="email-footer">
                            <p>This is an automated message from {{ org_name }}.</p>
                        </div>
                    </div>
                </div>
            </body>
            </html>
            """
            email_template = get_email_template(
                'email_template_notification',
                default=default_email_template,
            )

            email_html = render_admin_email_template(
                email_template,
                title=title,
                message=message,
                org_name=get_org_name(),
            )

            if not email_html or not str(email_html).strip():
                # Never send a blank email because the template rendered to nothing.
                current_app.logger.error(
                    "Admin communication email rendered an empty body; send aborted (admin %s)", current_user.id
                )
                email_results = {'success': False, 'sent': 0, 'failed': len(user_emails), 'error': 'empty_body'}
                user_emails = {}

            for uid in valid_user_ids:
                recipient = user_emails.get(uid)
                if not recipient:
                    continue
                notification = notification_by_user.get(uid)
                notification_id = (
                    notification.get('id') if isinstance(notification, dict) else getattr(notification, 'id', None)
                )
                log = log_email_attempt(notification_id, uid, recipient, title)
                try:
                    email_success = send_email_message(
                        subject=title,
                        recipients=[recipient],
                        html=email_html,
                    )
                    if email_success:
                        mark_email_sent(log.id)
                        email_sent_count += 1
                    else:
                        mark_email_failed(log.id, "Email send returned False")
                        email_failed_count += 1
                except Exception as e:
                    mark_email_failed(log.id, str(e))
                    email_failed_count += 1
                    current_app.logger.error(
                        f"Error sending email notification to {recipient}: {str(e)}"
                    )

            if email_results.get('error') == 'empty_body':
                pass  # keep the failure recorded above
            elif email_sent_count or email_failed_count:
                email_results = {
                    'success': email_sent_count > 0 and email_failed_count == 0,
                    'sent': email_sent_count,
                    'failed': email_failed_count,
                }
                if email_sent_count:
                    current_app.logger.info(
                        f"Admin {current_user.id} ({current_user.email}) sent email notification to {email_sent_count} users"
                    )
                if email_failed_count:
                    current_app.logger.error(
                        f"Admin {current_user.id} ({current_user.email}) failed to send email notification to {email_failed_count} users"
                    )

        # Send push notifications if requested
        if send_push:
            # Build notification data payload for push notification
            notification_data = {
                'notification_type': 'admin_message',
                'admin_sent': 'true',
                'sender_id': str(current_user.id),
                'sender_name': current_user.name or current_user.email
            }

            # Add redirect URL if provided
            if redirect_url:
                notification_data['redirect_url'] = redirect_url

            # Queue the push (FCM blocks once per device); results come from the job status endpoint.
            from app.services.notification.push_jobs import enqueue_bulk_push

            push_job_id = enqueue_bulk_push(
                current_app._get_current_object(),
                user_ids=valid_user_ids,
                title=title,
                body=message,
                data=notification_data,
                priority=priority,
                requested_by=current_user.id,
            )
            push_results = {
                'success': True,
                'queued': True,
                'job_id': push_job_id,
                'devices': 0,
                'sent': 0,
                'failed': 0,
            }

            current_app.logger.info(
                f"Admin {current_user.id} ({current_user.email}) queued push job {push_job_id} for {len(valid_user_ids)} users."
            )

        # Build response message
        messages = []
        if send_email:
            if email_results['success']:
                messages.append(f"Email sent successfully to {email_results['sent']} user(s).")
            elif email_results.get('error') != 'empty_body' and not email_results['sent'] and not email_results['failed']:
                messages.append("No email sent: the selected user(s) opted out of email notifications.")
            else:
                messages.append(f"Email failed to send to {email_results['failed']} user(s).")

        if send_push:
            if push_results.get('queued'):
                messages.append(
                    f"Push notification queued for {len(valid_user_ids)} user(s); delivery continues in the background."
                )
            elif push_results['devices'] == 0:
                messages.append(f"Push notification: No registered devices found. Users will see the notification when they open the app.")
            elif push_results['success']:
                messages.append(f"Push notification sent to {push_results['sent']} device(s).")
            else:
                messages.append(f"Push notification: {push_results['sent']} device(s) succeeded, {push_results['failed']} device(s) failed.")

        # Determine overall success
        overall_success = (
            (not send_email or email_results['success']) and
            (not send_push or push_results['devices'] > 0 or push_results['success'])
        )

        # Determine flash message category
        if overall_success:
            flash_category = 'success'
        elif (send_email and not email_results['success']) or (
            send_push and push_results['devices'] == 0 and not push_results.get('queued')
        ):
            flash_category = 'warning'
        else:
            flash_category = 'error'

        flash_message = ' '.join(messages)
        flash(flash_message, flash_category)

        if send_push and push_results.get('queued'):
            return json_accepted(
                success=overall_success,
                message=flash_message,
                flash_message=flash_message,
                flash_category=flash_category,
                email_results=email_results,
                push_results=push_results,
                push_job_id=push_results['job_id'],
                push_status_url=url_for('notifications.api_admin_push_job_status', job_id=push_results['job_id']),
            )

        return json_ok(
            success=overall_success,
            message=flash_message,
            flash_message=flash_message,
            flash_category=flash_category,
            email_results=email_results,
            push_results=push_results,
        )

    except Exception as e:
        current_app.logger.error(f"Error in api_send_notifications: {str(e)}", exc_info=True)
        error_message = GENERIC_ERROR_MESSAGE
        flash(error_message, 'danger')
        return json_server_error(error_message)


@bp.route("/api/notifications/search-users", methods=["GET"])
@permission_required("admin.communication.manage")
def api_search_users():
    """Search users by name or email for notification sending"""
    try:
        query = request.args.get('q', '').strip()
        if not query or len(query) < 2:
            return json_ok(users=[])

        # Search users by name or email
        safe_pattern = safe_ilike_pattern(query)
        users = User.query.filter(
            db.or_(
                User.name.ilike(safe_pattern),
                User.email.ilike(safe_pattern)
            )
        ).limit(20).all()

        user_ids = [u.id for u in users]
        rbac_role_codes_by_user_id = AuthorizationService.prefetch_role_codes(user_ids)

        results = [
            {
                'id': user.id,
                'name': user.name or user.email,
                'email': user.email,
                'rbac_role_codes': rbac_role_codes_by_user_id.get(user.id, [])
            }
            for user in users
        ]

        return json_ok(users=results)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/insights", methods=["GET"])
@permission_required("admin.communication.manage")
def api_communications_insights():
    """JSON insights for the Communication Center analysis tab."""
    try:
        insights_days = clamp_insights_days(request.args.get('days', type=int))
        payload = build_communications_insights(insights_days)
        return json_ok(**payload)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/background-jobs", methods=["GET"])
@permission_required("admin.communication.manage")
def api_background_jobs():
    """Recent background notification jobs (progress + failures) for the Communication Center."""
    try:
        from app.services.notification import assignment_notification_jobs as jobs

        jobs.resume_orphaned_jobs(current_app._get_current_object())
        job_list = jobs.list_jobs(limit=request.args.get('limit', default=20, type=int))
        return json_ok(
            jobs=job_list,
            active_count=sum(1 for j in job_list if j['is_active']),
            failed_count=sum(
                1 for j in job_list
                if j['status'] == 'failed' and not j['dismissed']
            ),
        )
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/background-jobs/<job_id>", methods=["GET"])
@permission_required("admin.communication.manage")
def api_background_job_detail(job_id):
    """One background job with its per-entity results."""
    try:
        from app.services.notification import assignment_notification_jobs as jobs

        job = jobs.get_job(job_id)
        if job is None:
            return json_not_found('Background job not found')
        return json_ok(job=jobs.serialize_job(job, include_items=True))
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/background-jobs/<job_id>/cancel", methods=["POST"])
@permission_required("admin.communication.manage")
def api_cancel_background_job(job_id):
    """Stop a running notification job; entities not yet processed will not be notified."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.notification import assignment_notification_jobs as jobs

        if jobs.get_job(job_id) is None:
            return json_not_found('Background job not found')
        if not jobs.request_cancel(job_id):
            return json_bad_request('This job is no longer running.', success=False)
        return json_ok(success=True, message=_('Cancelling. Entities already processed keep their notifications.'))
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/background-jobs/<job_id>/dismiss", methods=["POST"])
@permission_required("admin.communication.manage")
def api_dismiss_background_job(job_id):
    """Hide a finished job's failure notice (the job stays listed)."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.notification import assignment_notification_jobs as jobs

        if jobs.get_job(job_id) is None:
            return json_not_found('Background job not found')
        if not jobs.dismiss_job(job_id):
            return json_bad_request('Only finished jobs can be dismissed.', success=False)
        return json_ok(success=True)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/notifications/all", methods=["GET"])
@permission_required("admin.communication.manage")
def api_get_all_notifications():
    """Get a newest-first page of communications (admin view)."""
    try:
        page, per_page = validate_pagination_params(
            request.args, default_per_page=DEFAULT_CENTER_PAGE_SIZE, max_per_page=MAX_CENTER_PAGE_SIZE
        )
        center_page = fetch_communications_center_page(
            page=page,
            per_page=per_page,
            **_communications_center_filters_from_request(request.args),
        )
        notifications_data = _attach_rbac_role_codes(center_page['rows'])
        total_count = center_page['total_count']
        per_page = center_page['per_page']
        page = center_page['page']

        return json_ok(
            success=True,
            notifications=notifications_data,
            failed_email_delivery_count=center_page['failed_email_delivery_count'],
            has_more=center_page['has_more'],
            total_count=total_count,
            pagination={
                'page': page,
                'per_page': per_page,
                'total': total_count,
                'pages': (total_count + per_page - 1) // per_page if per_page else 0,
                'has_more': center_page['has_more'],
            },
        )

    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/notifications/campaigns/<int:campaign_id>/recipients", methods=["GET"])
@permission_required("admin.communication.manage")
def api_get_campaign_recipients(campaign_id):
    """Get recipients for a notification campaign"""
    try:
        # Get campaign
        campaign = NotificationCampaign.query.get_or_404(campaign_id)

        # Get user IDs from campaign
        user_ids = campaign.user_ids or []

        if not user_ids:
            return json_ok(success=True, recipients=[], total=0)

        # Get search query if provided
        search_query = request.args.get('q', '').strip().lower()

        # Query users
        query = User.query.filter(User.id.in_(user_ids))

        # Apply search filter if provided
        if search_query:
            safe_pattern = safe_ilike_pattern(search_query)
            query = query.filter(
                db.or_(
                    User.name.ilike(safe_pattern),
                    User.email.ilike(safe_pattern)
                )
            )

        # Get all matching users
        users = query.all()

        user_ids = [u.id for u in users]
        rbac_role_codes_by_user_id = AuthorizationService.prefetch_role_codes(user_ids)

        # Format results
        recipients = []
        for user in users:
            recipients.append({
                'id': user.id,
                'name': user.name or user.email,
                'email': user.email,
                'rbac_role_codes': rbac_role_codes_by_user_id.get(user.id, [])
            })

        return json_ok(success=True, recipients=recipients, total=len(recipients))

    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/email-delivery/<int:log_id>/retry", methods=["POST"])
@permission_required("admin.communication.manage")
def api_retry_email_delivery(log_id):
    """Manually retry a failed email delivery log."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.email.delivery import admin_retry_email_delivery_log

        success, message = admin_retry_email_delivery_log(log_id)
        if success:
            return json_ok(success=True, message=message)
        return json_bad_request(message, success=False)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/email-delivery/retry-failed", methods=["POST"])
@permission_required("admin.communication.manage")
def api_retry_failed_email_deliveries():
    """Manually retry all failed email delivery logs (or a subset by log id)."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.email.delivery import admin_retry_failed_email_delivery_logs

        data = get_json_safe() or {}
        log_ids = data.get('log_ids')
        if log_ids is not None and not isinstance(log_ids, list):
            return json_bad_request('log_ids must be a list when provided')

        result = admin_retry_failed_email_delivery_logs(log_ids=log_ids)
        overall_success = result['failure_count'] == 0 and result['attempted'] > 0
        message = (
            f"Retried {result['attempted']} email(s): "
            f"{result['success_count']} sent, {result['failure_count']} failed."
        )
        if result.get('remaining_count'):
            message += f" {result['remaining_count']} more queued — retry again to continue."
        return json_ok(success=overall_success, message=message, **result)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/email-delivery/<int:log_id>/cancel", methods=["POST"])
@permission_required("admin.communication.manage")
def api_cancel_email_delivery(log_id):
    """Dismiss a failed email delivery log without retrying."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.email.delivery import cancel_email_delivery_log

        success, message = cancel_email_delivery_log(log_id)
        if success:
            return json_ok(success=True, message=message)
        return json_bad_request(message, success=False)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


@bp.route("/api/communications/email-delivery/cancel-failed", methods=["POST"])
@permission_required("admin.communication.manage")
def api_cancel_failed_email_deliveries():
    """Dismiss failed email delivery logs (all or selected log ids)."""
    enforce_api_or_csrf_protection()
    try:
        from app.services.email.delivery import admin_cancel_email_delivery_logs

        data = get_json_safe() or {}
        log_ids = data.get('log_ids')
        if log_ids is not None and not isinstance(log_ids, list):
            return json_bad_request('log_ids must be a list when provided')

        result = admin_cancel_email_delivery_logs(log_ids=log_ids)
        message = (
            f"Dismissed {result['success_count']} email failure(s)."
            if result['success_count']
            else 'No email failures were dismissed.'
        )
        if result['failure_count']:
            message += f" {result['failure_count']} could not be dismissed."
        return json_ok(success=result['failure_count'] == 0, message=message, **result)
    except Exception as e:
        return handle_json_view_exception(e, GENERIC_ERROR_MESSAGE, status_code=500)


def _b64decode_utf8(value: str) -> str:
    import base64

    if not value or not isinstance(value, str):
        return ""
    try:
        return base64.b64decode(value).decode("utf-8")
    except Exception:
        return ""


@bp.route("/api/communication/campaign-email-templates", methods=["POST"])
@permission_required("admin.settings.manage")
def api_campaign_email_templates_save():
    """Save campaign email templates (HTML + compose defaults)."""
    from flask_login import current_user

    data = get_json_safe()
    templates_b64 = data.get("email_templates_b64") or {}
    metadata = data.get("template_metadata") or {}

    if templates_b64 and not isinstance(templates_b64, dict):
        return json_bad_request("email_templates_b64 must be an object")
    if metadata and not isinstance(metadata, dict):
        return json_bad_request("template_metadata must be an object")

    email_templates_data: dict = {}
    for tpl_key in CAMPAIGN_EMAIL_TEMPLATE_KEYS:
        raw_lang_map = templates_b64.get(tpl_key) if isinstance(templates_b64, dict) else None
        if not raw_lang_map or not isinstance(raw_lang_map, dict):
            email_templates_data[tpl_key] = {}
            continue
        decoded_langs: dict = {}
        for lang, encoded in raw_lang_map.items():
            if not isinstance(lang, str) or not lang.strip():
                continue
            decoded = _b64decode_utf8(encoded)
            if decoded and decoded.strip():
                decoded_langs[lang.strip()] = decoded
        email_templates_data[tpl_key] = decoded_langs

    user_id = current_user.id if current_user.is_authenticated else None
    try:
        ok = set_all_campaign_email_templates(
            email_templates_data,
            metadata=metadata,
            user_id=user_id,
        )
    except ValueError:
        return json_bad_request("Invalid campaign email template data.")
    except Exception as e:
        current_app.logger.warning("Save campaign email templates failed: %s", e, exc_info=True)
        return json_server_error("Failed to save campaign email templates.")
    return json_ok(success=ok)


@bp.route("/api/communication/campaign-email-template-preview", methods=["POST"])
@permission_required("admin.settings.manage")
def api_campaign_email_template_preview():
    from app.routes.admin.settings import _parse_email_template_api_request_body
    from app.services.email.preview_context import get_campaign_email_template_preview_context
    from app.services.email.rendering import (
        render_admin_email_template_for_preview,
        sanitize_admin_email_html_for_api,
    )

    data, parse_err = _parse_email_template_api_request_body()
    if parse_err:
        return parse_err
    template_key = (data.get("template_key") or "").strip()
    html_b64 = data.get("html_b64")
    template_language = data.get("template_language") or data.get("lang")
    if template_key not in CAMPAIGN_EMAIL_TEMPLATE_KEYS:
        return json_bad_request("Invalid or missing template_key.")
    if not isinstance(html_b64, str) or not html_b64.strip():
        return json_bad_request("html_b64 is required.")

    source = _b64decode_utf8(html_b64)
    if not source.strip():
        return json_bad_request("Template content is empty or could not be decoded.")

    context = get_campaign_email_template_preview_context(template_key, template_language=template_language)
    rendered, err = render_admin_email_template_for_preview(source, **context)
    if err:
        return json_bad_request(err)
    return json_ok(html=sanitize_admin_email_html_for_api(rendered))


@bp.route("/api/communication/campaign-email-compose-preview", methods=["POST"])
@permission_required("admin.communication.manage")
def api_campaign_email_compose_preview():
    """Preview campaign email HTML using compose form title and message."""
    from app.routes.admin.settings import _parse_email_template_api_request_body
    from app.services.email.preview_context import get_campaign_compose_preview_context
    from app.services.email.rendering import (
        render_admin_email_template_for_preview,
        sanitize_admin_email_html_for_api,
    )

    data, parse_err = _parse_email_template_api_request_body()
    if parse_err:
        return parse_err
    template_key = (data.get("template_key") or "").strip()
    html_b64 = data.get("html_b64")
    template_language = data.get("template_language") or data.get("lang")
    title = (data.get("title") or "").strip()
    message = (data.get("message") or "").strip()
    if template_key not in CAMPAIGN_EMAIL_TEMPLATE_KEYS:
        return json_bad_request("Invalid or missing template_key.")
    if not isinstance(html_b64, str) or not html_b64.strip():
        return json_bad_request("html_b64 is required.")

    source = _b64decode_utf8(html_b64)
    if not source.strip():
        return json_bad_request("Template content is empty or could not be decoded.")

    context = get_campaign_compose_preview_context(
        template_key,
        title=title,
        message=message,
        template_language=template_language,
    )
    rendered, err = render_admin_email_template_for_preview(source, **context)
    if err:
        return json_bad_request(err)
    return json_ok(html=sanitize_admin_email_html_for_api(rendered))


@bp.route("/api/communication/campaign-email-templates/seed", methods=["POST"])
@permission_required("admin.settings.manage")
def api_campaign_email_templates_seed():
    from flask_login import current_user
    from scripts.seeding.seed_campaign_email_templates import seed_campaign_templates

    data = get_json_safe() or {}
    force = bool(data.get("force"))
    try:
        stats = seed_campaign_templates(
            force=force,
            user_id=current_user.id if current_user.is_authenticated else None,
        )
    except Exception as e:
        current_app.logger.warning("Campaign email template seed failed: %s", e, exc_info=True)
        return json_server_error("Failed to seed campaign email templates.")
    return json_ok(stats=stats, force=force)


@bp.route("/api/communication/campaign-email-template-test-send", methods=["POST"])
@permission_required("admin.settings.manage")
def api_campaign_email_template_test_send():
    """Send a test email using a campaign template (unsaved editor content)."""
    from app.routes.admin.settings import (
        _parse_email_template_api_request_body,
        _personalize_email_preview_context_for_user,
        _resolve_email_template_test_recipient,
        _response_for_email_test_send_failure,
        _message_for_email_test_send_failure,
    )
    from app.services.email.client import send_email
    from app.services.email.preview_context import (
        get_campaign_email_template_preview_context,
        normalize_template_language,
    )
    from app.services.email.rendering import (
        render_admin_email_template_for_preview,
        sanitize_admin_email_html_for_api,
    )

    data, parse_err = _parse_email_template_api_request_body()
    if parse_err:
        return parse_err

    recipient_email, recipient_user, recipient_err = _resolve_email_template_test_recipient(data)
    if recipient_err:
        return recipient_err

    template_key = (data.get("template_key") or "").strip()
    html_b64 = data.get("html_b64")
    template_language = data.get("template_language") or data.get("lang")
    if template_key not in CAMPAIGN_EMAIL_TEMPLATE_KEYS:
        return json_bad_request("Invalid or missing template_key.")
    if not isinstance(html_b64, str) or not html_b64.strip():
        return json_bad_request("html_b64 is required.")

    source = _b64decode_utf8(html_b64)
    if not source.strip():
        return json_bad_request("Template content is empty or could not be decoded.")

    tlang = normalize_template_language(template_language)
    context = get_campaign_email_template_preview_context(template_key, template_language=template_language)
    if recipient_user is not None:
        context = _personalize_email_preview_context_for_user(context, recipient_user)
    rendered, err = render_admin_email_template_for_preview(source, **context)
    if err:
        return json_bad_request(err)
    if not (rendered or "").strip():
        return json_bad_request("Rendered message is empty.")

    meta = get_campaign_compose_templates().get(template_key) or {}
    label = (meta.get("label") or template_key).strip()
    subject = f"[Test email] {label} ({tlang})"

    try:
        failure: list = []
        ok = send_email(
            subject=subject,
            recipients=[recipient_email],
            html=sanitize_admin_email_html_for_api(rendered),
            sender=current_app.config.get("MAIL_DEFAULT_SENDER"),
            _failure_info=failure,
        )
    except Exception as e:
        current_app.logger.warning("Campaign email template test send failed: %s", e, exc_info=True)
        return json_server_error("Failed to send email. Check mail configuration and logs.")

    if not ok:
        msg = _message_for_email_test_send_failure(failure)
        return _response_for_email_test_send_failure(failure, msg)

    return json_ok(success=True, sent_to=recipient_email, subject=subject)
