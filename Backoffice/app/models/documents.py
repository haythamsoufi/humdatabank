"""
Document-related models for file uploads and resource management.
"""
import logging
import uuid
from datetime import datetime
from sqlalchemy import Column, Integer, ForeignKey, String, Text, DateTime, Boolean, Date, Table, func, event
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import joinedload, relationship, backref, Session, attributes
from ..extensions import db
from app.utils.common.datetime_helpers import utcnow
from app.models.enums import DocumentStatus, DocumentStatusValue
from app.models.enum_columns import pg_str_enum_column

logger = logging.getLogger(__name__)


submitted_document_countries = Table(
    'submitted_document_countries',
    db.metadata,
    db.Column('submitted_document_id', db.Integer,
              db.ForeignKey('submitted_document.id', ondelete='CASCADE'),
              primary_key=True),
    db.Column('country_id', db.Integer,
              db.ForeignKey('country.id', ondelete='CASCADE'),
              primary_key=True),
    db.Index('ix_submitted_document_countries_country_id', 'country_id'),  # FK index (DB-3)
)


class SubmittedDocument(db.Model):
    __tablename__ = 'submitted_document'
    id = db.Column(db.Integer, primary_key=True)
    # Opaque identifier for unauthenticated URLs; the integer id must never appear in public links.
    public_id = db.Column(PGUUID(as_uuid=True), nullable=False, default=uuid.uuid4)
    assignment_entity_status_id = db.Column(db.Integer, db.ForeignKey('assignment_entity_status.id', ondelete='CASCADE'), nullable=True)
    public_submission_id = db.Column(db.Integer, db.ForeignKey('public_submission.id', ondelete='CASCADE'), nullable=True)
    country_id = db.Column(db.Integer, db.ForeignKey('country.id'), nullable=True)
    # Standalone library documents: organizational entity (country, ns_branch, division, …)
    linked_entity_type = db.Column(db.String(50), nullable=True)
    linked_entity_id = db.Column(db.Integer, nullable=True)
    form_item_id = db.Column(db.Integer, db.ForeignKey('form_item.id', ondelete='CASCADE'), nullable=True)
    filename = db.Column(db.String(255), nullable=False)
    storage_path = db.Column(db.String(255), nullable=True)
    # External FDRS URL when file bytes are not yet imported (file_pending=True)
    source_url = db.Column(db.String(2000), nullable=True)
    thumbnail_source_url = db.Column(db.String(2000), nullable=True)
    fdrs_import_key = db.Column(db.String(64), nullable=True)
    file_pending = db.Column(db.Boolean, default=False, nullable=False)
    # Last HTTP probe of source_url during FDRS sync (403/404/0/-1 when unreachable; NULL when OK/local).
    source_url_http_status = db.Column(db.Integer, nullable=True)
    uploaded_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    # FK has no ON DELETE on purpose (DB-4): NOT NULL ownership; user_lifecycle re-points rows to the placeholder user first.
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    # FDRS-imported rows: who uploaded / last edited the file in FDRS and when it was created.
    # uploaded_by_user_id is only the account that ran the sync, so cards prefer these.
    fdrs_created_by = db.Column(db.String(255), nullable=True)
    fdrs_modified_by = db.Column(db.String(255), nullable=True)
    fdrs_created_at = db.Column(db.DateTime, nullable=True)
    document_type = db.Column(db.String(255), nullable=True)
    language = db.Column(db.String(10), nullable=True)
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    period = db.Column(db.String(100), nullable=True)
    status = pg_str_enum_column(
        DocumentStatusValue,
        'documentstatus',
        default=DocumentStatusValue.pending,
        nullable=False,
    )

    # Thumbnail fields
    thumbnail_filename = db.Column(db.String(255), nullable=True)
    thumbnail_relative_path = db.Column(db.String(512), nullable=True)

    # Soft-archive: JSON list of replaced file versions (see storage_service.archive)
    archived_versions = db.Column(db.JSON, nullable=True)

    # -- Relationships --
    form_item = relationship('FormItem', foreign_keys=[form_item_id], overlaps="document_field,submitted_documents")
    country = relationship('Country', foreign_keys=[country_id])
    countries = relationship('Country', secondary=submitted_document_countries, lazy='select',
                             backref=db.backref('submitted_documents_m2m', lazy='dynamic'))
    assignment_entity_status = relationship('AssignmentEntityStatus', foreign_keys=[assignment_entity_status_id], overlaps="submitted_documents")
    public_submission = relationship('PublicSubmission', overlaps="submitted_documents")
    uploaded_by_user = relationship('User', backref='focal_submitted_documents')

    __table_args__ = (
        db.Index('ix_submitted_doc_aes', 'assignment_entity_status_id'),
        # pg_trgm GIN index for leading-wildcard ILIKE filename search (DB-12).
        db.Index('ix_submitted_doc_filename_trgm', 'filename', postgresql_using='gin', postgresql_ops={'filename': 'gin_trgm_ops'}),
        db.Index('ix_submitted_doc_public', 'public_submission_id'),
        db.Index('ix_submitted_doc_country', 'country_id'),
        db.Index('ix_submitted_doc_linked_entity', 'linked_entity_type', 'linked_entity_id'),
        db.Index('ix_submitted_doc_item', 'form_item_id'),
        db.Index('ix_submitted_doc_uploaded_by', 'uploaded_by_user_id'),
        db.Index('ix_submitted_doc_uploaded_at', 'uploaded_at'),
        db.Index('ix_submitted_doc_status', 'status'),
        db.Index('ix_submitted_doc_period', 'period'),
        db.Index('ix_submitted_doc_is_public', 'is_public'),
        db.Index('ix_submitted_doc_language', 'language'),
        db.Index('ix_submitted_doc_fdrs_import_key', 'fdrs_import_key', unique=True),
        db.Index('uq_submitted_doc_public_id', 'public_id', unique=True),
    )

    @property
    def document_country(self):
        """Get the country associated with this document.

        Priority:
        1. From assignment_entity_status (if linked to an assignment)
        2. From public_submission (if linked to a public submission)
        3. From country_id (for standalone documents only)
        4. From linked_entity (e.g. NS branch → parent country) for standalone docs
        """
        if self.assignment_entity_status:
            from app.utils.api.api_serialization import _country_for_aes
            return _country_for_aes(self.assignment_entity_status)
        if self.public_submission and self.public_submission.country:
            return self.public_submission.country
        if self.country:
            return self.country
        if self.linked_entity_type and self.linked_entity_id:
            from app.services.organization.entity_service import EntityService
            return EntityService.get_country_for_entity(
                self.linked_entity_type, self.linked_entity_id
            )
        return None

    @property
    def standalone_linked_display(self):
        """Display name for standalone docs (grid/modal); None for assignment/public rows."""
        if self.assignment_entity_status_id or self.public_submission_id:
            return None
        if self.linked_entity_type and self.linked_entity_id:
            from app.services.organization.entity_service import EntityService
            return EntityService.get_entity_display_name(
                self.linked_entity_type, self.linked_entity_id
            )
        if self.country:
            return self.country.name
        return None

    @property
    def document_label(self):
        """Get the label for this document (either from form_item or document_type)"""
        if self.form_item:
            return self.form_item.label
        return self.document_type or 'Document'

    @classmethod
    def entry_card_load_options(cls):
        """Eager-load the uploader shown on each entry-form document card."""
        return (joinedload(cls.uploaded_by_user),)

    @classmethod
    def hydrate_for_entry_card(cls, docs) -> None:
        """Copy the entry-form document card's display fields onto each document."""
        for doc in docs or ():
            # FDRS rows carry the real uploader; uploaded_by_user is just the sync account.
            name = (getattr(doc, 'fdrs_created_by', None) or '').strip() or None
            if name is None:
                try:
                    user = doc.uploaded_by_user
                    name = user.name if user is not None else None
                except Exception:
                    name = None
            doc._entry_uploader_name = name
            modified_by = (getattr(doc, 'fdrs_modified_by', None) or '').strip()
            doc._entry_modified_by = modified_by if modified_by and modified_by != name else None
            doc._entry_uploaded_at = getattr(doc, 'fdrs_created_at', None) or doc.uploaded_at
            doc._entry_document_type = getattr(doc, 'document_type', None) or ''

    @property
    def source_url_unreachable(self) -> bool:
        """True when a public FDRS document has no local file and the source URL failed probing."""
        if not self.file_pending or not self.is_public:
            return False
        status = self.source_url_http_status
        if status is not None:
            return status not in (200, 206)
        if not self.fdrs_import_key:
            return False
        if not (self.storage_path or "").strip():
            return True
        from app.services.platform import storage_service as storage
        return not storage.submitted_source_exists(self.storage_path)

    def __repr__(self):
        field_label = self.document_label
        country_name = self.document_country.name if self.document_country else 'N/A'
        return f'<SubmittedDocument "{self.filename}" for "{field_label}" ({country_name})>'


