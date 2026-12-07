"""
Organization hierarchy models for National Society structure.
"""
from datetime import datetime
from sqlalchemy import Column, Integer, Float, ForeignKey, String, Text, DateTime, Boolean, Date, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship, backref, validates
from ..extensions import db
from app.utils.common.datetime_helpers import utcnow


NS_STATUS_ACTIVE = "Active"
NS_STATUS_DISSOLVED = "Dissolved"
NS_STATUS_SUSPENDED = "Suspended"
NS_STATUS_NO_DIRECT_COMMS = "No direct comms"
NS_STATUS_INACTIVE = "Inactive"

# Stored Title-Case values; Dissolved/Suspended are IFRC membership statuses.
NS_STATUSES = (
    NS_STATUS_ACTIVE,
    NS_STATUS_DISSOLVED,
    NS_STATUS_SUSPENDED,
    NS_STATUS_NO_DIRECT_COMMS,
    NS_STATUS_INACTIVE,
)
NS_STATUS_CHOICES = [(value, value) for value in NS_STATUSES]

# Legacy FDRS public site zones (data.ifrc.org ZON_Code).
FDRS_ZONES = {
    "S1": "Africa",
    "S2": "Americas",
    "S3": "Asia Pacific",
    "S4": "Europe and Central Asia",
    "S5": "Middle East and North Africa",
}


def _ns_status_key(value):
    return " ".join((value or "").casefold().replace("_", " ").split())


_NS_STATUS_LOOKUP = {_ns_status_key(value): value for value in NS_STATUSES}
_NS_NON_ACTIVE_STATUSES = frozenset(
    (NS_STATUS_DISSOLVED, NS_STATUS_SUSPENDED, NS_STATUS_NO_DIRECT_COMMS, NS_STATUS_INACTIVE)
)


def canonicalize_ns_status(value):
    """Return a canonical NS status string, or None if blank/unknown."""
    raw = (value or "").strip()
    if not raw:
        return None
    return _NS_STATUS_LOOKUP.get(_ns_status_key(raw))


def resolve_ns_status(status=None, is_active=True):
    """Resolve status + is_active into a stored (status, is_active) pair.

    An explicit membership status wins. ``is_active`` is only used when status
    is blank (legacy writes that only flipped the boolean).
    """
    canonical = canonicalize_ns_status(status)
    if canonical in _NS_NON_ACTIVE_STATUSES:
        return canonical, False
    if canonical == NS_STATUS_ACTIVE:
        return NS_STATUS_ACTIVE, True
    if is_active is False:
        return NS_STATUS_INACTIVE, False
    return NS_STATUS_ACTIVE, True


