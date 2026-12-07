# Backoffice/app/routes/api/mobile/admin_content.py
"""Admin content management routes: templates, assignments, documents, resources,
indicator bank, translations.

Thumbnail generate/delete for mobile should delegate to
``app.services.content.thumbnail_service.ThumbnailService`` (same as web admin).
"""

from flask import request, current_app
from flask_login import current_user

from app import db
from app.utils.api.api_helpers import get_json_safe
from app.utils.api.api_pagination import validate_pagination_params
from app.utils.mobile.mobile_auth import mobile_auth_required
from app.utils.security.rate_limiting import mobile_rate_limit
from app.utils.database.sql_utils import safe_ilike_pattern
from app.utils.mobile.mobile_responses import (
    mobile_ok, mobile_bad_request, mobile_not_found, mobile_forbidden,
    mobile_server_error, mobile_paginated, mobile_error, mobile_page_meta,
)
from app.extensions import resolve_translations_directory
from app.routes.api.mobile import mobile_bp
from app.services.projects.service import assignment_display_status

import time as _time

# ---------------------------------------------------------------------------
# Module-level id -> name snapshots (60-second TTL). Values are plain strings,
# not ORM instances: the map outlives the request session, and a detached
# Sector/SubSector raises DetachedInstanceError on attribute refresh.
# ---------------------------------------------------------------------------
_sector_cache: dict = {'data': None, 'expires': 0.0}
_subsector_cache: dict = {'data': None, 'expires': 0.0}
_LOOKUP_CACHE_TTL = 60.0


def _load_id_name_map(model):
    """Snapshot ``id -> name`` while the request session is still open."""
    return {
        row_id: name
        for row_id, name in db.session.query(model.id, model.name).all()
    }


def _get_sector_dict():
    from app.models import Sector
    now = _time.monotonic()
    if _sector_cache['data'] is None or now > _sector_cache['expires']:
        _sector_cache['data'] = _load_id_name_map(Sector)
        _sector_cache['expires'] = now + _LOOKUP_CACHE_TTL
    return _sector_cache['data']


def _get_subsector_dict():
    from app.models import SubSector
    now = _time.monotonic()
    if _subsector_cache['data'] is None or now > _subsector_cache['expires']:
        _subsector_cache['data'] = _load_id_name_map(SubSector)
        _subsector_cache['expires'] = now + _LOOKUP_CACHE_TTL
    return _subsector_cache['data']


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

@mobile_bp.route('/admin/content/templates', methods=['GET'])
@mobile_auth_required(permission='admin.templates.view')
def list_templates():
    """List form templates."""
    from app.models import FormTemplate
    from app.utils.forms.form_localization import get_localized_template_name

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)

    query = FormTemplate.query.order_by(FormTemplate.created_at.desc().nullslast())
    paginated = query.paginate(page=page, per_page=per_page, error_out=False)

    items = []
    for t in paginated.items:
        localized = get_localized_template_name(t) if t else None
        items.append({
            'id': t.id,
            'name': t.name or 'Unnamed Template',
            'localized_name': localized if localized != t.name else None,
            'created_at': t.created_at.isoformat() if hasattr(t, 'created_at') and t.created_at else None,
            'has_published_version': t.published_version is not None,
        })

    return mobile_paginated(items=items, total=paginated.total, page=paginated.page, per_page=paginated.per_page)


@mobile_bp.route('/admin/content/templates/<int:template_id>/delete', methods=['POST'])
@mobile_auth_required(permission='admin.templates.delete')
def delete_template(template_id):
    """Delete a form template."""
    from app.models import FormTemplate

    template = db.session.get(FormTemplate, template_id)
    if not template:
        return mobile_not_found('Template not found')

    try:
        from app.services.platform.user_analytics_service import log_admin_action
        template_name = template.name
        db.session.delete(template)
        db.session.flush()
        log_admin_action(
            action_type='delete_template',
            description=f'Deleted template "{template_name}" via mobile API',
            target_type='template',
            target_id=template_id,
            risk_level='high',
        )
        return mobile_ok(message='Template deleted')
    except Exception as e:
        current_app.logger.error("delete_template: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


# ---------------------------------------------------------------------------
# Assignments
# ---------------------------------------------------------------------------

@mobile_bp.route('/admin/content/assignments', methods=['GET'])
@mobile_auth_required(permission='admin.assignments.view')
def list_assignments():
    """List form assignments (paginated)."""
    from app.models import AssignedForm, PublicSubmission
    from app.utils.api.api_pagination import validate_pagination_params

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)

    from app.services.assignments.access_service import apply_assignment_access, campaign_only

    paginated = campaign_only(
        apply_assignment_access(
            AssignedForm.query, current_user, AssignedForm.id
        )
    ).options(
        db.joinedload(AssignedForm.template),
    ).order_by(AssignedForm.period_name.desc()).paginate(page=page, per_page=per_page, error_out=False)

    assignment_ids = [a.id for a in paginated.items]
    submission_counts: dict = {}
    if assignment_ids:
        rows = db.session.query(
            PublicSubmission.assigned_form_id,
            db.func.count(PublicSubmission.id).label('cnt'),
        ).filter(
            PublicSubmission.assigned_form_id.in_(assignment_ids)
        ).group_by(PublicSubmission.assigned_form_id).all()
        submission_counts = {row.assigned_form_id: row.cnt for row in rows}

    items = []
    for a in paginated.items:
        items.append({
            'id': a.id,
            'period_name': (getattr(a, 'custom_name', None) or a.period_name or 'Unnamed Assignment'),
            'template_name': a.template.name if a.template else None,
            'template_id': a.template_id if a.template else None,
            'has_public_url': a.has_public_url() if hasattr(a, 'has_public_url') else False,
            'is_public_active': a.is_public_active if hasattr(a, 'is_public_active') else False,
            'public_url': a.public_url if hasattr(a, 'public_url') and a.public_url else None,
            'public_submission_count': submission_counts.get(a.id, 0),
        })

    return mobile_paginated(items=items, total=paginated.total, page=paginated.page, per_page=paginated.per_page)


