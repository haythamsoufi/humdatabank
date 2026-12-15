from flask import current_app, url_for
from app.services.email.rendering import render_admin_email_template
from app.services.email.client import send_email
from app.services.email.delivery import log_email_attempt, mark_email_sent, mark_email_failed_or_unknown
from app.utils.common.datetime_helpers import utcnow
from app.utils.organization.organization_helpers import (
    get_org_name, get_org_short_name, get_org_copyright_year, get_org_team_email
)
from app.services.platform.app_settings_service import get_email_template
import logging
from contextlib import suppress
from markupsafe import escape

def normalize_sector_data(sector_data, is_sector=True):
    """
    Normalize sector/subsector data for comparison.
    Handles both old string format and new JSON format.
    Converts IDs to names for proper comparison.
    Returns a normalized string for comparison.
    """
    if sector_data is None:
        return None

    if isinstance(sector_data, dict):
        # New JSON format with primary/secondary/tertiary
        parts = []

        # Helper function to convert ID to name if needed
        def convert_id_to_name(value, is_sector=True):
            if isinstance(value, str):
                return value.strip()
            elif isinstance(value, int):
                # Try to convert ID to name
                try:
                    from flask import current_app
                    from app.models import Sector, SubSector

                    if is_sector:
                        sector = Sector.query.get(value)
                        return sector.name if sector else str(value)
                    else:
                        subsector = SubSector.query.get(value)
                        return subsector.name if subsector else str(value)
                except Exception as e:
                    current_app.logger.debug("sector/subsector name lookup failed: %s", e)
                    return str(value)
            else:
                return str(value)

        if sector_data.get('primary'):
            parts.append(convert_id_to_name(sector_data['primary'], is_sector))
        if sector_data.get('secondary'):
            parts.append(convert_id_to_name(sector_data['secondary'], is_sector))
        if sector_data.get('tertiary'):
            parts.append(convert_id_to_name(sector_data['tertiary'], is_sector))

        result = ' | '.join(parts) if parts else None
        return result
    else:
        # Old string format - handle both string and integer values
        if isinstance(sector_data, str):
            stripped = sector_data.strip()
            result = stripped if stripped else None
        else:
            result = str(sector_data) if sector_data else None

        return result

