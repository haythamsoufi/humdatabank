"""Draft-version lifecycle for form templates, shared by the form-builder routes and services (moved from
``app.routes.admin.form_builder.helpers.template_mgmt``; BE-7)."""

from flask import current_app
from sqlalchemy import func

from app import db
from app.models import FormItem, FormPage, FormSection, FormTemplate, FormTemplateVersion
from app.services.forms.template_cloning import _clone_template_structure
from app.utils.common.datetime_helpers import utcnow
from app.utils.common.json_helpers import deep_copy_json as _deep_copy_json_value


def _get_or_create_draft_version(template: FormTemplate, user_id: int) -> FormTemplateVersion:
    """Return existing draft version for template or create one.

    Behavior:
    - Brand-new templates (no versions and no rows): create a single draft (v1) and return it.
    - Legacy templates (rows exist with NULL version_id): create a published baseline, stamp rows,
      then create a draft cloned from published and return it.
    - Otherwise: if a draft exists, return it; if not, create a draft from the published version.
    """
    current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version called for template_id={template.id}, user_id={user_id}")
    draft = FormTemplateVersion.query.filter_by(template_id=template.id, status='draft').first()
    if draft:
        current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version - existing draft version {draft.id} found, returning it")
        return draft

    # Detect brand-new template state: no versions and no structural rows
    total_versions_for_template = FormTemplateVersion.query.filter_by(template_id=template.id).count()
    if total_versions_for_template == 0:
        pages_without_version = FormPage.query.filter_by(template_id=template.id, version_id=None).count()
        sections_without_version = FormSection.query.filter_by(template_id=template.id, version_id=None).count()
        items_without_version = FormItem.query.filter_by(template_id=template.id, version_id=None).count()

        if pages_without_version == 0 and sections_without_version == 0 and items_without_version == 0:
            # Brand-new template: create only a draft version (v1)
            now = utcnow()
            draft = FormTemplateVersion(
                template_id=template.id,
                version_number=1,
                status='draft',
                based_on_version_id=None,
                created_by=user_id,
                updated_by=user_id,
                comment=None,
                created_at=now,
                updated_at=now,
                name="Unnamed Template",  # Default name for new template
                name_translations=None,
                description=None,  # Default for new template
                add_to_self_report=False,  # Default for new template
                display_order_visible=False,  # Default for new template
                is_paginated=False,  # Default for new template
                enable_export_pdf=False,  # Default for new template
                enable_export_excel=False,  # Default for new template
                enable_import_excel=False,  # Default for new template
                enable_ai_validation=False,  # Default for new template
                enable_discussion=False,
                discussion_config=None,
            )
            db.session.add(draft)
            db.session.flush()
            current_app.logger.info(f"VERSIONING_DEBUG: _get_or_create_draft_version - created initial draft version {draft.id} for new template {template.id}")
            return draft

    # Ensure there is a published version (backfill migration should have created it)
    published = None
    if template.published_version_id:
        published = FormTemplateVersion.query.get(template.published_version_id)
        current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version - found published version {published.id if published else None}")
    if not published:
        # As a safety net, create a published version and stamp current rows
        current_app.logger.warning(f"VERSIONING_DEBUG: _get_or_create_draft_version - no published version found, auto-creating one for template_id={template.id}")
        # Get the next version number for this template
        max_version = db.session.query(func.max(FormTemplateVersion.version_number)).filter_by(template_id=template.id).scalar()
        next_version_number = (max_version + 1) if max_version else 1

        now = utcnow()
        # Get name from first version if exists, otherwise use default
        first_version = template.versions.order_by('created_at').first()
        version_name = first_version.name if first_version and first_version.name else "Unnamed Template"
        version_translations = first_version.name_translations.copy() if first_version and first_version.name_translations else None
        version_desc_translations = first_version.description_translations.copy() if first_version and first_version.description_translations else None

        published = FormTemplateVersion(
            template_id=template.id,
            version_number=next_version_number,
            status='published',
            comment='Auto-created published baseline',
            created_by=user_id,
            updated_by=user_id,
            created_at=now,
            updated_at=now,
            name=version_name,
            name_translations=version_translations,
            description=first_version.description if first_version else None,
            description_translations=version_desc_translations,
            add_to_self_report=first_version.add_to_self_report if first_version else False,
            display_order_visible=first_version.display_order_visible if first_version else False,
            is_paginated=first_version.is_paginated if first_version else False,
            enable_export_pdf=first_version.enable_export_pdf if first_version else False,
            enable_export_excel=first_version.enable_export_excel if first_version else False,
            enable_import_excel=first_version.enable_import_excel if first_version else False,
            enable_ai_validation=first_version.enable_ai_validation if first_version else False,
            enable_data_quality=first_version.enable_data_quality if first_version else False,
            enable_discussion=first_version.enable_discussion if first_version else False,
            discussion_config=_deep_copy_json_value(first_version.discussion_config) if first_version and first_version.discussion_config else None,
            data_quality_methodology=first_version.data_quality_methodology if first_version else None,
            validation_rule_pack=first_version.validation_rule_pack if first_version else None,
            variables=_deep_copy_json_value(first_version.variables) if first_version and first_version.variables else None,
        )
        db.session.add(published)
        db.session.flush()
        # Stamp any rows missing version_id
        pages_updated = FormPage.query.filter_by(template_id=template.id, version_id=None).update({'version_id': published.id})
        sections_updated = FormSection.query.filter_by(template_id=template.id, version_id=None).update({'version_id': published.id})
        items_updated = FormItem.query.filter_by(template_id=template.id, version_id=None).update({'version_id': published.id})
        current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version - auto-created published version {published.id}, stamped {pages_updated} pages, {sections_updated} sections, {items_updated} items")
        template.published_version_id = published.id
        db.session.flush()

        try:
            from app.services.templates.preparation_service import invalidate_sections_cache
            invalidate_sections_cache(template.id)
        except Exception:
            pass

    # Get the next version number for this template
    max_version = db.session.query(func.max(FormTemplateVersion.version_number)).filter_by(template_id=template.id).scalar()
    next_version_number = (max_version + 1) if max_version else 1

    # Create a new draft based on published and clone structure
    current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version - creating new draft version based on published version {published.id}, version_number={next_version_number}")
    now = utcnow()
    draft = FormTemplateVersion(
        template_id=template.id,
        version_number=next_version_number,
        status='draft',
        based_on_version_id=published.id,
        created_by=user_id,
        updated_by=user_id,
        comment=None,
        created_at=now,
        updated_at=now,
        name=published.name,
        name_translations=published.name_translations.copy() if published.name_translations else None,
        description=published.description,
        description_translations=published.description_translations.copy() if published.description_translations else None,
        add_to_self_report=published.add_to_self_report,
        display_order_visible=published.display_order_visible,
        is_paginated=published.is_paginated,
        enable_export_pdf=published.enable_export_pdf,
        enable_export_excel=published.enable_export_excel,
        enable_import_excel=published.enable_import_excel,
        enable_ai_validation=published.enable_ai_validation,
        enable_data_quality=published.enable_data_quality,
        enable_discussion=published.enable_discussion,
        discussion_config=_deep_copy_json_value(published.discussion_config) if published.discussion_config else None,
        data_quality_methodology=published.data_quality_methodology,
        validation_rule_pack=published.validation_rule_pack,
        variables=_deep_copy_json_value(published.variables) if published.variables else None,
        entry_notice_text=published.entry_notice_text,
        entry_notice_url=published.entry_notice_url,
        entry_notice_link_label=published.entry_notice_link_label,
        entry_notice_dismissible=bool(published.entry_notice_dismissible),
    )
    db.session.add(draft)
    db.session.flush()
    current_app.logger.debug(f"VERSIONING_DEBUG: _get_or_create_draft_version - cloning structure from version {published.id} to draft {draft.id}")
    _clone_template_structure(template.id, published.id, draft.id)
    db.session.flush()
    current_app.logger.info(f"VERSIONING_DEBUG: _get_or_create_draft_version - successfully created draft version {draft.id} for template {template.id}")
    return draft