class GuidanceDocument(db.Model):
    """Staff-uploaded guidance or reference file (plugin or system owner)."""

    __tablename__ = "guidance_document"

    id = db.Column(db.Integer, primary_key=True)
    owner_key = db.Column(db.String(50), nullable=False, index=True)
    title = db.Column(db.String(500), nullable=True)
    filename = db.Column(db.String(255), nullable=False)
    storage_path = db.Column(db.String(1000), nullable=False)
    # Added by migration add_guidance_folder_path; no code reads it today but the column (and its
    # index below) exist in deployed databases, so it is declared to keep the model in sync (DB-2).
    folder_path = db.Column(db.String(1000), nullable=True)
    file_size_bytes = db.Column(db.Integer, nullable=True)
    description = db.Column(db.Text, nullable=True)
    # FK has no ON DELETE on purpose (DB-4): NOT NULL ownership, so deleting a user who uploaded
    # guidance is refused by the database unless the rows are re-pointed first.
    # user_lifecycle.REASSIGNED_USER_COLUMNS re-points this column to the "Deleted user"
    # placeholder; do not switch to SET NULL without making this nullable.
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    uploaded_by_user = relationship("User", foreign_keys=[uploaded_by_user_id])

    __table_args__ = (
        db.Index("ix_guidance_document_owner_uploaded", "owner_key", "uploaded_at"),
        db.Index("ix_guidance_document_owner_folder", "owner_key", "folder_path"),  # migration add_guidance_folder_path (DB-2)
    )

    def __repr__(self):
        return f'<GuidanceDocument {self.id}: {self.filename} ({self.owner_key})>'


