"""
Assignment-related models for form assignments and public submissions.
"""
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

SUBMISSION_REVIEW_RECIPIENT_FDS = 'fds_member'
SUBMISSION_REVIEW_RECIPIENT_SPECIFIC = 'specific_admin'
SUBMISSION_REVIEW_RECIPIENT_MODES = frozenset({
    SUBMISSION_REVIEW_RECIPIENT_FDS,
    SUBMISSION_REVIEW_RECIPIENT_SPECIFIC,
})
from sqlalchemy import Column, Integer, ForeignKey, String, DateTime, Date, Boolean, Enum, JSON, and_, or_, Table, true
from sqlalchemy.orm import relationship, backref, foreign
from sqlalchemy import and_
from ..extensions import db
from .enums import AssignmentEntityStatusValue, AssignmentSectionStatusValue, PublicSubmissionStatus
from app.utils.common.datetime_helpers import utcnow, now_in_org_timezone

# Deadline timezone policy (PL-18): ``AssignedForm.expiry_date`` and
# ``AssignmentEntityStatus.due_date`` are calendar dates in the organization timezone
# (Geneva / Europe/Zurich), not UTC instants. ``due_date`` is stored as that date at
# naive 00:00. A deadline day is inclusive: it is passed once the org-local date is
# later. Details: ``app/services/assignments/deadlines.py``.