@mobile_bp.route('/admin/content/assignments/<int:assignment_id>', methods=['GET'])
@mobile_auth_required(permission='admin.assignments.view')
def get_assignment(assignment_id):
    """Return one assignment with entity rows and deadline-related fields."""
    from app.models import AssignedForm, AssignmentEntityStatus
    from app.services.organization.entity_service import EntityService

    from app.services.assignments.access_service import user_can_access_assigned_form

    a = AssignedForm.query.options(
        db.joinedload(AssignedForm.template),
    ).get(assignment_id)
    if not a or not user_can_access_assigned_form(current_user, a.id):
        return mobile_not_found('Assignment not found')

    public_submission_count = None
    if hasattr(a, 'public_submissions'):
        public_submission_count = a.public_submissions.count()

    public_url = None
    if a.has_public_url():
        try:
            public_url = a.get_public_url(external=True)
        except Exception:
            public_url = None

    entity_rows = a.entity_statuses.order_by(AssignmentEntityStatus.id).all()
    page_counts: dict[int, int] = {}
    pages_submitted: dict[int, int] = {}
    if entity_rows and getattr(a, 'enable_page_submission', False):
        from app.models.assignments import AssignmentPageStatus

        aes_ids = [row.id for row in entity_rows]
        done_statuses = ('submitted', 'approved')
        grouped = (
            db.session.query(
                AssignmentPageStatus.assignment_entity_status_id,
                AssignmentPageStatus.status,
                db.func.count(AssignmentPageStatus.id),
            )
            .filter(AssignmentPageStatus.assignment_entity_status_id.in_(aes_ids))
            .group_by(
                AssignmentPageStatus.assignment_entity_status_id,
                AssignmentPageStatus.status,
            )
            .all()
        )
        for aes_id, status, count in grouped:
            page_counts[aes_id] = page_counts.get(aes_id, 0) + int(count)
            if status in done_statuses:
                pages_submitted[aes_id] = pages_submitted.get(aes_id, 0) + int(count)

    entities = []
    for aes in entity_rows:
        completion = getattr(aes, 'completion_rate', None)
        entities.append({
            'id': aes.id,
            'entity_type': aes.entity_type,
            'entity_id': aes.entity_id,
            'display_name': EntityService.get_entity_display_name(
                aes.entity_type, aes.entity_id
            ),
            'status': assignment_display_status(aes),
            'due_date': aes.due_date.isoformat() if aes.due_date else None,
            'is_public_available': bool(aes.is_public_available),
            'submitted_at': aes.submitted_at.isoformat() if aes.submitted_at else None,
            'status_timestamp': aes.status_timestamp.isoformat()
            if aes.status_timestamp else None,
            'completion_rate': float(completion) if completion is not None else None,
            'published_at': aes.published_at.isoformat() if getattr(aes, 'published_at', None) else None,
            'reopened_after_close': bool(getattr(aes, 'reopened_after_close', False)),
            'page_count': page_counts.get(aes.id, 0),
            'pages_submitted': pages_submitted.get(aes.id, 0),
        })

    earliest = a.earliest_due_date
    data = {
        'id': a.id,
        'period_name': (getattr(a, 'custom_name', None) or a.period_name or 'Unnamed Assignment'),
        'template_id': a.template_id,
        'template_name': a.template.name if a.template else None,
        'assigned_at': a.assigned_at.isoformat() if a.assigned_at else None,
        'is_active': bool(a.is_active),
        'is_closed': bool(a.is_closed),
        'is_effectively_closed': bool(a.is_effectively_closed),
        'expiry_date': a.expiry_date.isoformat() if a.expiry_date else None,
        'earliest_due_date': earliest.isoformat() if earliest else None,
        'has_multiple_due_dates': bool(a.has_multiple_due_dates),
        'has_public_url': a.has_public_url() if hasattr(a, 'has_public_url') else False,
        'is_public_active': bool(a.is_public_active)
        if hasattr(a, 'is_public_active') else False,
        'enable_page_submission': bool(getattr(a, 'enable_page_submission', False)),
        'public_url': public_url,
        'public_submission_count': public_submission_count,
        'entities': entities,
    }
    return mobile_ok(data=data)