class ResourceSubcategory(db.Model):
    """Admin-managed subcategory for resources (e.g. publication series)."""
    __tablename__ = 'resource_subcategory'
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    display_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    resources = db.relationship('Resource', back_populates='resource_subcategory', lazy='dynamic')

    __table_args__ = (
        db.Index('ix_resource_subcategory_display_order', 'display_order'),
    )

    def __repr__(self):
        return f'<ResourceSubcategory {self.name!r}>'


class Resource(db.Model):
    __tablename__ = 'resource'
    id = Column(Integer, primary_key=True)
    resource_type = Column(String(50), nullable=False, default='publication')
    default_title = Column(String(255), nullable=False)
    default_description = Column(Text, nullable=True)
    publication_date = Column(Date, nullable=True)
    resource_subcategory_id = Column(
        Integer,
        ForeignKey('resource_subcategory.id', ondelete='SET NULL'),
        nullable=True,
    )
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationship to translations
    translations = db.relationship('ResourceTranslation', backref='resource', lazy='dynamic', cascade='all, delete-orphan')
    resource_subcategory = db.relationship('ResourceSubcategory', back_populates='resources')

    __table_args__ = (
        db.Index('ix_resource_type', 'resource_type'),
        db.Index('ix_resource_pub_date', 'publication_date'),
        db.Index('ix_resource_created_at', 'created_at'),
        db.Index('ix_resource_subcategory_id', 'resource_subcategory_id'),
    )

    def __repr__(self):
        return f'<Resource {self.default_title}>'

    def get_translation(self, language_code):
        """Get translation for a language code (normalized; case-insensitive fallback for legacy rows)."""
        if language_code is None:
            return None
        code = str(language_code).strip().lower()
        if not code:
            return None
        translation = self.translations.filter_by(language_code=code).first()
        if translation is not None:
            return translation
        return (
            self.translations.filter(func.lower(ResourceTranslation.language_code) == code).first()
        )

    def get_title(self, language_code='en'):
        """Get title in specific language, fallback to default"""
        translation = self.get_translation(language_code)
        return translation.title if translation else self.default_title

    def get_description(self, language_code='en'):
        """Get description in specific language, fallback to default"""
        translation = self.get_translation(language_code)
        return translation.description if translation else self.default_description

    def get_available_languages(self):
        """Get list of language codes that have translations"""
        return [t.language_code for t in self.translations]