def create_comparison_table(suggestion, original_indicator):
    """Create HTML table comparing original vs suggested values"""
    fields = [
        ('Indicator Name', 'name', 'indicator_name'),  # (display_name, original_field, suggested_field)
        ('Definition', 'definition', 'definition'),
        ('Type', 'type', 'type'),
        ('Unit', 'unit', 'unit'),
        ('Sector', 'sector', 'sector'),
        ('Sub-sector', 'sub_sector', 'sub_sector'),
        ('Emergency Context', 'emergency', 'emergency'),
        ('Related Programs', 'related_programs_list', 'related_programs')
    ]

    table_rows = []
    for field_name, original_field, suggested_field in fields:
        # Get original value from the indicator
        original_value = getattr(original_indicator, original_field, None) if original_indicator else None
        suggested_value = getattr(suggestion, suggested_field, None)

        # Format display values
        if original_field == 'emergency':
            original_display = 'Yes' if original_value else 'No' if original_value is not None else 'Not provided'
            suggested_display = 'Yes' if suggested_value else 'No'
        elif original_field == 'sector':
            # Format sector display - show empty if no original data
            if original_indicator and original_indicator.sector:
                # Use normalize_sector_data to convert IDs to names for display
                normalized_original = normalize_sector_data(original_indicator.sector, is_sector=True)
                if normalized_original:
                    # Format the normalized data for display
                    if isinstance(original_indicator.sector, dict):
                        original_parts = []
                        if original_indicator.sector.get('primary'):
                            # Convert ID to name for display
                            primary_name = normalize_sector_data({'primary': original_indicator.sector['primary']}, is_sector=True)
                            original_parts.append(f"Primary: {primary_name}")
                        if original_indicator.sector.get('secondary'):
                            # Convert ID to name for display
                            secondary_name = normalize_sector_data({'primary': original_indicator.sector['secondary']}, is_sector=True)
                            original_parts.append(f"Secondary: {secondary_name}")
                        if original_indicator.sector.get('tertiary'):
                            # Convert ID to name for display
                            tertiary_name = normalize_sector_data({'primary': original_indicator.sector['tertiary']}, is_sector=True)
                            original_parts.append(f"Tertiary: {tertiary_name}")
                        original_display = ' | '.join(original_parts) if original_parts else ''
                    else:
                        original_display = normalized_original
                else:
                    original_display = ''
            else:
                original_display = ''

            # Format suggested sector - handle both old string format and new JSON format
            if suggestion.sector:
                if isinstance(suggestion.sector, dict):
                    # New JSON format with primary/secondary/tertiary
                    sector_parts = []
                    if suggestion.sector.get('primary'):
                        sector_parts.append(f"Primary: {suggestion.sector['primary']}")
                    if suggestion.sector.get('secondary'):
                        sector_parts.append(f"Secondary: {suggestion.sector['secondary']}")
                    if suggestion.sector.get('tertiary'):
                        sector_parts.append(f"Tertiary: {suggestion.sector['tertiary']}")
                    suggested_display = ' | '.join(sector_parts) if sector_parts else ''
                else:
                    # Old string format
                    suggested_display = str(suggestion.sector)
            else:
                suggested_display = ''
        elif original_field == 'sub_sector':
            # Format sub-sector display - show empty if no original data
            if original_indicator and original_indicator.sub_sector:
                # Use normalize_sector_data to convert IDs to names for display
                normalized_original = normalize_sector_data(original_indicator.sub_sector, is_sector=False)
                if normalized_original:
                    # Format the normalized data for display
                    if isinstance(original_indicator.sub_sector, dict):
                        original_parts = []
                        if original_indicator.sub_sector.get('primary'):
                            # Convert ID to name for display
                            primary_name = normalize_sector_data({'primary': original_indicator.sub_sector['primary']}, is_sector=False)
                            original_parts.append(f"Primary: {primary_name}")
                        if original_indicator.sub_sector.get('secondary'):
                            # Convert ID to name for display
                            secondary_name = normalize_sector_data({'primary': original_indicator.sub_sector['secondary']}, is_sector=False)
                            original_parts.append(f"Secondary: {secondary_name}")
                        if original_indicator.sub_sector.get('tertiary'):
                            # Convert ID to name for display
                            tertiary_name = normalize_sector_data({'primary': original_indicator.sub_sector['tertiary']}, is_sector=False)
                            original_parts.append(f"Tertiary: {tertiary_name}")
                        original_display = ' | '.join(original_parts) if original_parts else ''
                    else:
                        original_display = normalized_original
                else:
                    original_display = ''
            else:
                original_display = ''

            # Format suggested subsector - handle both old string format and new JSON format
            if suggestion.sub_sector:
                if isinstance(suggestion.sub_sector, dict):
                    # New JSON format with primary/secondary/tertiary
                    subsector_parts = []
                    if suggestion.sub_sector.get('primary'):
                        subsector_parts.append(f"Primary: {suggestion.sub_sector['primary']}")
                    if suggestion.sub_sector.get('secondary'):
                        subsector_parts.append(f"Secondary: {suggestion.sub_sector['secondary']}")
                    if suggestion.sub_sector.get('tertiary'):
                        subsector_parts.append(f"Tertiary: {suggestion.sub_sector['tertiary']}")
                    suggested_display = ' | '.join(subsector_parts) if subsector_parts else ''
                else:
                    # Old string format
                    suggested_display = str(suggestion.sub_sector)
            else:
                suggested_display = ''
        elif original_field == 'related_programs_list':
            original_list = getattr(original_indicator, 'related_programs_list', None) if original_indicator else None
            original_display = ', '.join(original_list) if original_list else ''
            suggested_display = str(suggested_value) if suggested_value else ''
        else:
            # Format regular values - show empty if no original data
            original_display = str(original_value) if original_value is not None else ''
            suggested_display = str(suggested_value) if suggested_value is not None else ''

        # Determine if value changed
        # For comparison, we need to handle the special cases properly
        if original_field == 'emergency':
            original_compare = original_value
            suggested_compare = suggested_value
        elif original_field == 'sector':
            # Normalize sector data for comparison
            original_compare = normalize_sector_data(original_indicator.sector if original_indicator else None, is_sector=True)
            suggested_compare = normalize_sector_data(suggestion.sector, is_sector=True)
        elif original_field == 'sub_sector':
            # Normalize subsector data for comparison
            original_compare = normalize_sector_data(original_indicator.sub_sector if original_indicator else None, is_sector=False)
            suggested_compare = normalize_sector_data(suggestion.sub_sector, is_sector=False)
        elif original_field == 'related_programs_list':
            original_compare = ', '.join(getattr(original_indicator, 'related_programs_list', None) or [])
            suggested_compare = str(suggested_value or '')
        else:
            original_compare = original_value
            suggested_compare = suggested_value

        # Determine if value changed
        # Treat None and empty string as equivalent for empty values
        original_is_empty = original_compare is None or original_compare == ""
        suggested_is_empty = suggested_compare is None or suggested_compare == ""

        if original_is_empty and suggested_is_empty:
            is_changed = False
        elif original_is_empty or suggested_is_empty:
            is_changed = True
        else:
            is_changed = original_compare != suggested_compare



        # Apply styling
        original_class = 'unchanged' if not is_changed else 'changed'
        suggested_class = 'unchanged' if not is_changed else 'changed'

        safe_field_name = escape(field_name)
        safe_original_display = escape(original_display) if original_display else ''
        safe_suggested_display = escape(suggested_display) if suggested_display else ''

        table_rows.append(f"""
            <tr>
                <td><strong>{safe_field_name}</strong></td>
                <td class="{original_class}">{safe_original_display}</td>
                <td class="{suggested_class}">{safe_suggested_display}</td>
            </tr>
        """)

    return f"""
        <table class="comparison-table">
            <thead>
                <tr>
                    <th>Field</th>
                    <th>Original Value</th>
                    <th>Suggested Value</th>
                </tr>
            </thead>
            <tbody>
                {''.join(table_rows)}
            </tbody>
        </table>
        <p><em>Highlighted rows show the changes you suggested.</em></p>
    """

def create_new_indicator_details(suggestion):
    """Create HTML list for new indicator details"""
    fields = [
        ('Indicator Name', suggestion.indicator_name),
        ('Definition', suggestion.definition),
        ('Type', suggestion.type),
        ('Unit', suggestion.unit),
        ('Emergency Context', 'Yes' if suggestion.emergency else 'No'),
        ('Related Programs', suggestion.related_programs)
    ]

    list_items = []
    for field_name, value in fields:
        if value is not None:
            display_value = str(value)
        else:
            display_value = 'Not provided'
        list_items.append(
            f'<li><strong>{escape(field_name)}:</strong> {escape(display_value)}</li>'
        )

    # Handle sector and subsector separately for better formatting
    if suggestion.sector:
        if isinstance(suggestion.sector, dict):
            sector_parts = []
            if suggestion.sector.get('primary'):
                sector_parts.append(f"Primary: {suggestion.sector['primary']}")
            if suggestion.sector.get('secondary'):
                sector_parts.append(f"Secondary: {suggestion.sector['secondary']}")
            if suggestion.sector.get('tertiary'):
                sector_parts.append(f"Tertiary: {suggestion.sector['tertiary']}")
            sector_display = ' | '.join(sector_parts) if sector_parts else 'Not provided'
        else:
            sector_display = str(suggestion.sector)
        list_items.append(f'<li><strong>Sector:</strong> {escape(sector_display)}</li>')
    else:
        list_items.append('<li><strong>Sector:</strong> Not provided</li>')

    if suggestion.sub_sector:
        if isinstance(suggestion.sub_sector, dict):
            subsector_parts = []
            if suggestion.sub_sector.get('primary'):
                subsector_parts.append(f"Primary: {suggestion.sub_sector['primary']}")
            if suggestion.sub_sector.get('secondary'):
                subsector_parts.append(f"Secondary: {suggestion.sub_sector['secondary']}")
            if suggestion.sub_sector.get('tertiary'):
                subsector_parts.append(f"Tertiary: {suggestion.sub_sector['tertiary']}")
            subsector_display = ' | '.join(subsector_parts) if subsector_parts else 'Not provided'
        else:
            subsector_display = str(suggestion.sub_sector)
        list_items.append(f'<li><strong>Sub-sector:</strong> {escape(subsector_display)}</li>')
    else:
        list_items.append('<li><strong>Sub-sector:</strong> Not provided</li>')

    return f"""
        <ul class="new-indicator-list">
            {''.join(list_items)}
        </ul>
    """