class NationalSociety(db.Model):
    """Represents a National Society entity associated to a Country.

    One Country can have one or more National Societies.
    """
    __tablename__ = 'national_societies'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True, unique=True)
    description = db.Column(db.Text, nullable=True)
    # Multilingual NS Name fields
    name_translations = db.Column(JSONB, nullable=True)

    # Projects/Emergencies/Programs this NS is part of (tick-box categories).
    part_of = db.Column(JSONB, nullable=True)
    # Free-text values for text categories, keyed by category name.
    category_text = db.Column(JSONB, nullable=True)

    # Status and metadata. is_active is kept in sync with status (Active vs not).
    # No Python-side default: before_insert derives status from is_active when blank.
    status = db.Column(
        db.String(50),
        nullable=False,
        index=True,
        server_default=NS_STATUS_ACTIVE,
    )
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Foreign key relationships
    country_id = db.Column(db.Integer, db.ForeignKey('country.id'), nullable=False, index=True)

    # FDRS ns_logos file stored under system/ns/ (usually {ISO3}.png).
    logo_filename = db.Column(db.String(255), nullable=True)

    # Legacy data.ifrc.org identity. ``code`` is not the DON code.
    fdrs_don_code = db.Column(db.String(20), nullable=True, unique=True, index=True)
    fdrs_zone_code = db.Column(db.String(2), nullable=True, index=True)
    fdrs_zone_name = db.Column(db.String(100), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    admission_date = db.Column(db.Date, nullable=True)
    admission_date_note = db.Column(db.Text, nullable=True)
    currency_code = db.Column(db.String(3), nullable=True)
    fdrs_search_string = db.Column(db.Text, nullable=True)
    website = db.Column(db.Text, nullable=True)
    facebook = db.Column(db.Text, nullable=True)
    twitter = db.Column(db.Text, nullable=True)
    other_social = db.Column(db.Text, nullable=True)

    # Relationships
    country = db.relationship('Country', backref='national_societies')

    def __repr__(self):
        country_name = self.country.name if self.country else 'N/A'
        return f'<NationalSociety {self.name} ({country_name})>'

    @validates('code')
    def _normalize_code(self, key, value):
        # Convert blank or whitespace-only codes to NULL to avoid unique conflicts on empty strings
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None

    # Translation helpers
    def get_name_translation(self, language: str):
        if self.name_translations and language in self.name_translations:
            return self.name_translations[language]
        return self.name

    def set_name_translation(self, language: str, text: str):
        if not self.name_translations:
            self.name_translations = {}
        if text and text.strip():
            self.name_translations[language] = text.strip()
        elif language in self.name_translations:
            del self.name_translations[language]


    @property
    def has_logo(self) -> bool:
        return bool((self.logo_filename or "").strip())

    @property
    def status_label(self) -> str:
        status, _is_active = resolve_ns_status(self.status, self.is_active)
        return status


@event.listens_for(NationalSociety, "before_insert")
@event.listens_for(NationalSociety, "before_update")
def _sync_national_society_status(mapper, connection, target):
    status, is_active = resolve_ns_status(
        getattr(target, "status", None),
        getattr(target, "is_active", True),
    )
    target.status = status
    target.is_active = is_active


class NSBranch(db.Model):
    """Represents a National Society branch within a country."""
    __tablename__ = 'ns_branches'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True, unique=True)  # Optional unique code
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Geographic information
    address = db.Column(db.Text, nullable=True)
    city = db.Column(db.String(100), nullable=True)
    postal_code = db.Column(db.String(20), nullable=True)
    coordinates = db.Column(db.String(100), nullable=True)  # Latitude,Longitude format

    # Contact information
    phone = db.Column(db.String(50), nullable=True)
    email = db.Column(db.String(255), nullable=True)
    website = db.Column(db.String(255), nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    established_date = db.Column(db.Date, nullable=True)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Foreign key relationships
    country_id = db.Column(db.Integer, db.ForeignKey('country.id'), nullable=False, index=True)

    # Relationships
    country = db.relationship('Country', backref='ns_branches')
    subbranches = db.relationship('NSSubBranch', backref='branch', lazy='dynamic', cascade="all, delete-orphan")
    local_units = db.relationship('NSLocalUnit', backref='branch', lazy='dynamic', cascade="all, delete-orphan")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.created_at is None:
            self.created_at = utcnow()
        if self.updated_at is None:
            self.updated_at = utcnow()

    def __repr__(self):
        country_name = self.country.name if self.country else 'N/A'
        return f'<NSBranch {self.name} ({country_name})>'

    @validates('code')
    def _normalize_code(self, key, value):
        # Convert blank or whitespace-only codes to NULL to avoid unique conflicts on empty strings
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class NSSubBranch(db.Model):
    """Represents a National Society sub-branch within a branch."""
    __tablename__ = 'ns_subbranches'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True)  # Optional code (not unique across all subbranches)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Geographic information
    address = db.Column(db.Text, nullable=True)
    city = db.Column(db.String(100), nullable=True)
    postal_code = db.Column(db.String(20), nullable=True)
    coordinates = db.Column(db.String(100), nullable=True)  # Latitude,Longitude format

    # Contact information
    phone = db.Column(db.String(50), nullable=True)
    email = db.Column(db.String(255), nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    established_date = db.Column(db.Date, nullable=True)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Foreign key relationships
    branch_id = db.Column(db.Integer, db.ForeignKey('ns_branches.id'), nullable=False, index=True)  # FK index (DB-3)

    # Relationships
    local_units = db.relationship('NSLocalUnit', backref='subbranch', lazy='dynamic', cascade="all, delete-orphan")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.created_at is None:
            self.created_at = utcnow()
        if self.updated_at is None:
            self.updated_at = utcnow()

    def __repr__(self):
        branch_name = self.branch.name if self.branch else 'N/A'
        return f'<NSSubBranch {self.name} (Branch: {branch_name})>'


class NSLocalUnit(db.Model):
    """Represents a National Society local unit within a branch or sub-branch."""
    __tablename__ = 'ns_localunits'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True)  # Optional code (not unique across all local units)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Geographic information
    address = db.Column(db.Text, nullable=True)
    city = db.Column(db.String(100), nullable=True)
    postal_code = db.Column(db.String(20), nullable=True)
    coordinates = db.Column(db.String(100), nullable=True)  # Latitude,Longitude format

    # Contact information
    phone = db.Column(db.String(50), nullable=True)
    email = db.Column(db.String(255), nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    established_date = db.Column(db.Date, nullable=True)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Foreign key relationships - local units can belong to either a branch directly or a sub-branch
    branch_id = db.Column(db.Integer, db.ForeignKey('ns_branches.id'), nullable=False, index=True)  # FK index (DB-3)
    subbranch_id = db.Column(db.Integer, db.ForeignKey('ns_subbranches.id'), nullable=True, index=True)  # FK index (DB-3); Optional - can be null if directly under branch

    # Relationships
    # Note: branch relationship is defined above with backref
    # Note: subbranch relationship is defined above with backref

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.created_at is None:
            self.created_at = utcnow()
        if self.updated_at is None:
            self.updated_at = utcnow()

    @property
    def parent_entity(self):
        """Returns the immediate parent entity (either subbranch or branch)."""
        if self.subbranch_id:
            return self.subbranch
        return self.branch

    @property
    def hierarchy_path(self):
        """Returns a string representation of the full hierarchy path."""
        path_parts = []

        if self.country:
            path_parts.append(self.country.name)

        if self.branch:
            path_parts.append(self.branch.name)

        if self.subbranch:
            path_parts.append(self.subbranch.name)

        path_parts.append(self.name)

        return " > ".join(path_parts)

    @property
    def country(self):
        """Returns the country this local unit belongs to."""
        return self.branch.country if self.branch else None

    def __repr__(self):
        parent_info = f"SubBranch: {self.subbranch.name}" if self.subbranch else f"Branch: {self.branch.name}"
        return f'<NSLocalUnit {self.name} ({parent_info})>'


class SecretariatDivision(db.Model):
    """Represents a division in the IFRC Secretariat."""
    __tablename__ = 'secretariat_divisions'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True, unique=True)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Relationships
    departments = db.relationship('SecretariatDepartment', backref='division', lazy='dynamic', cascade="all, delete-orphan")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.created_at is None:
            self.created_at = utcnow()
        if self.updated_at is None:
            self.updated_at = utcnow()

    def __repr__(self):
        return f'<SecretariatDivision {self.name}>'

    @validates('code')
    def _normalize_code(self, key, value):
        # Convert blank or whitespace-only codes to NULL to avoid unique conflicts on empty strings
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class SecretariatRegionalOffice(db.Model):
    """Represents a Secretariat Regional Office (parent of Cluster Offices)."""
    __tablename__ = 'secretariat_regional_offices'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    short_name = db.Column(db.String(100), nullable=True)
    code = db.Column(db.String(50), nullable=True, unique=True)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)
    short_name_translations = db.Column(JSONB, nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Relationships
    cluster_offices = db.relationship('SecretariatClusterOffice', backref='regional_office', lazy='dynamic', cascade="all, delete-orphan")
    countries = db.relationship('Country', back_populates='secretariat_regional_office')

    def __repr__(self):
        return f'<SecretariatRegionalOffice {self.name}>'

    def get_name_translation(self, language: str) -> str:
        if self.name_translations and language in self.name_translations:
            value = self.name_translations[language]
            if value and isinstance(value, str) and value.strip():
                return value.strip()
        return self.name

    def get_short_name_translation(self, language: str) -> str:
        if self.short_name_translations and language in self.short_name_translations:
            value = self.short_name_translations[language]
            if value and isinstance(value, str) and value.strip():
                return value.strip()
        if self.short_name and str(self.short_name).strip():
            return str(self.short_name).strip()
        return self.get_name_translation(language)

    @validates('code')
    def _normalize_code(self, key, value):
        # Convert blank or whitespace-only codes to NULL to avoid unique conflicts on empty strings
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class SecretariatClusterOffice(db.Model):
    """Represents a Secretariat Cluster Office under a Regional Office."""
    __tablename__ = 'secretariat_cluster_offices'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True, unique=True)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Foreign Key
    regional_office_id = db.Column(db.Integer, db.ForeignKey('secretariat_regional_offices.id'), nullable=False)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f'<SecretariatClusterOffice {self.name} (Region ID: {self.regional_office_id})>'

    @validates('code')
    def _normalize_code(self, key, value):
        # Convert blank or whitespace-only codes to NULL to avoid unique conflicts on empty strings
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class SecretariatDepartment(db.Model):
    """Represents a department within a Secretariat division."""
    __tablename__ = 'secretariat_departments'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    code = db.Column(db.String(50), nullable=True)
    description = db.Column(db.Text, nullable=True)
    name_translations = db.Column(JSONB, nullable=True)

    # Status and metadata
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    display_order = db.Column(db.Integer, default=0, nullable=True)

    # Timestamps
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    # Foreign key
    division_id = db.Column(db.Integer, db.ForeignKey('secretariat_divisions.id'), nullable=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.created_at is None:
            self.created_at = utcnow()
        if self.updated_at is None:
            self.updated_at = utcnow()

    def __repr__(self):
        division_name = self.division.name if self.division else 'N/A'
        return f'<SecretariatDepartment {self.name} (Division: {division_name})>'