assigned_form_submission_review_recipient = Table(
    'assigned_form_submission_review_recipient',
    db.metadata,
    Column(
        'assigned_form_id',
        Integer,
        ForeignKey('assigned_form.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column(
        'user_id',
        Integer,
        ForeignKey('user.id', ondelete='CASCADE'),
        primary_key=True,
    ),
)

assigned_form_allowed_role = Table(
    'assigned_form_allowed_role',
    db.metadata,
    Column(
        'assigned_form_id',
        Integer,
        ForeignKey('assigned_form.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column(
        'role_id',
        Integer,
        ForeignKey('rbac_role.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column('created_at', DateTime, default=utcnow, nullable=False),
    db.Index('ix_assigned_form_allowed_role_role', 'role_id'),
)

user_assignment_access = Table(
    'user_assignment_access',
    db.metadata,
    Column(
        'user_id',
        Integer,
        ForeignKey('user.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column(
        'assigned_form_id',
        Integer,
        ForeignKey('assigned_form.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column('created_at', DateTime, default=utcnow, nullable=False),
    db.Index('ix_user_assignment_access_user', 'user_id'),
    db.Index('ix_user_assignment_access_assignment', 'assigned_form_id'),
)

# Templates whose assignments a user may reach when assignment_access_mode is
# 'templates'. A row grants every current and future assignment of that template.
user_assignment_template_access = Table(
    'user_assignment_template_access',
    db.metadata,
    Column(
        'user_id',
        Integer,
        ForeignKey('user.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column(
        'template_id',
        Integer,
        ForeignKey('form_template.id', ondelete='CASCADE'),
        primary_key=True,
    ),
    Column('created_at', DateTime, default=utcnow, nullable=False),
    db.Index('ix_user_assignment_template_access_user', 'user_id'),
    db.Index('ix_user_assignment_template_access_template', 'template_id'),
)


class ReportingPeriod(db.Model):
    """Typed reporting period catalog for assignment periods."""
    __tablename__ = 'reporting_period'

    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)
    period_type = Column(String(20), nullable=False)  # annual, quarterly, custom
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    assigned_forms = relationship('AssignedForm', backref='reporting_period', lazy='dynamic')

    __table_args__ = (
        db.Index('ix_reporting_period_dates', 'period_start', 'period_end'),
        db.Index('ix_reporting_period_type', 'period_type'),
    )

    def __repr__(self):
        return f'<ReportingPeriod {self.name} ({self.period_start} - {self.period_end})>'


class AssignedForm(db.Model):
    __tablename__ = 'assigned_form'
    id = Column(Integer, primary_key=True)
    template_id = Column(Integer, ForeignKey('form_template.id'), nullable=False)
    period_name = Column(String(100), nullable=False)
    period_id = Column(Integer, ForeignKey('reporting_period.id', ondelete='SET NULL'), nullable=True)
    period_start = Column(Date, nullable=True)
    period_end = Column(Date, nullable=True)
    assigned_at = Column(DateTime, default=utcnow)

    # campaign (default) = multi-entity round; project_cycle = one project report
    scope = Column(String(20), nullable=False, default='campaign', server_default='campaign')
    # Owning project when scope=project_cycle (NULL for campaign assignments)
    project_id = Column(Integer, ForeignKey('project.id', ondelete='CASCADE'), nullable=True)

    # Admin pause toggle (independent of closed lifecycle state)
    is_active = Column(Boolean, default=True, nullable=False)
    # Reporting cycle ended (UI/workflow label); does not block viewing the form
    is_closed = Column(Boolean, default=False, nullable=False)
    # Expiry date: after this date the assignment is treated as Closed (optional)
    expiry_date = Column(Date, nullable=True)
    # Public URL fields for unified assignment system
    unique_token = Column(String(36), unique=True, nullable=True)  # UUID for public URL
    is_public_active = Column(Boolean, default=False, nullable=False)  # Public URL status

    # When true, non-org focal points must use sent_for_review before upstream submit
    requires_delegation_review = Column(Boolean, default=False, nullable=False)

    # Structured UPR Country Reporting Excel workbook (export/import on entry form)
    enable_upr_country_reporting_excel = Column(Boolean, default=False, nullable=False)

    # Structured Unified Country Plan Excel workbook (T24 planning; export/import on entry form)
    enable_unified_country_plan_excel = Column(Boolean, default=False, nullable=False)

    # Generic form Excel export/import (flat item-row workbook on entry form)
    enable_export_excel = Column(Boolean, default=False, nullable=False)
    enable_import_excel = Column(Boolean, default=False, nullable=False)

    # PDF export on entry form
    enable_export_pdf = Column(Boolean, default=False, nullable=False)

    # Attach the entry-form PDF / filled Excel snapshot to submit and approve emails
    email_attach_pdf = Column(Boolean, default=False, nullable=False)
    email_attach_excel = Column(Boolean, default=False, nullable=False)

    # When true, each form page can be saved/submitted independently
    enable_page_submission = Column(Boolean, default=False, nullable=False)

    # When true, the mobile app can save this form for use without a connection.
    # Off until an admin opts in, including assignments that already exist.
    enable_offline_download = Column(Boolean, default=False, nullable=False)

    # Public form: ask the submitter for their name and email. On by default so
    # existing public links keep behaving as before.
    public_collect_submitter_info = Column(
        Boolean, default=True, nullable=False, server_default=true()
    )

    # Public form: key of a visual theme from app/services/public/form_themes.py
    # (e.g. a campaign look). None means the standard form.
    public_form_theme = Column(String(50), nullable=True)

    # Optional override for the assignment's display name.
    # When None the UI falls back to "<template name> – <period>".
    custom_name = Column(String(200), nullable=True)
    # Per-language translations for custom_name, keyed by ISO code {"ar": "...", "fr": "..."}.
    # English is always stored in custom_name; this dict holds non-English variants.
    custom_name_translations = Column(JSON, nullable=True)

    # Data ownership governance
    data_owner_id = Column(Integer, ForeignKey('user.id', ondelete='SET NULL'), nullable=True)

    # IFRC reviewer notified when an entity submits (default: country FDS member).
    submission_review_recipient_mode = Column(
        String(20),
        nullable=False,
        default=SUBMISSION_REVIEW_RECIPIENT_FDS,
        server_default=SUBMISSION_REVIEW_RECIPIENT_FDS,
    )
    # Activation audit — who toggled is_active or closed/reopened this assignment
    activated_by_user_id = Column(Integer, ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    deactivated_by_user_id = Column(Integer, ForeignKey('user.id', ondelete='SET NULL'), nullable=True)

    data_owner_user = relationship('User', foreign_keys=[data_owner_id])
    submission_review_recipient_users = relationship(
        'User',
        secondary=assigned_form_submission_review_recipient,
        lazy='select',
    )
    activated_by_user = relationship('User', foreign_keys=[activated_by_user_id])
    deactivated_by_user = relationship('User', foreign_keys=[deactivated_by_user_id])
    project = relationship(
        'Project',
        foreign_keys=[project_id],
        backref=backref('cycle_assignments', passive_deletes='all'),
    )
    # Access Groups (RbacRole.kind == 'group') allowed to see and work on this
    # assignment. Empty means no audience limit. Permission roles stored here
    # are ignored by the access check and dropped the next time this is saved.
    allowed_roles = relationship(
        'RbacRole',
        secondary=assigned_form_allowed_role,
        lazy='select',
        order_by='RbacRole.name',
    )

    # Relationship to country-specific AssignmentEntityStatus entries (filtered view)
    country_statuses = relationship(
        'AssignmentEntityStatus',
        primaryjoin=lambda: and_(AssignedForm.id == foreign(AssignmentEntityStatus.assigned_form_id),
                                 AssignmentEntityStatus.entity_type == 'country'),
        lazy='dynamic',
        viewonly=True
    )

    # Relationship to public submissions (for unified assignment system)
    public_submissions = relationship('PublicSubmission', backref='assigned_form', lazy='dynamic', cascade="all, delete-orphan")

    __table_args__ = (
        db.UniqueConstraint('template_id', 'period_name', name='uq_assigned_form_template_period'),
        db.Index('ix_assigned_form_template_period', 'template_id', 'period_name'),
        db.Index('ix_assigned_form_period', 'period_id'),
        db.Index('ix_assigned_form_period_dates', 'period_start', 'period_end'),
        db.Index('ix_assigned_form_public_token', 'unique_token'),
        db.Index('ix_assigned_form_public_active', 'is_public_active'),
        db.Index('ix_assigned_form_assigned_at', 'assigned_at'),
        db.Index('ix_assigned_form_is_active', 'is_active'),
        db.Index('ix_assigned_form_data_owner', 'data_owner_id'),
        db.Index('ix_assigned_form_activated_by', 'activated_by_user_id'),
        db.Index('ix_assigned_form_deactivated_by', 'deactivated_by_user_id'),
        db.Index('ix_assigned_form_custom_name', 'custom_name'),
        db.Index('ix_assigned_form_scope', 'scope'),
        db.Index('ix_assigned_form_project', 'project_id'),
    )

    @property
    def is_project_cycle(self) -> bool:
        return (self.scope or 'campaign') == 'project_cycle'

    @property
    def is_role_restricted(self) -> bool:
        """True when only users holding one of ``allowed_roles`` may access this assignment."""
        return bool(self.allowed_roles)

    @property
    def allowed_role_ids(self) -> list:
        return [int(r.id) for r in self.allowed_roles]

    @property
    def submission_review_recipient_user_ids_csv(self) -> str:
        return ','.join(str(u.id) for u in self.submission_review_recipient_users)

    @property
    def earliest_due_date(self):
        """Return the earliest non-null due_date across all entity statuses."""
        row = (
            AssignmentEntityStatus.query
            .filter_by(assigned_form_id=self.id)
            .filter(AssignmentEntityStatus.due_date.isnot(None))
            .order_by(AssignmentEntityStatus.due_date.asc())
            .with_entities(AssignmentEntityStatus.due_date)
            .first()
        )
        return row[0] if row else None

    @property
    def has_multiple_due_dates(self):
        """True when entities have more than one distinct due_date."""
        from sqlalchemy import func
        count = (
            AssignmentEntityStatus.query
            .filter_by(assigned_form_id=self.id)
            .filter(AssignmentEntityStatus.due_date.isnot(None))
            .with_entities(func.count(func.distinct(AssignmentEntityStatus.due_date)))
            .scalar()
        )
        return count > 1

    @property
    def countries(self):
        """Get countries for country-level entity statuses (AES)."""
        from app.utils.api.api_serialization import batch_countries_for_aes_list, _country_for_aes

        statuses = self.country_statuses.all()
        if not statuses:
            return []
        countries_map = batch_countries_for_aes_list(statuses)
        result = []
        for aes in statuses:
            country = _country_for_aes(aes, countries_map)
            if country:
                result.append(country)
        return result

    @property
    def public_countries(self):
        """Get countries that are available for public reporting (AES)."""
        from app.utils.api.api_serialization import batch_countries_for_aes_list, _country_for_aes

        statuses = self.country_statuses.filter_by(is_public_available=True).all()
        if not statuses:
            return []
        countries_map = batch_countries_for_aes_list(statuses)
        result = []
        for aes in statuses:
            country = _country_for_aes(aes, countries_map)
            if country:
                result.append(country)
        return result

    @property
    def is_public_country_scoped(self) -> bool:
        """True when this assignment is rolled out to countries.

        Country-scoped public links make the submitter pick one of the countries
        enabled for public submission. An assignment with no country rows at all
        (a survey or other general form) takes public submissions without a country.
        """
        return self.country_statuses.first() is not None

    def add_country(self, country):
        """Add a country to this assignment by creating an AssignmentEntityStatus entry."""
        existing_aes = AssignmentEntityStatus.query.filter_by(
            assigned_form_id=self.id,
            entity_type='country',
            entity_id=country.id
        ).first()
        if not existing_aes:
            new_aes = AssignmentEntityStatus(
                assigned_form_id=self.id,
                entity_type='country',
                entity_id=country.id,
                status=AssignmentEntityStatusValue.pending,
            )
            db.session.add(new_aes)
            return new_aes
        return existing_aes

    def remove_country(self, country):
        """Remove a country from this assignment by deleting the AES entry."""
        existing_aes = AssignmentEntityStatus.query.filter_by(
            assigned_form_id=self.id,
            entity_type='country',
            entity_id=country.id
        ).first()
        if existing_aes:
            db.session.delete(existing_aes)
            return True
        return False

    def generate_public_url(self):
        """Generate a unique token for public URL access."""
        import uuid
        if not self.unique_token:
            self.unique_token = str(uuid.uuid4())
        return self.unique_token

    def get_public_url(self, external=True):
        """Get the public URL for this assignment."""
        if not self.unique_token:
            return None
        from flask import url_for
        return url_for('forms.fill_public_form', public_token=self.unique_token, _external=external)

    def has_public_url(self):
        """Check if this assignment has a public URL generated."""
        return self.unique_token is not None

    def is_public_accessible(self):
        """Check if the public URL is active and accessible."""
        return self.has_public_url() and self.is_public_active

    @property
    def is_effectively_closed(self):
        """True if assignment is explicitly closed or past its expiry date."""
        if self.is_closed:
            return True
        if self.expiry_date is None:
            return False
        today = now_in_org_timezone().date()
        return self.expiry_date < today

    @property
    def is_entry_allowed(self) -> bool:
        """Whether logged-in users may open the assignment form (deactivate blocks; close does not)."""
        return self.is_active

    def get_custom_name_translation(self, lang: str) -> str:
        """Return the translation for *lang*, falling back to English custom_name."""
        if self.custom_name_translations and isinstance(self.custom_name_translations, dict):
            val = self.custom_name_translations.get(lang)
            if val and str(val).strip():
                return str(val).strip()
        return self.custom_name or ''

    def set_custom_name_translation(self, lang: str, text: str) -> None:
        """Set (or clear) the translation for *lang*.  Replaces the whole dict so SQLAlchemy
        detects the mutation without needing flag_modified."""
        current = dict(self.custom_name_translations) if isinstance(self.custom_name_translations, dict) else {}
        text = (text or '').strip()
        if text:
            current[lang] = text
        else:
            current.pop(lang, None)
        self.custom_name_translations = current or None

    @property
    def display_name(self) -> str:
        """Human-readable name, locale-aware when inside a request context.

        Resolution order:
          1. custom_name_translations[current_locale]  (if set and non-English)
          2. custom_name                               (English / fallback)
          3. project name plus reporting months        (project-cycle reports)
          4. "<template> – <period>"                  (default)

        Cycle imports used to store ``<reference> · <slot>`` as custom_name.
        That generated label is ignored so the title can follow the reporting period.
        """
        generated_cycle_name = False
        if self.is_project_cycle:
            from contextlib import suppress
            with suppress(Exception):
                from app.services.projects.service import cycle_custom_name_is_generated
                generated_cycle_name = cycle_custom_name_is_generated(self)
        if self.custom_name and not generated_cycle_name:
            from contextlib import suppress
            with suppress(Exception):
                from app.utils.forms.form_localization import get_translation_key
                lang = get_translation_key()
                if lang and lang != 'en' and self.custom_name_translations:
                    val = self.custom_name_translations.get(lang)
                    if val and str(val).strip():
                        return str(val).strip()
            return self.custom_name
        if self.is_project_cycle:
            from contextlib import suppress
            with suppress(Exception):
                from app.services.projects.service import project_cycle_report_title
                title = project_cycle_report_title(self)
                if title:
                    return title
        template_name = self.template.name if self.template else 'Template Missing'
        return f"{template_name} \u2013 {self.period_name}" if self.period_name else template_name

    @property
    def is_public_submission_allowed(self) -> bool:
        """Whether the public URL may accept new submissions."""
        return self.is_active and not self.is_effectively_closed

    @classmethod
    def operational_clause(cls):
        """SQL filter for assignments with an open data-collection round (governance metrics)."""
        today = now_in_org_timezone().date()
        return and_(
            cls.is_active.is_(True),
            cls.is_closed.is_(False),
            or_(cls.expiry_date.is_(None), cls.expiry_date >= today),
        )

    def toggle_public_access(self):
        """Toggle the public access status."""
        if self.has_public_url():
            self.is_public_active = not self.is_public_active
        return self.is_public_active

    def __repr__(self):
        country_names = ", ".join([c.name for c in self.countries]) if self.countries else "N/A"
        template_name = self.template.name if self.template else "N/A"
        public_status = " (Public)" if self.is_public_accessible() else ""
        return f'<AssignedForm {template_name} for {country_names} ({self.period_name}){public_status}>'


SCHEDULED_ASSIGNMENT_CREATE_PENDING = 'pending'
SCHEDULED_ASSIGNMENT_CREATE_RUNNING = 'running'
SCHEDULED_ASSIGNMENT_CREATE_COMPLETED = 'completed'
SCHEDULED_ASSIGNMENT_CREATE_FAILED = 'failed'
SCHEDULED_ASSIGNMENT_CREATE_CANCELLED = 'cancelled'
SCHEDULED_ASSIGNMENT_CREATE_STATUSES = frozenset({
    SCHEDULED_ASSIGNMENT_CREATE_PENDING,
    SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
    SCHEDULED_ASSIGNMENT_CREATE_COMPLETED,
    SCHEDULED_ASSIGNMENT_CREATE_FAILED,
    SCHEDULED_ASSIGNMENT_CREATE_CANCELLED,
})
SCHEDULED_ASSIGNMENT_CREATE_OPEN_STATUSES = frozenset({
    SCHEDULED_ASSIGNMENT_CREATE_PENDING,
    SCHEDULED_ASSIGNMENT_CREATE_RUNNING,
    SCHEDULED_ASSIGNMENT_CREATE_FAILED,
})
SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES = frozenset({
    SCHEDULED_ASSIGNMENT_CREATE_PENDING,
    SCHEDULED_ASSIGNMENT_CREATE_FAILED,
})


class ScheduledAssignmentCreate(db.Model):
    """A campaign assignment that will be created at ``scheduled_for``.

    The assignment itself is not written until the scheduled time (or an admin
    chooses Create now). ``payload`` stores the full create snapshot so the
    later create can apply entities, access, public URL, and notifications.
    """

    __tablename__ = 'scheduled_assignment_create'

    id = Column(Integer, primary_key=True)
    created_by_user_id = Column(Integer, ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    scheduled_for = Column(DateTime, nullable=False)
    status = Column(
        String(20),
        nullable=False,
        default=SCHEDULED_ASSIGNMENT_CREATE_PENDING,
        server_default=SCHEDULED_ASSIGNMENT_CREATE_PENDING,
    )
    payload = Column(JSON, nullable=False)
    template_id = Column(Integer, ForeignKey('form_template.id', ondelete='SET NULL'), nullable=True)
    period_name = Column(String(100), nullable=False)
    created_assignment_id = Column(
        Integer, ForeignKey('assigned_form.id', ondelete='SET NULL'), nullable=True
    )
    last_error = Column(String(600), nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    created_by_user = relationship('User', foreign_keys=[created_by_user_id])
    template = relationship('FormTemplate', foreign_keys=[template_id])
    created_assignment = relationship('AssignedForm', foreign_keys=[created_assignment_id])

    __table_args__ = (
        db.Index('ix_scheduled_assignment_create_status_for', 'status', 'scheduled_for'),
        db.Index('ix_scheduled_assignment_create_template_period', 'template_id', 'period_name'),
        db.Index('ix_scheduled_assignment_create_created_by', 'created_by_user_id'),
        db.Index('ix_scheduled_assignment_create_assignment', 'created_assignment_id'),
    )

    @property
    def is_editable(self) -> bool:
        return self.status in SCHEDULED_ASSIGNMENT_CREATE_EDITABLE_STATUSES

    def __repr__(self):
        return (
            f'<ScheduledAssignmentCreate {self.id} {self.period_name} '
            f'{self.status} at {self.scheduled_for}>'
        )


class AssignmentEntityStatus(db.Model):
    """Track assignment status for any organizational entity (polymorphic).

    This model replaces AssignmentCountryStatus with support for multiple entity types.
    """
    __tablename__ = 'assignment_entity_status'

    id = db.Column(db.Integer, primary_key=True)
    assigned_form_id = db.Column(db.Integer, db.ForeignKey('assigned_form.id', ondelete='CASCADE'), nullable=False)

    # Polymorphic entity reference
    entity_type = db.Column(db.String(50), nullable=False)  # 'country', 'ns_branch', 'ns_subbranch', etc.
    entity_id = db.Column(db.Integer, nullable=False)

    status = db.Column(
        Enum(
            AssignmentEntityStatusValue,
            name='assignmententitystatus',
            values_callable=lambda obj: [member.value for member in obj],
        ),
        default=AssignmentEntityStatusValue.pending,
        nullable=False,
    )
    status_timestamp = db.Column(db.DateTime, default=db.func.now())
    # Org-timezone calendar date stored as naive 00:00 (see deadline policy at top of module).
    due_date = db.Column(db.DateTime, nullable=True)
    is_public_available = db.Column(db.Boolean, default=False, nullable=False)

    # Submission / approval accountability — who changed status to Submitted / Approved
    submitted_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    approved_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    # Who last set *any* status (pending, in progress, submitted, approved, …)
    status_changed_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    # Separate timestamp for when the form was submitted (status_timestamp is overwritten on approval)
    submitted_at = db.Column(db.DateTime, nullable=True)

    # Delegation review workflow accountability
    sent_for_review_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    sent_for_review_at = db.Column(db.DateTime, nullable=True)
    # When the parent assignment round is closed, admins can reopen data entry for this entity only
    reopened_after_close = db.Column(db.Boolean, default=False, nullable=False)

    # Denormalized cache of AssignmentCompletionService.compute_for_assignment() (refreshed on save).
    completion_rate = db.Column(db.Numeric(5, 1), nullable=True)

    # Publication audit — when/who last ran the FDRS publication tool for this entity
    # (see FormData.published_value / plugins/fdrs/services/fdrs_publication_service.py).
    # Independent of the submit/approve workflow above: an entity can be (re-)published
    # regardless of its assignment status. Lets list/summary views show "last published"
    # without aggregating over form_data on every page load.
    published_at = db.Column(db.DateTime, nullable=True)
    published_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)

    # Relationships
    assigned_form = relationship('AssignedForm', backref=db.backref('entity_statuses', lazy='dynamic', cascade="all, delete-orphan"))
    submitted_by_user = db.relationship('User', foreign_keys=[submitted_by_user_id])
    approved_by_user = db.relationship('User', foreign_keys=[approved_by_user_id])
    status_changed_by_user = db.relationship('User', foreign_keys=[status_changed_by_user_id])
    sent_for_review_by_user = db.relationship('User', foreign_keys=[sent_for_review_by_user_id])
    published_by_user = db.relationship('User', foreign_keys=[published_by_user_id])

    # Relationship to FormData
    data_entries = relationship('FormData', lazy='dynamic', cascade="all, delete-orphan", foreign_keys='FormData.assignment_entity_status_id')

    page_statuses = relationship(
        'AssignmentPageStatus',
        lazy='dynamic',
        cascade="all, delete-orphan",
        back_populates='assignment_entity_status',
    )
    status_notes = relationship(
        'AssignmentEntityStatusNote',
        lazy='dynamic',
        cascade="all, delete-orphan",
        back_populates='assignment_entity_status',
    )

    # Relationship to SubmittedDocuments
    submitted_documents = relationship('SubmittedDocument', lazy='dynamic', cascade="all, delete-orphan", foreign_keys='SubmittedDocument.assignment_entity_status_id')

    def is_round_closed_for_entity(self) -> bool:
        """True when the parent assignment round is closed and this entity has not been reopened."""
        if self.reopened_after_close:
            return False
        assigned_form = self.assigned_form
        if assigned_form and assigned_form.is_effectively_closed:
            return True
        return self.is_project_closed()

    def is_project_closed(self) -> bool:
        """True when a project-entity AES is still on a live project that is closed.

        Prefer closing the parent ``AssignedForm`` (``scope=project_cycle``) instead.
        Kept as a safety net for any leftover shared-slot AES rows.
        """
        if self.entity_type != 'project':
            return False
        assigned_form = self.assigned_form
        if assigned_form is not None and getattr(assigned_form, 'is_project_cycle', False):
            # Per-project cycle assignments carry is_closed themselves.
            return False
        from app.models.projects import Project
        project = db.session.get(Project, self.entity_id)
        return bool(project and not project.is_open)

    __table_args__ = (
        db.UniqueConstraint('assigned_form_id', 'entity_type', 'entity_id', name='_assigned_entity_uc'),
        db.Index('ix_aes_assigned_form', 'assigned_form_id'),
        db.Index('ix_aes_entity', 'entity_type', 'entity_id'),
        db.Index('ix_aes_status', 'status'),
        db.Index('ix_aes_is_public_available', 'is_public_available'),
        db.Index('ix_aes_due_date', 'due_date'),
        db.Index('ix_aes_status_timestamp', 'status_timestamp'),
        db.Index('ix_aes_submitted_by', 'submitted_by_user_id'),
        db.Index('ix_aes_approved_by', 'approved_by_user_id'),
        db.Index('ix_aes_status_changed_by', 'status_changed_by_user_id'),
        db.Index('ix_aes_submitted_at', 'submitted_at'),
        db.Index('ix_aes_sent_for_review_by', 'sent_for_review_by_user_id'),
        db.Index('ix_aes_sent_for_review_at', 'sent_for_review_at'),
        db.Index('ix_aes_published_at', 'published_at'),
        db.Index('ix_aes_published_by', 'published_by_user_id'),
    )

    @property
    def entity(self):
        """Get the actual entity object based on entity_type and entity_id."""
        from app.services.organization.entity_service import EntityService
        return EntityService.get_entity(self.entity_type, self.entity_id)

    @property
    def country(self):
        """Get the related country for this entity.

        For backward compatibility and to get the country regardless of entity type.
        Returns the actual Country object if entity_type is 'country', or the parent
        country for NS branches/departments.
        """
        from app.services.organization.entity_service import EntityService
        return EntityService.get_country_for_entity(self.entity_type, self.entity_id)

    @property
    def country_id(self):
        """Compatibility helper for legacy code that expects a country_id field."""
        # If entity_type is 'country', entity_id is the country_id
        if self.entity_type == 'country':
            return self.entity_id

        # For other entity types, try to get country through the country property
        try:
            c = self.country
            if c and hasattr(c, 'id'):
                return c.id
        except Exception as e:
            logger.debug("country property failed (detached instance?): %s", e)
        return None

    def __repr__(self):
        entity_info = f"{self.entity_type}:{self.entity_id}"
        return f'<AssignmentEntityStatus Assignment:{self.assigned_form_id}, Entity:{entity_info}, Status:{self.status.value}>'


class AssignmentPageStatus(db.Model):
    """Per-page workflow status for one assignment entity."""

    __tablename__ = 'assignment_page_status'

    id = db.Column(db.Integer, primary_key=True)
    assignment_entity_status_id = db.Column(
        db.Integer,
        db.ForeignKey('assignment_entity_status.id', ondelete='CASCADE'),
        nullable=False,
    )
    form_page_id = db.Column(
        db.Integer,
        db.ForeignKey('form_page.id', ondelete='CASCADE'),
        nullable=False,
    )
    status = db.Column(
        db.String(20),
        nullable=False,
        default=AssignmentSectionStatusValue.not_started.value,
    )
    submitted_by_user_id = db.Column(
        db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True
    )
    submitted_at = db.Column(db.DateTime, nullable=True)
    status_changed_by_user_id = db.Column(
        db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True
    )
    status_timestamp = db.Column(db.DateTime, default=utcnow)

    assignment_entity_status = relationship(
        'AssignmentEntityStatus',
        back_populates='page_statuses',
    )
    submitted_by_user = db.relationship('User', foreign_keys=[submitted_by_user_id])
    status_changed_by_user = db.relationship('User', foreign_keys=[status_changed_by_user_id])

    __table_args__ = (
        db.UniqueConstraint(
            'assignment_entity_status_id',
            'form_page_id',
            name='uq_aes_page_status',
        ),
        db.Index('ix_aps_aes', 'assignment_entity_status_id'),
        db.Index('ix_aps_page', 'form_page_id'),
        db.Index('ix_aps_status', 'status'),
        db.Index('ix_assignment_page_status_submitted_by_user_id', 'submitted_by_user_id'),
        db.Index('ix_assignment_page_status_status_changed_by_user_id', 'status_changed_by_user_id'),
    )

    def __repr__(self):
        return (
            f'<AssignmentPageStatus AES:{self.assignment_entity_status_id} '
            f'Page:{self.form_page_id} Status:{self.status}>'
        )


class AssignmentEntityStatusNote(db.Model):
    """A comment kept with the assignment status it was written against.

    The status is a snapshot: later status changes do not rewrite older notes.
    """

    __tablename__ = 'assignment_entity_status_note'

    id = db.Column(db.Integer, primary_key=True)
    assignment_entity_status_id = db.Column(
        db.Integer,
        db.ForeignKey('assignment_entity_status.id', ondelete='CASCADE'),
        nullable=False,
    )
    status = db.Column(db.String(32), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True
    )
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    assignment_entity_status = relationship(
        'AssignmentEntityStatus',
        back_populates='status_notes',
    )
    created_by_user = db.relationship('User', foreign_keys=[created_by_user_id])

    __table_args__ = (
        db.Index('ix_aesn_aes', 'assignment_entity_status_id'),
        db.Index('ix_aesn_aes_created', 'assignment_entity_status_id', 'created_at'),
        db.Index('ix_assignment_entity_status_note_created_by_user_id', 'created_by_user_id'),
    )

    def __repr__(self):
        return (
            f'<AssignmentEntityStatusNote {self.id} '
            f'AES:{self.assignment_entity_status_id} Status:{self.status}>'
        )


class PublicSubmission(db.Model):
    __tablename__ = 'public_submission'
    id = db.Column(db.Integer, primary_key=True)
    assigned_form_id = db.Column(db.Integer, db.ForeignKey('assigned_form.id', ondelete='CASCADE'), nullable=True)
    # NULL for public links that are not country-specific (surveys, general forms).
    country_id = db.Column(db.Integer, db.ForeignKey('country.id'), nullable=True)
    submitted_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    status = db.Column(
        Enum(
            PublicSubmissionStatus,
            name='publicsubmissionstatus',
            values_callable=lambda obj: [member.value for member in obj],
        ),
        default=PublicSubmissionStatus.pending,
        nullable=False,
    )
    submitter_name = db.Column(db.String(255), nullable=True)
    submitter_email = db.Column(db.String(255), nullable=True)

    # Reviewer accountability (PL-12): set on approve/reject.
    reviewed_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)

    # Abuse controls (SEC-3): keyed HMAC of the submitter IP (never the raw address) and the
    # uploaded bytes, so the per-IP/day upload cap can be enforced across workers.
    client_ip_hash = db.Column(db.String(64), nullable=True)
    upload_bytes = db.Column(db.BigInteger, nullable=False, default=0, server_default='0')

    # Relationships to the data and documents submitted as part of this submission
    data_entries = relationship('FormData', lazy='dynamic', cascade="all, delete-orphan")
    submitted_documents = relationship('SubmittedDocument', lazy='dynamic', cascade="all, delete-orphan")

    __table_args__ = (
        db.Index('ix_public_submission_assigned_country', 'assigned_form_id', 'country_id'),
        db.Index('ix_public_submission_submitted_at', 'submitted_at'),
        db.Index('ix_public_submission_status', 'status'),
        db.Index('ix_public_submission_submitter_email', 'submitter_email'),
        db.Index('ix_public_submission_ip_submitted', 'client_ip_hash', 'submitted_at'),
        db.Index('ix_public_submission_country_id', 'country_id'),
        db.Index('ix_public_submission_reviewed_by', 'reviewed_by_user_id'),
        db.Index('ix_public_submission_assigned_submitted', 'assigned_form_id', 'submitted_at'),
    )

    def __repr__(self):
        assignment_info = f"AssignedForm:{self.assigned_form_id}" if self.assigned_form_id else "NoAssignment"
        country_name = self.country.name if self.country else 'N/A'
        return f'<PublicSubmission ID:{self.id} {assignment_info} Country:{country_name} Status:{self.status.value}>'
