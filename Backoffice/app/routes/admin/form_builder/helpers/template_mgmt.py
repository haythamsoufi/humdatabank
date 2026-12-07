"""Template management helpers (draft versioning, pages, sharing, access)."""

from flask import flash, current_app, redirect, url_for
from flask_login import current_user
from app import db
from app.models import (
    FormTemplate, FormPage, FormSection, FormItem, FormTemplateVersion, TemplateShare, User
)
from app.routes.admin.shared import check_template_access
from app.services.platform.user_analytics_service import log_admin_action
from app.utils.common.datetime_helpers import utcnow
from sqlalchemy import func
from config.config import Config
from .cloning import _clone_template_structure
from app.utils.common.json_helpers import deep_copy_json as _deep_copy_json_value
import json


from app.services.forms.template_versioning import _get_or_create_draft_version  # noqa: F401 (moved)


class PageInUseError(Exception):
    """Raised when removing a page would erase workflow progress recorded against it."""


def _pages_with_workflow_progress(page_ids):
    """Subset of ``page_ids`` that have any status beyond not_started on any assignment."""
    from app.models import AssignmentPageStatus
    from app.models.enums import AssignmentSectionStatusValue

    if not page_ids:
        return {}
    rows = (
        db.session.query(AssignmentPageStatus.form_page_id, db.func.count(AssignmentPageStatus.id))
        .filter(
            AssignmentPageStatus.form_page_id.in_(list(page_ids)),
            AssignmentPageStatus.status != AssignmentSectionStatusValue.not_started.value,
        )
        .group_by(AssignmentPageStatus.form_page_id)
        .all()
    )
    return {page_id: count for page_id, count in rows}


def _handle_template_pages(template, form_data, version_id: int):
    """Handle template pages data processing"""
    page_ids = form_data.getlist('page_ids')
    page_names = form_data.getlist('page_names')
    page_orders = form_data.getlist('page_orders')
    page_name_translations = form_data.getlist('page_name_translations')

    # Create a set of existing page IDs for tracking deletions
    existing_pages = FormPage.query.filter_by(template_id=template.id, version_id=version_id).all()
    existing_page_ids = {str(page.id) for page in existing_pages}
    processed_page_ids = set()

    current_app.logger.debug(
        f"VERSIONING_DEBUG: _handle_template_pages - start template_id={template.id}, version_id={version_id}, "
        f"existing_pages={len(existing_pages)}, incoming_names={len(page_names)}"
    )

    # Process each page from the form
    for i in range(len(page_names)):
        page_id = page_ids[i] if i < len(page_ids) and page_ids[i] else None
        name = page_names[i]
        try:
            order = int(page_orders[i])
        except (ValueError, TypeError):
            order = i + 1

        # Handle page translations (ISO codes only)
        name_translations = None
        if i < len(page_name_translations) and page_name_translations[i]:
            try:
                parsed_translations = json.loads(page_name_translations[i])
                supported_codes = current_app.config.get('SUPPORTED_LANGUAGES', getattr(Config, 'LANGUAGES', ['en']))
                filtered_translations = {}
                if isinstance(parsed_translations, dict):
                    for k, v in parsed_translations.items():
                        if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                            continue
                        code = k.strip().lower().split('_', 1)[0]
                        if code in supported_codes:
                            filtered_translations[code] = v.strip()
                name_translations = filtered_translations if filtered_translations else None
            except (json.JSONDecodeError, TypeError) as e:
                current_app.logger.error(f"Error parsing page name translations: {e}")
                name_translations = None

        if page_id and page_id in existing_page_ids:
            # Update existing page
            try:
                page_pk = int(page_id)
            except Exception as e:
                current_app.logger.debug("page_id int parse failed: %s", e)
                page_pk = page_id
            page = FormPage.query.get(page_pk)
            if page:
                page.name = name
                page.order = order
                page.name_translations = name_translations
                processed_page_ids.add(page_id)
                current_app.logger.debug(
                    f"VERSIONING_DEBUG: _handle_template_pages - updated page id={page_id} name='{name}' order={order}"
                )
        else:
            # Create new page
            new_page = FormPage(
                template_id=template.id,
                version_id=version_id,
                name=name,
                order=order,
                name_translations=name_translations
            )
            db.session.add(new_page)
            current_app.logger.debug(
                f"VERSIONING_DEBUG: _handle_template_pages - creating new page name='{name}' order={order}"
            )

    # Delete pages that were removed from the form
    pages_to_delete = existing_page_ids - processed_page_ids
    if pages_to_delete:
        current_app.logger.debug(
            f"VERSIONING_DEBUG: _handle_template_pages - pages_to_delete={sorted(list(pages_to_delete))}"
        )
    doomed_ids = set()
    for page_id in pages_to_delete:
        try:
            doomed_ids.add(int(page_id))
        except (TypeError, ValueError):
            continue
    in_use = _pages_with_workflow_progress(doomed_ids)
    if in_use:
        names = ', '.join(
            f"'{page.name}'" for page in existing_pages if page.id in in_use
        )
        raise PageInUseError(
            f"Cannot remove page {names}: assignments already record progress on it "
            f"({sum(in_use.values())} status record(s)). Create a new draft version and remove "
            f"the page there, then deploy it."
        )
    for page_id in pages_to_delete:
        try:
            page_pk = int(page_id)
        except Exception as e:
            current_app.logger.debug("page_id int parse failed for %r: %s", page_id, e)
            page_pk = page_id
        page = FormPage.query.get(page_pk)
        if page:
            db.session.delete(page)
            current_app.logger.debug(
                f"VERSIONING_DEBUG: _handle_template_pages - deleted page id={page_id}"
            )