class ResourceTranslation(db.Model):
    __tablename__ = 'resource_translation'
    id = Column(Integer, primary_key=True)
    resource_id = Column(Integer, ForeignKey('resource.id'), nullable=False)
    language_code = Column(String(10), nullable=False)  # e.g., 'en', 'fr', 'es'

    # Translated content
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)

    # Language-specific file information
    filename = Column(String(255), nullable=True)  # Original secure filename of the document
    file_relative_path = Column(String(512), nullable=True)  # e.g., <uuid_folder>/<language>/<filename>
    # Public link when the file is hosted elsewhere (FDRS YouTube resources).
    external_url = Column(String(1000), nullable=True)

    # Language-specific thumbnail
    thumbnail_filename = Column(String(255), nullable=True)  # Original secure filename of the thumbnail
    thumbnail_relative_path = Column(String(512), nullable=True)  # e.g., <uuid_folder>/<language>/thumbnails/<thumb_filename>

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Unique constraint to prevent duplicate translations for same language
    __table_args__ = (
        db.UniqueConstraint('resource_id', 'language_code', name='_resource_language_uc'),
        db.Index('ix_resource_tr_lang', 'language_code'),
    )

    @property
    def has_uploaded_document(self):
        """True if a main document file is stored (path and/or filename)."""
        if self.filename and str(self.filename).strip():
            return True
        return bool(self.file_relative_path and str(self.file_relative_path).strip())

    @property
    def has_external_link(self):
        """True when this language points at a public URL instead of an uploaded file."""
        return bool(self.external_url and str(self.external_url).strip())

    @property
    def public_external_url(self):
        """Allowlisted link safe to render or redirect to, or None."""
        from app.utils.http.external_url_validation import safe_resource_external_url

        raw = self.external_url
        if not isinstance(raw, str):
            return None
        return safe_resource_external_url(raw)

    @property
    def document_display_name(self):
        """Human-readable document name for admin UI (prefers original filename)."""
        if self.filename and str(self.filename).strip():
            return str(self.filename).strip()
        path = (self.file_relative_path or '').strip()
        if not path:
            return None
        normalized = path.replace('\\', '/')
        return normalized.rsplit('/', 1)[-1] or None

    @property
    def source_document_is_pdf(self):
        """Whether the stored main file is a PDF (by name or path)."""
        fn = (self.filename or '').lower()
        rel = (self.file_relative_path or '').lower()
        return fn.endswith('.pdf') or rel.endswith('.pdf')

    def __repr__(self):
        return f'<ResourceTranslation {self.title} ({self.language_code})>'


def _submitted_document_status_history_value(submitted: SubmittedDocument):
    """Previous ``status`` before flush, or None if unchanged."""
    try:
        hist = attributes.get_history(submitted, "status")
    except Exception:
        return None
    if not hist.has_changes() or not hist.deleted:
        return None
    prev = hist.deleted[0]
    if hasattr(prev, "value"):
        return prev.value
    return prev


def _sync_linked_ai_documents_before_flush(session, flush_context, instances) -> None:
    """Keep linked AIDocument rows in sync when SubmittedDocument rows are flushed."""
    dirty_docs = [obj for obj in session.dirty if isinstance(obj, SubmittedDocument)]
    if not dirty_docs:
        return
    try:
        from app.services.ai.documents.ingest import sync_ai_document_from_submitted
    except Exception as e:
        logger.warning("AI document sync import failed during SubmittedDocument flush: %s", e)
        return

    with session.no_autoflush:
        for submitted in dirty_docs:
            try:
                sync_ai_document_from_submitted(
                    submitted,
                    status_changed_from=_submitted_document_status_history_value(submitted),
                )
            except Exception as e:
                logger.warning(
                    "AI document sync failed for submitted_document %s: %s",
                    getattr(submitted, "id", None),
                    e,
                    exc_info=True,
                )


event.listens_for(Session, "before_flush")(_sync_linked_ai_documents_before_flush)