@mobile_bp.route('/admin/content/assignments/<int:assignment_id>/delete', methods=['POST'])
@mobile_auth_required(permission='admin.assignments.delete')
def delete_assignment(assignment_id):
    """Delete a form assignment."""
    from app.models import AssignedForm

    from app.services.assignments.access_service import user_can_access_assigned_form

    assignment = db.session.get(AssignedForm, assignment_id)
    if not assignment or not user_can_access_assigned_form(current_user, assignment.id):
        return mobile_not_found('Assignment not found')

    try:
        period = assignment.period_name
        db.session.delete(assignment)
        db.session.flush()

        from app.services.platform.user_analytics_service import log_admin_action
        log_admin_action(
            action_type='delete_assignment',
            description=f'Deleted assignment "{period}" via mobile API',
            target_type='assignment',
            target_id=assignment_id,
            risk_level='high',
        )
        return mobile_ok(message='Assignment deleted')
    except Exception as e:
        current_app.logger.error("delete_assignment: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


@mobile_bp.route('/admin/content/assignments/<int:assignment_id>/toggle-public', methods=['POST'])
@mobile_auth_required(permission='admin.assignments.public_submissions.manage')
def toggle_public_access(assignment_id):
    """Toggle public access for an assignment."""
    from app.models import AssignedForm

    from app.services.assignments.access_service import user_can_access_assigned_form

    assignment = db.session.get(AssignedForm, assignment_id)
    if not assignment or not user_can_access_assigned_form(current_user, assignment.id):
        return mobile_not_found('Assignment not found')

    if not assignment.has_public_url():
        return mobile_bad_request('This assignment does not have a public URL.')

    try:
        assignment.toggle_public_access()
        db.session.flush()
        return mobile_ok(
            message='Public access toggled',
            data={'is_public_active': getattr(assignment, 'is_public_active', False)},
        )
    except Exception as e:
        current_app.logger.error("toggle_public_access: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


@mobile_bp.route('/admin/content/assignments/<int:assignment_id>/generate-url', methods=['POST'])
@mobile_auth_required(permission='admin.assignments.public_submissions.manage')
def generate_public_url(assignment_id):
    """Generate a public URL for an assignment."""
    from app.models import AssignedForm

    from app.services.assignments.access_service import user_can_access_assigned_form

    assignment = db.session.get(AssignedForm, assignment_id)
    if not assignment or not user_can_access_assigned_form(current_user, assignment.id):
        return mobile_not_found('Assignment not found')

    try:
        if not assignment.has_public_url():
            assignment.generate_public_url()
            assignment.is_public_active = True
        db.session.flush()
        return mobile_ok(
            message='Public URL generated',
            data={'public_url': getattr(assignment, 'public_url', None)},
        )
    except Exception as e:
        current_app.logger.error("generate_public_url: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

@mobile_bp.route('/admin/content/documents', methods=['GET'])
@mobile_auth_required(permission='admin.documents.manage')
def list_documents():
    """List submitted documents with pagination."""
    from app.models import SubmittedDocument

    from app.models.enums import DocumentStatus

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)
    search = request.args.get('search', '').strip()
    status = request.args.get('status', '').strip().lower()
    document_type = (request.args.get('type') or request.args.get('document_type') or '').strip()

    query = SubmittedDocument.query.order_by(SubmittedDocument.uploaded_at.desc().nullslast())
    if search:
        query = query.filter(SubmittedDocument.filename.ilike(safe_ilike_pattern(search)))
    if status in DocumentStatus.ALL:
        query = query.filter(SubmittedDocument.status == status)
    if document_type:
        query = query.filter(
            SubmittedDocument.document_type.ilike(safe_ilike_pattern(document_type))
        )

    paginated = query.paginate(page=page, per_page=per_page, error_out=False)

    from app.services.platform.app_settings_service import get_document_types

    document_types = get_document_types(
        default=list(current_app.config.get('DOCUMENT_TYPES') or [])
    )

    items = []
    for doc in paginated.items:
        country = doc.document_country
        status_value = getattr(doc, 'status', None)
        items.append({
            'id': doc.id,
            'file_name': doc.filename,
            'document_type': getattr(doc, 'document_type', None),
            'language': getattr(doc, 'language', None),
            'status': getattr(status_value, 'value', status_value),
            'country_name': country.name if country else None,
            'period': getattr(doc, 'period', None),
            'is_public': bool(getattr(doc, 'is_public', False)),
            'uploaded_at': doc.uploaded_at.isoformat() if doc.uploaded_at else None,
        })

    return mobile_paginated(
        items=items,
        total=paginated.total,
        page=paginated.page,
        per_page=paginated.per_page,
        extra_meta={'document_types': document_types},
    )


def _missing_submitted_file_message(document, user_msg: str | None) -> str:
    """Message when bytes are still absent after an on-demand fetch attempt."""
    if user_msg:
        return user_msg
    if getattr(document, 'source_url', None) or getattr(document, 'fdrs_import_key', None):
        return (
            'This document is not stored locally yet (FDRS import could not download the file). '
            'Re-run FDRS sync after IFRC enables document URLs, or upload the file manually.'
        )
    return 'File not found on server'


@mobile_bp.route('/admin/content/documents/<int:document_id>/file', methods=['GET'])
@mobile_auth_required
def get_submitted_document_file(document_id):
    """Stream submitted document bytes (JWT or session).

    Query ``attachment=1`` (or ``true`` / ``yes``) sets ``Content-Disposition``
    to attachment for save/share clients; default is inline for in-app preview.

    Path resolution and on-demand FDRS fetch match the web download route.
    Authorization matches the web download rules (admin document managers or
    focal points with entity access via ``_check_document_access``).
    """
    import mimetypes

    from werkzeug.exceptions import NotFound

    from app.models import SubmittedDocument
    from app.routes.admin.content_management import _check_document_access
    from app.services.platform import storage_service as storage

    document = db.session.get(SubmittedDocument, document_id)
    if not document:
        return mobile_not_found('Document not found')

    allowed, msg = _check_document_access(document, current_user, action='download')
    if not allowed:
        return mobile_forbidden(msg or 'Access denied')

    try:
        storage_path = (document.storage_path or '').strip()
        has_local_file = bool(storage_path and storage.submitted_source_exists(storage_path))
        user_msg = None
        if not has_local_file:
            manager = getattr(current_app, 'plugin_manager', None)
            materialized, user_msg = (
                manager.materialize_document(document) if manager is not None else (False, None)
            )
            storage_path = (document.storage_path or '').strip()
            has_local_file = materialized or bool(
                storage_path and storage.submitted_source_exists(storage_path)
            )
        if not has_local_file:
            return mobile_not_found(_missing_submitted_file_message(document, user_msg))

        guessed, _ = mimetypes.guess_type(document.filename or '')
        mimetype = guessed or 'application/octet-stream'
        raw_attachment = (request.args.get('attachment') or '').strip().lower()
        as_attachment = raw_attachment in {'1', 'true', 'yes'}
        return storage.stream_submitted_document_response(
            storage_path,
            filename=document.filename or f'document_{document_id}',
            mimetype=mimetype,
            as_attachment=as_attachment,
        )
    except NotFound:
        return mobile_not_found('File not found on server')
    except Exception as e:
        current_app.logger.error('get_submitted_document_file: %s', e, exc_info=True)
        return mobile_server_error()


@mobile_bp.route('/admin/content/documents/<int:document_id>/delete', methods=['POST'])
@mobile_auth_required(permission='admin.documents.manage')
def delete_document(document_id):
    """Delete a submitted document."""
    from app.models import SubmittedDocument

    doc = db.session.get(SubmittedDocument, document_id)
    if not doc:
        return mobile_not_found('Document not found')

    try:
        file_name = doc.filename
        db.session.delete(doc)
        db.session.flush()

        from app.services.platform.user_analytics_service import log_admin_action
        log_admin_action(
            action_type='delete_document',
            description=f'Deleted document "{file_name}" via mobile API',
            target_type='document',
            target_id=document_id,
            risk_level='medium',
        )
        return mobile_ok(message='Document deleted')
    except Exception as e:
        current_app.logger.error("delete_document: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------

@mobile_bp.route('/admin/content/resources', methods=['GET'])
@mobile_auth_required(permission='admin.resources.manage')
def list_resources():
    """List resources with pagination."""
    from app.models import Resource, ResourceTranslation

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)
    search = request.args.get('search', '').strip()

    query = Resource.query.order_by(Resource.publication_date.desc(), Resource.created_at.desc())
    if search:
        query = query.filter(Resource.default_title.ilike(safe_ilike_pattern(search)))

    paginated = query.paginate(page=page, per_page=per_page, error_out=False)

    resource_ids = [r.id for r in paginated.items]
    translations_by_resource: dict[int, list] = {}
    if resource_ids:
        for t in ResourceTranslation.query.filter(
            ResourceTranslation.resource_id.in_(resource_ids),
        ).all():
            translations_by_resource.setdefault(t.resource_id, []).append(t)

    items = []
    for r in paginated.items:
        trs = translations_by_resource.get(r.id, [])
        file_langs = [t.language_code for t in trs if t.has_uploaded_document]
        default_lang = file_langs[0] if len(file_langs) == 1 else None
        items.append({
            'id': r.id,
            'default_title': getattr(r, 'default_title', None),
            'resource_type': getattr(r, 'resource_type', None),
            'publication_date': r.publication_date.isoformat() if hasattr(r, 'publication_date') and r.publication_date else None,
            'created_at': r.created_at.isoformat() if hasattr(r, 'created_at') and r.created_at else None,
            'file_languages': file_langs,
            'language': default_lang,
        })

    return mobile_paginated(items=items, total=paginated.total, page=paginated.page, per_page=paginated.per_page)


@mobile_bp.route('/admin/content/resources/<int:resource_id>/file', methods=['GET'])
@mobile_auth_required(permission='admin.resources.manage')
def get_resource_file(resource_id):
    """Stream a resource translation file (JWT or session).

    Query ``language`` selects the translation (required if multiple exist).
    When omitted, the first translation with an uploaded file is used.
    Query ``attachment=1`` (or ``true`` / ``yes``) sets download disposition.
    """
    import mimetypes

    from app.models import Resource, ResourceTranslation
    from app.services.platform import storage_service as storage

    resource = db.session.get(Resource, resource_id)
    if not resource:
        return mobile_not_found('Resource not found')

    language = (request.args.get('language') or '').strip().lower()
    if language:
        translation = ResourceTranslation.query.filter_by(
            resource_id=resource_id,
            language_code=language,
        ).first()
        if not translation or not translation.has_uploaded_document:
            return mobile_not_found('No file for this language')
    else:
        translation = next(
            (
                t for t in ResourceTranslation.query.filter_by(resource_id=resource_id).all()
                if t.has_uploaded_document
            ),
            None,
        )
        if not translation:
            return mobile_not_found('No file for this resource')

    try:
        if not storage.exists(storage.RESOURCES, translation.file_relative_path):
            return mobile_not_found('File not found on server')

        guessed, _ = mimetypes.guess_type(translation.filename or '')
        mimetype = guessed or 'application/octet-stream'
        raw_attachment = (request.args.get('attachment') or '').strip().lower()
        as_attachment = raw_attachment in {'1', 'true', 'yes'}
        return storage.stream_response(
            storage.RESOURCES,
            translation.file_relative_path,
            filename=translation.filename or f'resource_{resource_id}_{translation.language_code}',
            mimetype=mimetype,
            as_attachment=as_attachment,
        )
    except Exception as e:
        current_app.logger.error('get_resource_file: %s', e, exc_info=True)
        return mobile_server_error()


@mobile_bp.route('/admin/content/resources/<int:resource_id>/delete', methods=['POST'])
@mobile_auth_required(permission='admin.resources.manage')
def delete_resource(resource_id):
    """Delete a resource."""
    from app.models import Resource

    resource = db.session.get(Resource, resource_id)
    if not resource:
        return mobile_not_found('Resource not found')

    try:
        title = getattr(resource, 'default_title', 'Unknown')
        db.session.delete(resource)
        db.session.flush()

        from app.services.platform.user_analytics_service import log_admin_action
        log_admin_action(
            action_type='delete_resource',
            description=f'Deleted resource "{title}" via mobile API',
            target_type='resource',
            target_id=resource_id,
            risk_level='medium',
        )
        return mobile_ok(message='Resource deleted')
    except Exception as e:
        current_app.logger.error("delete_resource: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


# ---------------------------------------------------------------------------
# Indicator Bank
# ---------------------------------------------------------------------------

def _indicator_level_ids_from_json(raw):
    """Parse primary/secondary/tertiary int IDs from a JSON dict (mobile edit)."""
    if not raw or not isinstance(raw, dict):
        return None
    out = {}
    for key in ('primary', 'secondary', 'tertiary'):
        if key not in raw:
            continue
        v = raw.get(key)
        if v is None or v == '':
            continue
        try:
            iv = int(v)
        except (TypeError, ValueError):
            continue
        if iv > 0:
            out[key] = iv
    return out if out else None


def _apply_indicator_edit_from_mobile_json(indicator, data, can_archive):
    """
    Full-field update for IndicatorBank from mobile JSON.
    Partial updates: only keys present in ``data`` are applied.
    """
    from sqlalchemy.orm.attributes import flag_modified
    from app.models import Sector, SubSector

    def _ok_sector_id(sid):
        if not sid:
            return False
        return db.session.get(Sector, sid) is not None

    def _ok_subsector_id(sid):
        if not sid:
            return False
        return db.session.get(SubSector, sid) is not None

    if 'name' in data:
        indicator.name = (data.get('name') or '').strip()
        if not indicator.name:
            return 'name is required', False

    if 'definition' in data:
        indicator.definition = data.get('definition')
    if 'type' in data and data.get('type') is not None:
        indicator.type = (data.get('type') or '').strip()
    if 'unit' in data:
        indicator.unit = (data.get('unit') or '').strip() or None
    if 'fdrs_kpi_code' in data:
        raw = (data.get('fdrs_kpi_code') or '').strip()
        indicator.fdrs_kpi_code = raw or None
    if 'emergency' in data:
        indicator.emergency = bool(data.get('emergency'))
    if 'comments' in data:
        indicator.comments = data.get('comments')
    if 'related_programs' in data:
        indicator.related_programs_list = data.get('related_programs')

    if 'archived' in data:
        if not can_archive:
            pass  # keep existing (same as web when user cannot archive)
        else:
            indicator.archived = bool(data.get('archived'))

    if 'name_translations' in data and data.get('name_translations') is not None:
        nt = data.get('name_translations')
        if not isinstance(nt, dict):
            return 'name_translations must be an object', False
        for lang, text in nt.items():
            if lang is None:
                continue
            code = str(lang).strip().lower()
            if not code:
                continue
            val = text if text is None else str(text)
            indicator.set_name_translation(code, val or '')
        flag_modified(indicator, 'name_translations')

    if 'definition_translations' in data and data.get('definition_translations') is not None:
        dt = data.get('definition_translations')
        if not isinstance(dt, dict):
            return 'definition_translations must be an object', False
        for lang, text in dt.items():
            if lang is None:
                continue
            code = str(lang).strip().lower()
            if not code:
                continue
            val = text if text is None else str(text)
            indicator.set_definition_translation(code, val or '')
        flag_modified(indicator, 'definition_translations')

    if 'sector' in data:
        raw = data.get('sector')
        if raw is None:
            indicator.sector = None
            flag_modified(indicator, 'sector')
        else:
            sl = _indicator_level_ids_from_json(raw) if isinstance(raw, dict) else None
            if sl:
                for _k, vid in list(sl.items()):
                    if not _ok_sector_id(vid):
                        return f'Invalid sector id: {vid}', False
            indicator.sector = sl
            flag_modified(indicator, 'sector')

    if 'sub_sector' in data:
        raw = data.get('sub_sector')
        if raw is None:
            indicator.sub_sector = None
            flag_modified(indicator, 'sub_sector')
        else:
            sl = _indicator_level_ids_from_json(raw) if isinstance(raw, dict) else None
            if sl:
                for _k, vid in list(sl.items()):
                    if not _ok_subsector_id(vid):
                        return f'Invalid sub_sector id: {vid}', False
            indicator.sub_sector = sl
            flag_modified(indicator, 'sub_sector')

    return None, True


@mobile_bp.route('/admin/content/indicator-bank', methods=['GET'])
@mobile_auth_required(permission='admin.indicator_bank.view')
def list_indicators():
    """List indicators from the indicator bank with pagination."""
    from app.models import IndicatorBank, Sector, SubSector, FormItem

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)
    search = request.args.get('search', '').strip()
    indicator_type = (request.args.get('type') or '').strip()
    sector_name = (request.args.get('sector') or '').strip()

    query = IndicatorBank.query
    if search:
        query = query.filter(IndicatorBank.name.ilike(safe_ilike_pattern(search)))
    if indicator_type:
        query = query.filter(db.func.lower(IndicatorBank.type) == indicator_type.lower())
    if sector_name:
        from sqlalchemy import or_

        matching_ids = [
            row.id
            for row in Sector.query.filter(
                Sector.name.ilike(safe_ilike_pattern(sector_name))
            ).with_entities(Sector.id).all()
        ]
        if not matching_ids:
            query = query.filter(db.false())
        else:
            id_text = [str(sector_id) for sector_id in matching_ids]
            query = query.filter(or_(
                IndicatorBank.sector['primary'].astext.in_(id_text),
                IndicatorBank.sector['secondary'].astext.in_(id_text),
                IndicatorBank.sector['tertiary'].astext.in_(id_text),
            ))

    show_archived = request.args.get('show_archived', 'false').lower() in ('1', 'true', 'yes')
    if not show_archived:
        query = query.filter(db.or_(IndicatorBank.archived == False, IndicatorBank.archived.is_(None)))  # noqa: E712

    paginated = query.order_by(IndicatorBank.name.asc()).paginate(page=page, per_page=per_page, error_out=False)

    sectors_dict = _get_sector_dict()
    subsectors_dict = _get_subsector_dict()

    usage_subq = db.session.query(
        FormItem.indicator_bank_id, db.func.count(FormItem.id).label('cnt')
    ).filter(FormItem.indicator_bank_id.isnot(None)).group_by(FormItem.indicator_bank_id).subquery()
    usage_counts = dict(db.session.query(usage_subq.c.indicator_bank_id, usage_subq.c.cnt).all())

    items = []
    for indicator in paginated.items:
        sector_name = None
        if indicator.sector:
            for level in ('primary', 'secondary', 'tertiary'):
                sid = indicator.sector.get(level) if isinstance(indicator.sector, dict) else None
                if sid and sid in sectors_dict:
                    sector_name = sectors_dict[sid]
                    break

        subsector_name = None
        if indicator.sub_sector:
            for level in ('primary', 'secondary', 'tertiary'):
                sid = indicator.sub_sector.get(level) if isinstance(indicator.sub_sector, dict) else None
                if sid and sid in subsectors_dict:
                    subsector_name = subsectors_dict[sid]
                    break

        items.append({
            'id': indicator.id,
            'name': indicator.name or '',
            'definition': getattr(indicator, 'definition', None),
            'type': getattr(indicator, 'type', None),
            'sector': sector_name,
            'sub_sector': subsector_name,
            'unit': getattr(indicator, 'unit', None),
            'fdrs_kpi_code': getattr(indicator, 'fdrs_kpi_code', None),
            'archived': bool(getattr(indicator, 'archived', False)),
            'usage_count': usage_counts.get(indicator.id, 0),
        })

    return mobile_paginated(
        items=items,
        total=paginated.total,
        page=paginated.page,
        per_page=paginated.per_page,
        extra_meta={'measurement_types': _active_measurement_types()},
    )


def _active_measurement_types():
    """Active indicator measurement types for the mobile filter dropdown."""
    try:
        from app.models import IndicatorBankType

        rows = (
            IndicatorBankType.query.filter_by(is_active=True)
            .order_by(IndicatorBankType.sort_order.asc(), IndicatorBankType.name.asc())
            .all()
        )
    except Exception:
        current_app.logger.debug('measurement types unavailable', exc_info=True)
        return []
    options = []
    for row in rows:
        code = (row.code or '').strip()
        if not code:
            continue
        name = (row.name or code).strip()
        options.append({'code': code, 'name': name or code})
    return options


@mobile_bp.route('/admin/content/indicator-bank/<int:indicator_id>', methods=['GET'])
@mobile_auth_required(permission='admin.indicator_bank.view')
def get_indicator(indicator_id):
    """Get indicator detail."""
    from app.models import IndicatorBank

    indicator = db.session.get(IndicatorBank, indicator_id)
    if not indicator:
        return mobile_not_found('Indicator not found')

    langs = list(current_app.config.get('TRANSLATABLE_LANGUAGES') or [])

    nt = indicator.name_translations if isinstance(
        getattr(indicator, 'name_translations', None), dict) else None
    dt = indicator.definition_translations if isinstance(
        getattr(indicator, 'definition_translations', None), dict) else None

    from app.services.organization.authorization_service import AuthorizationService
    can_archive = (
        AuthorizationService.is_system_manager(current_user)
        or AuthorizationService.has_rbac_permission(
            current_user, 'admin.indicator_bank.archive',
        )
    )

    return mobile_ok(data={
        'indicator': {
            'id': indicator.id,
            'name': indicator.name,
            'definition': getattr(indicator, 'definition', None),
            'type': getattr(indicator, 'type', None),
            'unit': getattr(indicator, 'unit', None),
            'sector': indicator.sector,
            'sub_sector': indicator.sub_sector,
            'fdrs_kpi_code': getattr(indicator, 'fdrs_kpi_code', None),
            'emergency': getattr(indicator, 'emergency', False),
            'archived': bool(getattr(indicator, 'archived', False)),
            'comments': getattr(indicator, 'comments', None),
            'related_programs': indicator.related_programs_list,
            'name_translations': dict(nt) if nt else {},
            'definition_translations': dict(dt) if dt else {},
            'translatable_languages': langs,
            'can_archive': can_archive,
        },
    })


@mobile_bp.route('/admin/content/indicator-bank/<int:indicator_id>/edit', methods=['POST'])
@mobile_auth_required(permission='admin.indicator_bank.edit')
def edit_indicator(indicator_id):
    """Update an indicator (full parity with web: translations, sector levels, FDRS, etc.)."""
    from app.models import IndicatorBank
    from app.services.organization.authorization_service import AuthorizationService

    indicator = db.session.get(IndicatorBank, indicator_id)
    if not indicator:
        return mobile_not_found('Indicator not found')

    data = get_json_safe()
    if not isinstance(data, dict):
        return mobile_bad_request('JSON body required')

    can_archive = (
        AuthorizationService.is_system_manager(current_user)
        or AuthorizationService.has_rbac_permission(
            current_user, 'admin.indicator_bank.archive',
        )
    )

    err, ok = _apply_indicator_edit_from_mobile_json(indicator, data, can_archive)
    if not ok:
        return mobile_bad_request(err or 'Invalid data')

    try:
        db.session.add(indicator)
        db.session.flush()
        from app.services.platform.user_analytics_service import log_admin_action
        log_admin_action(
            action_type='update_indicator',
            description=f'Updated indicator "{indicator.name}" (id {indicator_id}) via mobile API',
            target_type='indicator',
            target_id=indicator_id,
            risk_level='medium',
        )
        return mobile_ok(message='Indicator updated')
    except Exception as e:
        current_app.logger.error("edit_indicator: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


@mobile_bp.route('/admin/content/indicator-bank/<int:indicator_id>/delete', methods=['POST'])
# 'admin.indicator_bank.delete' does not exist in the RBAC seed catalog (the
# catalog has view/create/edit/archive/suggestions.review -- no separate
# delete tier), which made this endpoint inaccessible to every
# non-System-Manager (no role can ever hold a permission that isn't in the
# catalog; System Manager alone still got in via has_rbac_permission()'s
# superuser shortcut). Match the HTML equivalent
# (system_admin.delete_indicator_bank), which gates hard delete on
# 'admin.indicator_bank.edit'.
@mobile_auth_required(permission='admin.indicator_bank.edit')
def delete_indicator(indicator_id):
    """Delete an indicator from the bank."""
    from app.models import IndicatorBank

    indicator = db.session.get(IndicatorBank, indicator_id)
    if not indicator:
        return mobile_not_found('Indicator not found')

    try:
        name = indicator.name
        db.session.delete(indicator)
        db.session.flush()

        from app.services.platform.user_analytics_service import log_admin_action
        log_admin_action(
            action_type='delete_indicator',
            description=f'Deleted indicator "{name}" via mobile API',
            target_type='indicator',
            target_id=indicator_id,
            risk_level='high',
        )
        return mobile_ok(message='Indicator deleted')
    except Exception as e:
        current_app.logger.error("delete_indicator: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


@mobile_bp.route('/admin/content/indicator-bank/<int:indicator_id>/archive', methods=['POST'])
@mobile_auth_required(permission='admin.indicator_bank.archive')
def archive_indicator(indicator_id):
    """Toggle archive status of an indicator."""
    from app.models import IndicatorBank

    indicator = db.session.get(IndicatorBank, indicator_id)
    if not indicator:
        return mobile_not_found('Indicator not found')

    try:
        indicator.archived = not bool(getattr(indicator, 'archived', False))
        db.session.flush()
        return mobile_ok(
            message='Indicator archived' if indicator.archived else 'Indicator unarchived',
            data={'archived': indicator.archived},
        )
    except Exception as e:
        current_app.logger.error("archive_indicator: %s", e, exc_info=True)
        from app.utils.database.transactions import request_transaction_rollback
        request_transaction_rollback()
        return mobile_server_error()


# ---------------------------------------------------------------------------
# Translations
# ---------------------------------------------------------------------------

@mobile_bp.route('/admin/content/translations', methods=['GET'])
@mobile_auth_required(permission='admin.translations.manage')
def list_translations():
    """List translation strings from PO files."""
    from flask import current_app as app

    page, per_page = validate_pagination_params(request.args, default_per_page=50, max_per_page=200)
    search = request.args.get('search', '').strip().lower()
    source_filter = request.args.get('source', '').strip().lower()

    try:
        import polib
    except ImportError:
        return mobile_ok(data={'translations': []}, message='polib not available')

    # Must match system settings (manage_settings supported languages), not a static default.
    # app.config['LANGUAGES'] is not set at runtime; SUPPORTED_LANGUAGES is loaded from DB in create_app.
    languages = app.config.get('SUPPORTED_LANGUAGES')
    if not isinstance(languages, list) or not languages:
        from config.config import Config

        languages = list(getattr(Config, 'LANGUAGES', ['en']))
    # Catalogs live in Backoffice/translations (BACKOFFICE_TRANSLATIONS_DIR), not app/translations.
    translations_dir = app.config.get('BACKOFFICE_TRANSLATIONS_DIR') or resolve_translations_directory(app)

    import os
    all_msgids = set()
    translation_data = {}
    # First #: file reference per msgid (from gettext catalogs), for filtering / detail.
    msgid_source = {}

    for lang in languages:
        po_path = os.path.join(translations_dir, lang, 'LC_MESSAGES', 'messages.po')
        if not os.path.exists(po_path):
            continue
        try:
            po = polib.pofile(po_path)
            lang_translations = {}
            for entry in po:
                if entry.msgid:
                    all_msgids.add(entry.msgid)
                    lang_translations[entry.msgid] = entry.msgstr or ''
                    if entry.msgid not in msgid_source:
                        occ = getattr(entry, 'occurrences', None) or []
                        paths = []
                        seen = set()
                        for tup in occ:
                            if not tup or not tup[0]:
                                continue
                            p = str(tup[0]).strip()
                            if p and p not in seen:
                                seen.add(p)
                                paths.append(p)
                        if paths:
                            msgid_source[entry.msgid] = paths[0] if len(paths) == 1 else ', '.join(paths[:3])
            translation_data[lang] = lang_translations
        except Exception:
            continue

    sorted_msgids = sorted(all_msgids)
    if search:
        sorted_msgids = [m for m in sorted_msgids if search in m.lower()]
    if source_filter:
        sorted_msgids = [
            m for m in sorted_msgids
            if source_filter in (msgid_source.get(m) or '').lower()
        ]

    total = len(sorted_msgids)
    start = (page - 1) * per_page
    page_msgids = sorted_msgids[start:start + per_page]

    items = []
    for msgid in page_msgids:
        entry = {'msgid': msgid, 'translations': {}}
        for lang in languages:
            entry['translations'][lang] = translation_data.get(lang, {}).get(msgid, '')
        src = msgid_source.get(msgid)
        if src:
            entry['source'] = src
        items.append(entry)

    return mobile_ok(
        data=items,
        meta={
            **mobile_page_meta(total, page, per_page),
            # Exact locale codes used for each item['translations']; clients should filter UI to this list.
            'languages': list(languages),
        },
    )


@mobile_bp.route('/admin/content/translations/sources', methods=['GET'])
@mobile_auth_required(permission='admin.translations.manage')
def list_translation_sources():
    """Distinct gettext #: file paths from PO catalogs (for mobile source filter UI)."""
    from flask import current_app as app

    try:
        import polib
    except ImportError:
        return mobile_ok(data={'sources': []})

    languages = app.config.get('SUPPORTED_LANGUAGES')
    if not isinstance(languages, list) or not languages:
        from config.config import Config

        languages = list(getattr(Config, 'LANGUAGES', ['en']))
    translations_dir = app.config.get('BACKOFFICE_TRANSLATIONS_DIR') or resolve_translations_directory(app)

    import os

    sources = set()
    for lang in languages:
        po_path = os.path.join(translations_dir, lang, 'LC_MESSAGES', 'messages.po')
        if not os.path.exists(po_path):
            continue
        try:
            po = polib.pofile(po_path)
            for entry in po:
                if not entry.msgid:
                    continue
                for tup in getattr(entry, 'occurrences', None) or []:
                    if not tup or not tup[0]:
                        continue
                    p = str(tup[0]).strip()
                    if p:
                        sources.add(p)
        except Exception:
            continue

    return mobile_ok(data={'sources': sorted(sources)})


TRANSLATION_MSGID_MAX = 2000
TRANSLATION_MSGSTR_MAX = 5000


def _supported_translation_languages():
    from flask import current_app as app

    languages = app.config.get('SUPPORTED_LANGUAGES')
    if not isinstance(languages, list) or not languages:
        from config.config import Config

        languages = list(getattr(Config, 'LANGUAGES', ['en']))
    return [str(lang).strip().lower() for lang in languages if lang]


def _msgid_is_known(msgid, languages):
    """True when ``msgid`` exists in the DB catalog or any PO file (no arbitrary new strings from the app)."""
    import os

    from app.models.translation_quality import TranslationString

    if TranslationString.query.filter_by(msgid=msgid).first() is not None:
        return True
    try:
        import polib
    except ImportError:
        return False
    translations_dir = (
        current_app.config.get('BACKOFFICE_TRANSLATIONS_DIR') or resolve_translations_directory(current_app)
    )
    for lang in languages:
        po_path = os.path.join(translations_dir, lang, 'LC_MESSAGES', 'messages.po')
        if not os.path.exists(po_path):
            continue
        try:
            if polib.pofile(po_path).find(msgid) is not None:
                return True
        except Exception:
            continue
    return False


@mobile_bp.route('/admin/content/translations', methods=['POST', 'PUT'])
@mobile_auth_required(permission='admin.translations.manage')
@mobile_rate_limit(requests_per_minute=60)
def update_translation():
    """Update one translation string, keyed by ``msgid`` (catalog strings have no numeric id).

    Body: ``{"msgid": "<source text>", "translations": {"fr": "...", "ar": "..."}}``. Same service
    and placeholder validation as the web editor (``/admin/translations/edit``); the source locale
    (``en``) is never written. The response lists which languages actually changed.
    """
    from app.services.platform.user_analytics_service import log_admin_action
    from app.services.translation.catalog_service import PROVENANCE_HUMAN, upsert_many
    from app.services.translation.placeholder_validator import (
        localized_validation_message,
        validate_placeholders_if_present,
    )

    data = get_json_safe()
    if not isinstance(data, dict):
        return mobile_error('Request body must be a JSON object', 400, error_code='INVALID_JSON')

    # Gettext msgids can carry significant leading/trailing whitespace: never strip.
    msgid = data.get('msgid')
    if not isinstance(msgid, str) or not msgid:
        return mobile_bad_request('msgid is required')
    if len(msgid) > TRANSLATION_MSGID_MAX:
        return mobile_bad_request(f'msgid is too long (max {TRANSLATION_MSGID_MAX} characters)')

    raw = data.get('translations')
    if raw is None and isinstance(data.get('locale'), str) and 'msgstr' in data:
        raw = {data['locale']: data['msgstr']}  # single-language shorthand
    if not isinstance(raw, dict) or not raw:
        return mobile_bad_request('translations must be a non-empty object of language -> text')

    languages = _supported_translation_languages()
    lang_to_msgstr = {}
    for lang, msgstr in raw.items():
        code = str(lang).strip().lower()
        if code not in languages:
            return mobile_bad_request(f'Unsupported language: {lang}')
        if not isinstance(msgstr, str):
            return mobile_bad_request(f'Translation for {code} must be a string')
        if len(msgstr) > TRANSLATION_MSGSTR_MAX:
            return mobile_bad_request(
                f'Translation for {code} is too long (max {TRANSLATION_MSGSTR_MAX} characters)'
            )
        if code == 'en':
            continue
        validation = validate_placeholders_if_present(msgid, msgstr)
        if not validation.get('valid'):
            return mobile_bad_request(localized_validation_message(validation))
        lang_to_msgstr[code] = msgstr

    if not lang_to_msgstr:
        return mobile_bad_request('No editable languages in request (the source language en is read-only)')
    if not _msgid_is_known(msgid, languages):
        return mobile_not_found('Translation string not found')

    from app.utils.database.transactions import request_transaction_rollback

    try:
        updated_count, updated_langs = upsert_many(msgid, lang_to_msgstr, provenance=PROVENANCE_HUMAN)
        if updated_count:
            log_admin_action(
                action_type='update_translation',
                description=f'Updated translation ({", ".join(updated_langs)}) via mobile API',
                target_type='translation',
                target_id=None,
                risk_level='low',
            )
        return mobile_ok(
            message='Translation updated' if updated_count else 'No changes',
            data={'msgid': msgid, 'updated_count': updated_count, 'updated_languages': updated_langs},
        )
    except Exception as e:
        current_app.logger.error('update_translation: %s', e, exc_info=True)
        request_transaction_rollback()
        return mobile_server_error()


@mobile_bp.route('/admin/content/translations/<int:translation_id>', methods=['POST'])
@mobile_auth_required(permission='admin.translations.manage')
def update_translation_by_id(translation_id):
    """Legacy id-addressed route: catalog strings are keyed by ``msgid``, so there is nothing to look up."""
    return mobile_error(
        'Translations are keyed by msgid. POST /admin/content/translations with '
        '{"msgid": "...", "translations": {"<lang>": "..."}}.',
        410,
        error_code='USE_MSGID_ENDPOINT',
    )