def _handle_template_sharing(template, shared_admin_ids, shared_by_user_id, template_name=None):
    """
    Handle template sharing by creating/updating TemplateShare records.

    Args:
        template: The FormTemplate object
        shared_admin_ids: List of user IDs to share the template with
        shared_by_user_id: ID of the user who is sharing the template
        template_name: Optional template name to avoid accessing template.name property
                       (useful during template creation when versions might not be fully persisted)
    """
    current_app.logger.debug(f"_handle_template_sharing called with template_id={template.id}, shared_admin_ids={shared_admin_ids}, shared_by_user_id={shared_by_user_id}")

    if not shared_admin_ids:
        shared_admin_ids = []

    # Get current sharing records for this template
    current_shares = TemplateShare.query.filter_by(template_id=template.id).all()
    current_shared_user_ids = {share.shared_with_user_id for share in current_shares}

    # Convert to set for easier comparison
    new_shared_user_ids = set(shared_admin_ids)

    # Remove shares that are no longer needed
    shares_to_remove = current_shared_user_ids - new_shared_user_ids
    for user_id in shares_to_remove:
        TemplateShare.query.filter_by(
            template_id=template.id,
            shared_with_user_id=user_id
        ).delete()

    # Add new shares
    shares_to_add = new_shared_user_ids - current_shared_user_ids
    for user_id in shares_to_add:
        # Don't share with the owner
        if user_id != template.owned_by:
            share = TemplateShare(
                template_id=template.id,
                shared_with_user_id=user_id,
                shared_by_user_id=shared_by_user_id
            )
            db.session.add(share)

    current_app.logger.info(f"Updated template sharing for template {template.id}: "
                          f"removed {len(shares_to_remove)}, added {len(shares_to_add)}")

    # Log admin action for audit trail if there were changes
    if shares_to_add or shares_to_remove:
        try:
            # Get user names for better audit trail description
            added_users = []
            removed_users = []
            if shares_to_add:
                added_users = User.query.filter(User.id.in_(shares_to_add)).all()
            if shares_to_remove:
                removed_users = User.query.filter(User.id.in_(shares_to_remove)).all()

            description_parts = []
            if added_users:
                added_names = [u.name or u.email for u in added_users]
                description_parts.append(f"Shared with: {', '.join(added_names)}")
            if removed_users:
                removed_names = [u.name or u.email for u in removed_users]
                description_parts.append(f"Removed access: {', '.join(removed_names)}")

            # Use provided template_name or fall back to template.name property
            # During template creation, template_name should be provided to avoid
            # accessing template.name which queries versions relationship
            name_to_use = template_name if template_name is not None else template.name

            log_admin_action(
                action_type='template_sharing_update',
                description=f"Updated sharing for template '{name_to_use}'. " + "; ".join(description_parts),
                target_type='form_template',
                target_id=template.id,
                target_description=f"Template ID: {template.id}, Added: {len(shares_to_add)}, Removed: {len(shares_to_remove)}",
                risk_level='medium'
            )
        except Exception as log_error:
            current_app.logger.error(f"Error logging template sharing update: {log_error}")


def _populate_template_sharing(form, template):
    """
    Populate the owned_by and shared_with_admins fields with current sharing data.

    Args:
        form: The FormTemplateForm instance
        template: The FormTemplate object
    """
    # Populate the owner field
    form.owned_by.data = template.owned_by

    # Populate the shared users
    current_shares = TemplateShare.query.filter_by(template_id=template.id).all()
    shared_user_ids = [share.shared_with_user_id for share in current_shares]
    form.shared_with_admins.data = shared_user_ids


def _ensure_template_access_or_redirect(template_id, version_id=None):
    """Return redirect response if user lacks template access, otherwise None."""
    if check_template_access(template_id, current_user.id):
        return None

    flash("Access denied. You don't have permission to modify this template.", "warning")
    redirect_kwargs = {"template_id": template_id}
    if version_id:
        redirect_kwargs["version_id"] = version_id
    return redirect(url_for("form_builder.edit_template", **redirect_kwargs))