def send_suggestion_confirmation_email(suggestion):
    """
    Send a confirmation email to the submitter of an indicator suggestion.

    Args:
        suggestion: IndicatorSuggestion instance
    """
    try:
        # Get email template from database or use default
        default_template = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Indicator Suggestion Confirmation</title>
            <style>body{margin:0;padding:0;background:#eef2f7;color:#1f2937;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;line-height:1.65;-webkit-font-smoothing:antialiased}.email-outer{max-width:960px;width:100%;margin:0 auto;padding:28px 20px;box-sizing:border-box}.email-card{background:#fff;border:1px solid #e2e8f0}.email-header{background:#0d9488;color:#fff;padding:32px 40px;text-align:center}.email-header h1{margin:0 0 8px;font-size:26px;font-weight:600;letter-spacing:-.02em}.email-header h2{margin:0;font-size:18px;font-weight:500;opacity:.95}.email-body{padding:36px 40px 32px;background:#fff}.email-body p{margin:0 0 16px}.email-body ul{margin:8px 0 0;padding-left:22px}.email-body li{margin:8px 0}.email-footer{padding:22px 40px;text-align:center;font-size:12px;color:#64748b;background:#f8fafc;border-top:1px solid #e2e8f0}.email-footer p{margin:6px 0}.highlight{background:#f0fdfa;border:1px solid #99f6e4;border-left:4px solid #0d9488;padding:20px 22px;margin:22px 0;font-size:14px}.details{background:#f8fafc;border:1px solid #e2e8f0;padding:22px 24px;margin:20px 0}.details h3{margin:0 0 14px;font-size:17px;color:#0f172a;font-weight:600}.comparison-table{width:100%;border-collapse:collapse;margin:12px 0;font-size:14px}.comparison-table th,.comparison-table td{border:1px solid #e2e8f0;padding:10px 12px;text-align:left}.comparison-table th{background:#f1f5f9;font-weight:600;color:#334155}.unchanged{color:#64748b}.changed{background:#fffbeb;font-weight:600;color:#92400e}.new-indicator-list{list-style:none;padding:0;margin:0}.new-indicator-list li{padding:10px 0;border-bottom:1px solid #e2e8f0}.new-indicator-list li:last-child{border-bottom:none}.new-indicator-list strong{color:#0d9488}</style>
        </head>
        <body>
            <div class="email-outer">
                <div class="email-card">
                    <div class="email-header">
                        <h1>{{ org_name }}</h1>
                        <h2>Indicator Suggestion Confirmation</h2>
                    </div>
                    <div class="email-body">
                        <p>Dear {{ submitter_name }},</p>
                        <p>Thank you for submitting your indicator suggestion to {{ org_name }}. We have received your submission and it is currently under review.</p>
                        <div class="highlight">
                            <strong>Submission Details:</strong><br>
                            <strong>Type:</strong> {{ suggestion_type_display }}<br>
                            <strong>Indicator Name:</strong> {{ indicator_name }}<br>
                            <strong>Submitted:</strong> {{ submitted_date }}
                        </div>
                        <div class="details">
                            <h3>Suggestion Details:</h3>
                            {{ suggestion_details | safe }}
                        </div>
                        <div class="details">
                            <h3>What happens next?</h3>
                            <ul>
                                <li>Our team will review your suggestion as soon as possible</li>
                                <li>If approved, the indicator will be added to our indicator bank</li>
                                <li>If we need additional information, we'll contact you at this email address</li>
                            </ul>
                        </div>
                        {% if team_email %}
                        <p>If you have any questions about your submission, contact us at <a href="mailto:{{ team_email }}">{{ team_email }}</a>, or reply to this email.</p>
                        {% else %}
                        <p>If you have any questions about your submission, reply to this email.</p>
                        {% endif %}
                        <p>Best regards,<br>The {{ org_name }} Team</p>
                    </div>
                    <div class="email-footer">
                        {% if team_email %}
                        <p>This message was sent by {{ org_name }}. You can reply to this email or write to {{ team_email }}.</p>
                        {% else %}
                        <p>This message was sent by {{ org_name }}. You can reply to this email if you have questions.</p>
                        {% endif %}
                        <p>&copy; {{ copyright_year }} {{ org_name }}. All rights reserved.</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        # Load template from database with fallback to default
        html_template = get_email_template('email_template_suggestion_confirmation', default_template)

        # Prepare email content
        subject = f"Indicator Suggestion Confirmation - {suggestion.indicator_name}"

        # Format the suggestion type for display
        suggestion_type_display = suggestion.suggestion_type_display

        # Format the submission date
        from app.utils.common.datetime_helpers import format_in_org_timezone

        submitted_date = format_in_org_timezone(
            suggestion.submitted_at, "%B %d, %Y at %I:%M %p"
        )

        # Determine if this is a correction or new indicator
        is_correction = suggestion.suggestion_type in ['correction', 'improvement']

        if is_correction:
            # Get the original indicator data for comparison using the relationship
            original_indicator = suggestion.indicator

            # Create comparison table content
            suggestion_details = create_comparison_table(suggestion, original_indicator)
        else:
            # Create simple list for new indicators
            suggestion_details = create_new_indicator_details(suggestion)

        # Get organization branding
        org_name = get_org_name()
        copyright_year = get_org_copyright_year()
        team_email = get_org_team_email()

        # Render the HTML template
        html_content = render_admin_email_template(
            html_template,
            submitter_name=suggestion.submitter_name,
            suggestion_type_display=suggestion_type_display,
            indicator_name=suggestion.indicator_name,
            submitted_date=submitted_date,
            suggestion_details=suggestion_details,
            org_name=org_name,
            copyright_year=copyright_year,
            team_email=team_email,
        )

        # Send the email (replyable address)
        bcc_email = team_email or current_app.config.get('MAIL_DEFAULT_SENDER')
        send_email(
            subject=subject,
            recipients=[suggestion.submitter_email],
            html=html_content,
            sender=current_app.config['MAIL_DEFAULT_SENDER'],
            bcc=[bcc_email] if bcc_email else None,
        )

        current_app.logger.info(f"Confirmation email sent to {suggestion.submitter_email} for suggestion ID {suggestion.id}")
        return True

    except Exception as e:
        current_app.logger.error(f"Failed to send confirmation email to {suggestion.submitter_email}: {str(e)}")
        return False

def send_admin_notification_email(suggestion):
    """
    Send a notification email to administrators about a new suggestion.

    Args:
        suggestion: IndicatorSuggestion instance
    """
    try:
        admin_emails = list(current_app.config.get('ADMIN_EMAILS') or [])
        if not admin_emails:
            current_app.logger.warning("No admin emails configured for notification")
            return False

        # Get email template from database or use default
        default_template = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>New Indicator Suggestion</title>
            <style>
                body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
                  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                  line-height: 1.65; -webkit-font-smoothing: antialiased; }
                .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
                .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
                .email-header { background: #0d9488; color: #ffffff; padding: 32px 40px; text-align: center; }
                .email-header h1 { margin: 0 0 8px; font-size: 26px; font-weight: 600; letter-spacing: -0.02em; }
                .email-header h2 { margin: 0; font-size: 18px; font-weight: 500; opacity: 0.95; }
                .email-body { padding: 36px 40px 32px; background: #ffffff; }
                .email-body p { margin: 0 0 16px; }
                .email-footer { padding: 22px 40px; text-align: center; font-size: 12px; color: #64748b;
                  background: #f8fafc; border-top: 1px solid #e2e8f0; }
                .highlight { background: #f0fdfa; border: 1px solid #99f6e4; border-left: 4px solid #0d9488;
                  padding: 20px 22px; margin: 22px 0; font-size: 14px; }
                .details { background: #f8fafc; border: 1px solid #e2e8f0; padding: 22px 24px; margin: 20px 0; }
                .details h3 { margin: 0 0 14px; font-size: 17px; color: #0f172a; font-weight: 600; }
                .action-button { display: inline-block; background: #0d9488; color: #ffffff !important; padding: 12px 24px;
                  text-decoration: none; font-weight: 600; font-size: 15px; margin: 8px 0; border: 1px solid #0f766e; }
                .comparison-table { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 14px; }
                .comparison-table th, .comparison-table td { border: 1px solid #e2e8f0; padding: 10px 12px; text-align: left; }
                .comparison-table th { background: #f1f5f9; font-weight: 600; color: #334155; }
                .unchanged { color: #64748b; }
                .changed { background: #fffbeb; font-weight: 600; color: #92400e; }
                .new-indicator-list { list-style: none; padding: 0; margin: 0; }
                .new-indicator-list li { padding: 10px 0; border-bottom: 1px solid #e2e8f0; }
                .new-indicator-list li:last-child { border-bottom: none; }
                .new-indicator-list strong { color: #0d9488; }
            </style>
        </head>
        <body>
            <div class="email-outer">
                <div class="email-card">
                    <div class="email-header">
                        <h1>{{ org_name }}</h1>
                        <h2>New Indicator Suggestion</h2>
                    </div>
                    <div class="email-body">
                        <p>A new indicator suggestion has been submitted and requires review.</p>
                        <div class="highlight">
                            <strong>Submission Details:</strong><br>
                            <strong>Submitter:</strong> {{ submitter_name }} ({{ submitter_email }})<br>
                            <strong>Type:</strong> {{ suggestion_type_display }}<br>
                            <strong>Indicator Name:</strong> {{ indicator_name }}<br>
                            <strong>Submitted:</strong> {{ submitted_date }}
                        </div>
                        <div class="details">
                            <h3>Suggestion Details:</h3>
                            {{ suggestion_details | safe }}
                            <p><strong>Reason:</strong> {{ reason }}</p>
                            {% if additional_notes %}
                            <p><strong>Additional Notes:</strong> {{ additional_notes }}</p>
                            {% endif %}
                        </div>
                        <p><a href="{{ admin_url }}" class="action-button">Review Suggestion</a></p>
                    </div>
                    <div class="email-footer">
                        <p>&copy; {{ copyright_year }} {{ org_name }}. All rights reserved.</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        # Load template from database with fallback to default
        html_template = get_email_template('email_template_admin_notification', default_template)

        # Prepare email content
        subject = f"New Indicator Suggestion: {suggestion.indicator_name}"

        # Format the suggestion type for display
        suggestion_type_display = suggestion.suggestion_type_display

        # Format the submission date
        from app.utils.common.datetime_helpers import format_in_org_timezone

        submitted_date = format_in_org_timezone(
            suggestion.submitted_at, "%B %d, %Y at %I:%M %p"
        )

        # Admin URL for the suggestion review page in Backoffice.
        # url_for needs a request (or SERVER_NAME); the public API call has one,
        # a direct send does not.
        base_url = current_app.config.get('BASE_URL', 'http://localhost:5000').rstrip("/")
        try:
            path = url_for(
                "utilities.view_indicator_suggestion",
                suggestion_id=suggestion.id,
            )
        except RuntimeError:
            path = f"/admin/indicator_suggestions/view/{suggestion.id}"
        admin_url = f"{base_url}{path}"

        # Get organization branding
        org_name = get_org_name()
        copyright_year = get_org_copyright_year()

        # Determine if this is a correction or new indicator
        is_correction = suggestion.suggestion_type in ['correction', 'improvement']

        if is_correction:
            # Get the original indicator data for comparison using the relationship
            original_indicator = suggestion.indicator

            # Create comparison table content
            suggestion_details = create_comparison_table(suggestion, original_indicator)
        else:
            # Create simple list for new indicators
            suggestion_details = create_new_indicator_details(suggestion)

        # Render the HTML template
        html_content = render_admin_email_template(
            html_template,
            submitter_name=suggestion.submitter_name,
            submitter_email=suggestion.submitter_email,
            suggestion_type_display=suggestion_type_display,
            indicator_name=suggestion.indicator_name,
            submitted_date=submitted_date,
            suggestion_details=suggestion_details,
            reason=suggestion.reason,
            additional_notes=suggestion.additional_notes or '',
            admin_url=admin_url,
            org_name=org_name,
            copyright_year=copyright_year,
        )

        # Send the email to admins (replyable address)
        team_email = get_org_team_email() or current_app.config['MAIL_DEFAULT_SENDER']
        send_email(
            subject=subject,
            recipients=admin_emails,
            html=html_content,
            sender=current_app.config['MAIL_DEFAULT_SENDER'],
            bcc=[team_email] if team_email else None,
        )

        current_app.logger.info(f"Admin notification email sent for suggestion ID {suggestion.id}")
        return True

    except Exception as e:
        current_app.logger.error(f"Failed to send admin notification email for suggestion ID {suggestion.id}: {str(e)}")
        return False


def _security_alert_fallback_html_body(context):
    """Minimal HTML when template render or sanitisation yields an empty body."""
    from markupsafe import escape

    ts = context.get("timestamp")
    if ts is not None and hasattr(ts, "strftime"):
        try:
            from app.utils.common.datetime_helpers import format_in_org_timezone

            ts_display = format_in_org_timezone(ts, "%Y-%m-%d %H:%M:%S")
        except Exception:
            ts_display = str(ts)
    else:
        ts_display = "N/A"

    event_type = escape(str(context.get("event_type_display") or context.get("event_type") or "unknown"))
    severity = escape(str(context.get("severity") or "medium"))
    desc = escape(str(context.get("description") or "No description provided"))
    admin_url = escape(str(context.get("admin_url") or ""))
    org = escape(str(context.get("org_name") or ""))

    parts = [
        "<!DOCTYPE html><html><body style=\"font-family:Arial,sans-serif;line-height:1.5;\">",
        "<h1>Security alert</h1>",
        f"<p><strong>Event:</strong> {event_type}</p>",
        f"<p><strong>Severity:</strong> {severity}</p>",
        f"<p><strong>Time:</strong> {escape(ts_display)}</p>",
        f"<p><strong>Description:</strong> {desc}</p>",
    ]
    ip = context.get("ip_address")
    if ip:
        parts.append(f"<p><strong>IP address:</strong> {escape(str(ip))}</p>")
    if context.get("user_email"):
        parts.append(
            f"<p><strong>User:</strong> {escape(str(context['user_email']))} "
            f"(ID {escape(str(context.get('user_id', '')))})</p>"
        )
    elif context.get("user_id") is not None:
        parts.append(f"<p><strong>User ID:</strong> {escape(str(context['user_id']))}</p>")
    if admin_url:
        parts.append(f"<p><a href=\"{admin_url}\">Open security dashboard</a></p>")
    if org:
        parts.append(f"<p style=\"color:#666;font-size:12px;\">{org}</p>")
    parts.append("</body></html>")
    return "".join(parts)


def send_security_alert(subject=None, event_type=None, severity=None, description=None,
                       ip_address=None, user_id=None, timestamp=None, recipients=None, **kwargs):
    """
    Send security alert email to administrators.

    Args:
        subject: Email subject (auto-generated if not provided)
        event_type: Type of security event
        severity: Severity level (low, medium, high, critical)
        description: Event description
        ip_address: IP address associated with the event
        user_id: User ID associated with the event (if applicable)
        timestamp: Event timestamp
        recipients: Optional list of email addresses to send to (overrides ADMIN_EMAILS config)
        **kwargs: Additional context data
    """
    try:
        # Get admin emails - use provided recipients or fall back to config
        admin_emails = recipients if recipients else current_app.config.get('ADMIN_EMAILS', [])
        if not admin_emails:
            current_app.logger.warning("No admin emails configured for security alerts (neither recipients parameter nor ADMIN_EMAILS config)")
            return False

        # Get user email if user_id provided
        user_email = None
        if user_id:
            try:
                from app.models import User
                user = User.query.get(user_id)
                user_email = user.email if user else None
            except Exception as e:
                # Optional enrichment only; do not break alert sending.
                current_app.logger.debug("Security alert: failed to resolve user email for user_id=%s: %s", user_id, e, exc_info=True)

        # Generate subject if not provided
        if not subject:
            severity_str = severity.upper() if severity else "ALERT"
            event_str = event_type.replace('_', ' ').title() if event_type else "Security Event"
            subject = f"Security Alert [{severity_str}]: {event_str}"

        # Get email template from database or use default
        default_template = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Security Alert</title>
            <style>
                body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
                  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                  line-height: 1.65; -webkit-font-smoothing: antialiased; }
                .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
                .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
                .email-header { background-color: #dc2626; color: #ffffff; padding: 32px 40px; text-align: center; }
                .email-header h1 { margin: 0 0 8px; font-size: 26px; font-weight: 600; letter-spacing: -0.02em; color: #ffffff; }
                .email-header p { margin: 0; font-size: 18px; font-weight: 500; opacity: 0.95; color: #ffffff; }
                .content { padding: 36px 40px 32px; background: #ffffff; }
                .content p { margin: 0 0 12px; }
                .details { background: #f8fafc; border: 1px solid #e2e8f0; padding: 22px 24px; margin: 0 0 22px; }
                .details h3 { margin: 0 0 14px; font-size: 17px; color: #0f172a; font-weight: 600; }
                .details-table { width: 100%; border-collapse: collapse; font-size: 14px; }
                .details-table td { padding: 10px 12px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }
                .details-table td:first-child { font-weight: 600; width: 28%; color: #475569; }
                .action-button { display: inline-block; background: #0d9488; color: #ffffff !important; padding: 12px 24px;
                  text-decoration: none; font-weight: 600; font-size: 15px; border: 1px solid #0f766e; }
                .muted { color: #64748b; font-size: 13px; margin-top: 20px; }
                .email-footer { padding: 22px 40px; text-align: center; font-size: 12px; color: #64748b;
                  background: #f8fafc; border-top: 1px solid #e2e8f0; }
            </style>
        </head>
        <body>
            <div class="email-outer">
                <div class="email-card">
                    <div class="email-header" style="{{ header_style }}">
                        <h1 style="margin:0 0 8px;font-size:26px;font-weight:600;line-height:1.3;color:#ffffff;">Security Alert</h1>
                        <p style="margin:0;font-size:18px;font-weight:500;line-height:1.4;opacity:0.95;color:#ffffff;">{{ event_type_display }}</p>
                    </div>
                    <div class="content">
                        <div style="{{ alert_panel_style }}">
                            <strong>Severity:</strong> {{ severity_display }}<br>
                            <strong>Time:</strong> {{ formatted_timestamp }}
                        </div>
                        <div class="details">
                            <h3>Event Details</h3>
                            <table class="details-table">
                                <tr><td>Event Type:</td><td>{{ event_type_display }}</td></tr>
                                <tr><td>Description:</td><td>{{ description or 'No description provided' }}</td></tr>
                                {% if ip_address %}<tr><td>IP Address:</td><td>{{ ip_address }}</td></tr>{% endif %}
                                {% if user_email %}<tr><td>User:</td><td>{{ user_email }} (ID: {{ user_id }})</td></tr>
                                {% elif user_id %}<tr><td>User ID:</td><td>{{ user_id }}</td></tr>{% endif %}
                            </table>
                        </div>
                        <p><a href="{{ admin_url }}" class="action-button">View Security Dashboard</a></p>
                        <p class="muted">This is an automated security alert. Please review the security dashboard for more details.</p>
                    </div>
                    <div class="email-footer">
                        <p>&copy; {{ copyright_year }} {{ org_name }}. All rights reserved.</p>
                        <p>This is an automated security monitoring alert.</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        # Load template from database with fallback to default
        html_template = get_email_template('email_template_security_alert', default_template)

        # Prepare template context
        base_url = current_app.config.get('BASE_URL', 'http://localhost:5000').rstrip("/")
        admin_url = f"{base_url}/admin/security/dashboard"

        from app.services.email.preview_context import build_security_alert_email_context

        context = build_security_alert_email_context(
            event_type=event_type,
            severity=severity,
            description=description,
            ip_address=ip_address,
            user_id=user_id,
            user_email=user_email,
            timestamp=timestamp,
            admin_url=admin_url,
            org_name=get_org_name(),
            copyright_year=get_org_copyright_year(),
        )

        # Render email content
        html_content = render_admin_email_template(html_template, **context)

        if not (html_content or "").strip():
            current_app.logger.warning(
                "Security alert template produced empty HTML; sending minimal fallback body."
            )
            html_content = _security_alert_fallback_html_body(context)

        # Send email — all system managers visible in To so they see who was notified
        success = send_email(
            subject=subject,
            recipients=admin_emails,
            html=html_content,
            sender=current_app.config.get('MAIL_DEFAULT_SENDER'),
            expose_recipients_in_to=True,
            _suppress_email_failure_security_event=True,
        )

        if success:
            current_app.logger.info(
                "Security alert email sent to %s administrator(s) for event: %s (%s)",
                len(admin_emails),
                event_type,
                ", ".join(admin_emails),
            )
        else:
            current_app.logger.error(f"Failed to send security alert email for event: {event_type} to recipients: {admin_emails}")

        return success

    except Exception as e:
        current_app.logger.error(f"Error sending security alert email: {str(e)}", exc_info=True)
        return False


def _build_welcome_email_i18n(locale: str, user_name: str, org_name: str) -> dict:
    """Return all translated prose strings needed for the welcome email template.

    Strings are resolved under *locale* via Flask-Babel's gettext so that the
    email body matches the user's stored preferred_language.  Falls back through
    English and then to plain f-strings so email delivery is never blocked.
    """
    from flask_babel import force_locale, gettext as _g

    def _make() -> dict:
        return {
            # subject and heading share the same msgid (already translated in all .po files)
            'subject': _g('Welcome to the %(org_name)s!', org_name=org_name),
            'heading': _g('Welcome to the %(org_name)s!', org_name=org_name),
            'greeting': _g('Hello %(user_name)s,', user_name=user_name),
            'intro': _g(
                "Welcome to %(org_name)s! We're excited to have you on board.",
                org_name=org_name,
            ),
            # "Getting Started" already translated in all .po files
            'getting_started_title': _g('Getting Started'),
            'getting_started_intro': _g(
                'Your account has been successfully created. To get started:'
            ),
            'step_1': _g('Log in and open your dashboard'),
            'step_2': _g('Review your assignments and reporting tasks'),
            'step_3': _g(
                "If you don't yet see the countries you need, request access from your dashboard"
            ),
            'dashboard_btn': _g('Go to Dashboard'),
            'docs_title': _g('Documentation'),
            'docs_body': _g(
                'After you sign in, open Documentation from the main navigation.'
                ' It includes getting-started guides and step-by-step user guides'
                ' for assignments, data entry, and reporting workflows.'
            ),
            'docs_btn': _g('Open documentation'),
            'help_title': _g('Need Help?'),
            'help_body': _g(
                "If you have any questions or need assistance, please don't hesitate"
                ' to contact your system administrator or support team.'
            ),
            'closing': _g('We look forward to working with you!'),
            'regards': _g('Best regards,'),
            'team': _g('%(org_name)s Team', org_name=org_name),
            'footer_note': _g('This is an automated welcome email.'),
        }

    try:
        with force_locale(locale):
            return _make()
    except Exception:
        # fall back to English
        try:
            with force_locale('en'):
                return _make()
        except Exception:
            return {
                'subject': f'Welcome to the {org_name}!',
                'heading': f'Welcome to the {org_name}!',
                'greeting': f'Hello {user_name},',
                'intro': f"Welcome to {org_name}! We're excited to have you on board.",
                'getting_started_title': 'Getting Started',
                'getting_started_intro': 'Your account has been successfully created. To get started:',
                'step_1': 'Log in and open your dashboard',
                'step_2': 'Review your assignments and reporting tasks',
                'step_3': "If you don't yet see the countries you need, request access from your dashboard",
                'dashboard_btn': 'Go to Dashboard',
                'docs_title': 'Documentation',
                'docs_body': (
                    'After you sign in, open Documentation from the main navigation.'
                    ' It includes getting-started guides and step-by-step user guides'
                    ' for assignments, data entry, and reporting workflows.'
                ),
                'docs_btn': 'Open documentation',
                'help_title': 'Need Help?',
                'help_body': (
                    "If you have any questions or need assistance, please don't hesitate"
                    ' to contact your system administrator or support team.'
                ),
                'closing': 'We look forward to working with you!',
                'regards': 'Best regards,',
                'team': f'{org_name} Team',
                'footer_note': 'This is an automated welcome email.',
            }


def _create_welcome_notification(user, org_name: str):
    """Create the in-app welcome notification linked to the welcome email."""
    from app.models.enums import NotificationType
    from app.services.notification.core import create_notification

    notifications = create_notification(
        user_ids=user.id,
        notification_type=NotificationType.account_welcome,
        title_key='notification.account_welcome.title',
        title_params={'org_name': org_name},
        message_key='notification.account_welcome.message',
        message_params={'org_name': org_name},
        related_url='/',
        priority='normal',
        icon='fa-user-check',
        category='system',
        tags=['welcome', 'onboarding'],
        respect_preferences=False,
        send_email_notifications=False,
        send_push_notifications=False,
    )
    if notifications:
        return notifications[0].id
    return None


def send_welcome_email(user, existing_log=None):
    """
    Send a welcome email to a newly registered user.
    Explains the system and how to get started, including requesting country access when needed.

    Note: Welcome emails are sent regardless of user preferences since they are
    one-time onboarding emails that users need to receive when they first register.

    Args:
        user: User instance
    """
    try:
        if not user or not user.email:
            current_app.logger.warning("Cannot send welcome email: user or email is missing")
            return False

        # Note: Welcome emails are intentionally sent regardless of notification preferences
        # because they are essential onboarding communications that users need to receive
        # when they first register. Users can disable future emails via their preferences.

        # Determine the user's preferred locale so the email body matches their language.
        from app.i18n import resolve_supported_language
        _raw_locale = getattr(user, 'preferred_language', None) or 'en'
        locale = resolve_supported_language(_raw_locale) or 'en'

        base_url = current_app.config.get('BASE_URL', 'http://localhost:5000').rstrip("/")
        dashboard_url = f"{base_url}/"
        notifications_url = f"{base_url}/notifications"
        documentation_url = f"{base_url}/help/docs/"
        # Resolve org name in the user's locale (supports locale-specific org names)
        org_name = get_org_name(locale=locale)
        copyright_year = get_org_copyright_year()

        # Derive display name before i18n so the greeting is personalised
        user_name = user.name if user.name else user.email.split('@')[0]

        # Build all locale-aware prose strings for the email template
        t = _build_welcome_email_i18n(locale, user_name, org_name)

        # Get email template from database or use default
        default_template = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>{{ t.heading }}</title>
            <style>
                body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
                  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                  line-height: 1.65; -webkit-font-smoothing: antialiased; }
                .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
                .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
                .email-header { background: #0d9488; color: #ffffff; padding: 32px 40px; text-align: center; }
                .email-header h1 { margin: 0; font-size: 28px; font-weight: 600; letter-spacing: -0.02em; }
                .email-body { padding: 36px 40px 32px; background: #ffffff; }
                .email-body p { margin: 0 0 16px; }
                .email-body ul, .email-body ol { margin: 8px 0 16px; padding-left: 24px; }
                .email-body li { margin: 8px 0; color: #334155; }
                .section { background: #f8fafc; border: 1px solid #e2e8f0; border-left: 4px solid #0d9488;
                  padding: 22px 24px; margin: 20px 0; }
                .section h3 { margin: 0 0 12px; font-size: 17px; color: #0f172a; font-weight: 600; }
                .section p { color: #475569; margin: 0 0 10px; }
                .action-button { display: inline-block; background: #0d9488; color: #ffffff !important; padding: 12px 24px;
                  text-decoration: none; font-weight: 600; font-size: 15px; margin: 10px 0 0; border: 1px solid #0f766e; }
                .highlight { background: #f0fdfa; border: 1px solid #99f6e4; border-left: 4px solid #0d9488;
                  padding: 16px 18px; margin: 16px 0 0; font-size: 14px; color: #334155; }
                .email-footer { padding: 22px 40px; text-align: center; font-size: 12px; color: #64748b;
                  background: #f8fafc; border-top: 1px solid #e2e8f0; }
                .email-footer p { margin: 6px 0; }
            </style>
        </head>
        <body>
            <div class="email-outer">
                <div class="email-card">
                    <div class="email-header">
                        <h1>{{ t.heading }}</h1>
                    </div>
                    <div class="email-body">
                        <p>{{ t.greeting }}</p>
                        <p>{{ t.intro }}</p>
                        <div class="section">
                            <h3>{{ t.getting_started_title }}</h3>
                            <p>{{ t.getting_started_intro }}</p>
                            <ul>
                                <li>{{ t.step_1 }}</li>
                                <li>{{ t.step_2 }}</li>
                                <li>{{ t.step_3 }}</li>
                            </ul>
                            <a href="{{ dashboard_url }}" class="action-button">{{ t.dashboard_btn }}</a>
                        </div>
                        <div class="section">
                            <h3>{{ t.docs_title }}</h3>
                            <p>{{ t.docs_body }}</p>
                            <a href="{{ documentation_url }}" class="action-button">{{ t.docs_btn }}</a>
                        </div>
                        <div class="section">
                            <h3>{{ t.help_title }}</h3>
                            <p>{{ t.help_body }}</p>
                        </div>
                        <p>{{ t.closing }}</p>
                        <p>{{ t.regards }}<br>{{ t.team }}</p>
                    </div>
                    <div class="email-footer">
                        <p>&copy; {{ copyright_year }} {{ org_name }}. All rights reserved.</p>
                        <p>{{ t.footer_note }}</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
        # Load template from database — fetch the per-language version when the admin
        # has provided one; falls back to English then to the built-in default_template.
        html_template = get_email_template('email_template_welcome', default_template, language=locale)

        # Prepare context — t carries all locale-aware prose for the template
        context = {
            'user_name': user_name,
            'dashboard_url': dashboard_url,
            'notifications_url': notifications_url,
            'documentation_url': documentation_url,
            'org_name': org_name,
            'copyright_year': copyright_year,
            't': t,
        }

        # Render email content
        html_content = render_admin_email_template(html_template, **context)

        if existing_log and existing_log.notification_id:
            notification_id = existing_log.notification_id
        else:
            notification_id = _create_welcome_notification(user, org_name)

        log = existing_log
        if not log:
            log = log_email_attempt(notification_id, user.id, user.email, t['subject'])
        elif notification_id and not log.notification_id:
            log.notification_id = notification_id
            from app.extensions import db
            db.session.commit()

        # Send email
        _failure_info: list = []
        try:
            success = send_email(
                subject=t['subject'],
                recipients=[user.email],
                html=html_content,
                sender=current_app.config.get('MAIL_NOREPLY_SENDER', current_app.config.get('MAIL_DEFAULT_SENDER')),
                _failure_info=_failure_info,
            )

            if success:
                mark_email_sent(log.id)
                current_app.logger.info(f"Welcome email sent to {user.email}")
            else:
                mark_email_failed_or_unknown(log.id, "Email send returned False", _failure_info[-1] if _failure_info else None)
                current_app.logger.error(f"Failed to send welcome email to {user.email}")

            return success

        except Exception as e:
            mark_email_failed_or_unknown(log.id, str(e), _failure_info[-1] if _failure_info else None)
            current_app.logger.error(f"Error sending welcome email to {user.email}: {str(e)}")
            return False

    except Exception as e:
        current_app.logger.error(f"Error in send_welcome_email: {str(e)}", exc_info=True)
        return False


def get_fds_access_request_digest_default_template() -> str:
    """Inline fallback HTML for the FDS access request daily digest email."""
    return """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Country Access Requests</title>
            <style>
                body { margin: 0; padding: 0; background: #eef2f7; color: #1f2937;
                  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
                  line-height: 1.65; -webkit-font-smoothing: antialiased; }
                .email-outer { max-width: 960px; width: 100%; margin: 0 auto; padding: 28px 20px; box-sizing: border-box; }
                .email-card { background: #ffffff; border: 1px solid #e2e8f0; }
                .email-header { background: #0d9488; color: #ffffff; padding: 32px 40px; text-align: center; }
                .email-header h1 { margin: 0 0 8px; font-size: 26px; font-weight: 600; letter-spacing: -0.02em; }
                .email-header h2 { margin: 0; font-size: 18px; font-weight: 500; opacity: 0.95; }
                .email-body { padding: 36px 40px 32px; background: #ffffff; }
                .email-body p { margin: 0 0 16px; }
                .email-footer { padding: 22px 40px; text-align: center; font-size: 12px; color: #64748b;
                  background: #f8fafc; border-top: 1px solid #e2e8f0; }
                .action-button { display: inline-block; background: #0d9488; color: #ffffff !important; padding: 12px 24px;
                  text-decoration: none; font-weight: 600; font-size: 15px; margin: 16px 0 0; border: 1px solid #0f766e; }
                .request-table { width: 100%; border-collapse: collapse; margin: 20px 0; font-size: 14px; }
                .request-table th, .request-table td { border: 1px solid #e2e8f0; padding: 10px 12px; text-align: left; vertical-align: top; }
                .request-table th { background: #f1f5f9; font-weight: 600; color: #334155; }
                .muted { color: #64748b; font-size: 13px; }
            </style>
        </head>
        <body>
            <div class="email-outer">
                <div class="email-card">
                    <div class="email-header">
                        <h1>{{ org_name }}</h1>
                        <h2>Pending Country Access Requests</h2>
                    </div>
                    <div class="email-body">
                        <p>Hello {{ user_name }},</p>
                        <p>You have <strong>{{ request_count }}</strong> country access request(s) waiting for your review as the assigned FDS member.</p>
                        <table class="request-table">
                            <thead>
                                <tr>
                                    <th>User</th>
                                    <th>Country</th>
                                    <th>Requested</th>
                                </tr>
                            </thead>
                            <tbody>
                                {{ request_rows_html | safe }}
                            </tbody>
                        </table>
                        <p><a href="{{ access_requests_url }}" class="action-button">Review access requests</a></p>
                    </div>
                    <div class="email-footer">
                        <p>&copy; {{ copyright_year }} {{ org_name }}. All rights reserved.</p>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """
