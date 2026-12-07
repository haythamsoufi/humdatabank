"""
API Key Management Models

Enhanced API key management system supporting per-client keys,
rotation, usage tracking, and revocation.
"""

from datetime import datetime, timedelta
from app import db
import secrets
import hashlib
from flask import current_app
from sqlalchemy import Index, UniqueConstraint, update, text
from sqlalchemy.orm import sessionmaker
from typing import Any, Dict, List, Optional, Tuple
from app.utils.common.datetime_helpers import utcnow, ensure_utc
from app.services.security.api_key_permissions import (
    DATA_READ,
    KeyPermissions,
    parse_key_permissions,
)

# ``APIKey.permissions`` is a schema-v2 capability document; see
# ``app.services.security.api_key_permissions`` for the vocabulary and the parser.
# The constants below describe the *data-access mode* derived from it and are kept
# for callers that only need a coarse answer.
API_KEY_DATA_READ_ALL = 'read_all'
API_KEY_DATA_READ_SCOPED = 'read_scoped'
API_KEY_DATA_NONE = 'none'


def resolve_api_key_data_access(permissions: Any) -> Tuple[str, Optional[Dict[str, List[int]]]]:
    """
    Coarse data-access mode for ``APIKey.permissions``.

    Returns ``(access_mode, scope)`` where ``access_mode`` is ``read_all``,
    ``read_scoped`` or ``none``. Fails closed: NULL, malformed or unknown
    documents resolve to ``none``. Route authorization does not use this helper;
    it goes through ``parse_key_permissions`` and the declared route capability.
    """
    parsed = parse_key_permissions(permissions)
    if not parsed.has(DATA_READ):
        return API_KEY_DATA_NONE, None
    if parsed.data_scope is None:
        return API_KEY_DATA_READ_ALL, None
    return API_KEY_DATA_READ_SCOPED, dict(parsed.data_scope)


class APIKey(db.Model):
    """
    Per-client API key management.

    Status lifecycle (derived via ``status`` property):
      active   — is_active and not revoked/expired
      disabled — is_active=False, is_revoked=False (admin pause; re-enable possible)
      revoked  — is_revoked=True (permanent; is_active also False)
      expired  — expires_at in the past
    """
    __tablename__ = 'api_keys'

    id = db.Column(db.Integer, primary_key=True)

    # Public identifier (shown to admins; independent of the secret key material)
    key_id = db.Column(db.String(32), unique=True, nullable=False, index=True)

    # Key hash (stored securely, never returned)
    key_hash = db.Column(db.String(128), nullable=False, unique=True, index=True)

    # Key prefix (first 8 chars of secret — for human identification in lists)
    key_prefix = db.Column(db.String(8), nullable=False, index=True)

    # Owner information
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=True)  # Optional: user-specific keys
    client_name = db.Column(db.String(255), nullable=False)  # Human-readable client name
    client_description = db.Column(db.Text, nullable=True)

    # Permissions and scope
    # Schema-v2 capability document (see app.services.security.api_key_permissions).
    # NULL grants nothing: access is always an explicit choice.
    permissions = db.Column(db.JSON, nullable=True)
    rate_limit_per_minute = db.Column(db.Integer, default=60, nullable=False)

    # Status flags (see ``status`` property for the canonical label)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    is_revoked = db.Column(db.Boolean, default=False, nullable=False, index=True)

    # Dates
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    expires_at = db.Column(db.DateTime, nullable=True, index=True)
    last_used_at = db.Column(db.DateTime, nullable=True, index=True)
    revoked_at = db.Column(db.DateTime, nullable=True)

    # Metadata
    created_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    revoked_by_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    revocation_reason = db.Column(db.Text, nullable=True)

    # Relationships
    user = db.relationship('User', foreign_keys=[user_id], backref='api_keys')
    created_by = db.relationship('User', foreign_keys=[created_by_user_id])
    revoked_by = db.relationship('User', foreign_keys=[revoked_by_user_id])
    usage_logs = db.relationship('APIKeyUsage', backref='api_key', lazy='dynamic', cascade='all, delete-orphan', passive_deletes=True)

    __table_args__ = (
        Index('ix_api_key_user_active', 'user_id', 'is_active'),
        Index('ix_api_key_prefix_active', 'key_prefix', 'is_active'),
        Index('ix_api_key_expires', 'expires_at'),
    )

    @staticmethod
    def generate_key() -> tuple[str, str, str, str]:
        """
        Generate a new API key.

        Returns:
            tuple: (full_key, key_id, key_hash, key_prefix)
        """
        return APIKey.material_from_secret(secrets.token_urlsafe(48))

    @staticmethod
    def material_from_secret(secret: str) -> tuple[str, str, str, str]:
        """Hash a known plaintext secret so it can be stored like a generated key.

        Used to restore a client after a database reset without changing the
        compiled or configured secret. ``key_id`` is always newly generated.

        Returns:
            tuple: (full_key, key_id, key_hash, key_prefix)
        """
        full_key = (secret or "").strip()
        if not full_key:
            raise ValueError("Secret is empty")
        key_id = secrets.token_hex(16)
        key_prefix = full_key[:8]
        key_hash = APIKey.hash_key(full_key)
        return full_key, key_id, key_hash, key_prefix

    @staticmethod
    def _fingerprint_api_token(api_token: str) -> str:
        """Lookup fingerprint for a high-entropy API token (not a password hash).

        Tokens are 384-bit ``token_urlsafe`` values. A fast digest is correct here:
        a password KDF would add latency on every authenticated request with no
        brute-force benefit. CodeQL ``py/weak-sensitive-data-hashing`` is a false
        positive for this use case (see codeql-config query-filters).
        """
        digest = hashlib.new("sha256")
        digest.update(api_token.encode("utf-8"))
        return digest.hexdigest()

    @staticmethod
    def hash_key(api_token: str) -> str:
        """Fingerprint an API token for storage/comparison."""
        return APIKey._fingerprint_api_token(api_token)

    def verify_key(self, provided_token: str) -> bool:
        """
        Verify if the provided token matches this API key.

        Uses constant-time comparison to prevent timing attacks.
        """
        import hmac
        provided_hash = self.hash_key(provided_token)
        return hmac.compare_digest(self.key_hash, provided_hash)

    @property
    def status(self) -> str:
        """Canonical lifecycle label: active, disabled, revoked, or expired."""
        if self.is_revoked:
            return 'revoked'
        expires_at = ensure_utc(self.expires_at) if self.expires_at else None
        if expires_at and expires_at < utcnow():
            return 'expired'
        if not self.is_active:
            return 'disabled'
        return 'active'

    def is_valid(self) -> bool:
        """Check if key is valid (active, not revoked, not expired)."""
        return self.status == 'active'

    @property
    def parsed_permissions(self) -> KeyPermissions:
        """Interpreted ``permissions`` document (fails closed)."""
        return parse_key_permissions(self.permissions)

    def disable(self, reason: Optional[str] = None):
        """Pause the key without revoking it (can be re-enabled)."""
        self.is_active = False
        self.is_revoked = False
        if reason:
            self.revocation_reason = reason

    def enable(self):
        """Re-enable a disabled (non-revoked) key."""
        if self.is_revoked:
            raise ValueError('Cannot enable a revoked API key')
        self.is_active = True

    def revoke(self, reason: Optional[str] = None, revoked_by_user_id: Optional[int] = None):
        """Revoke this API key."""
        self.is_revoked = True
        self.is_active = False
        self.revoked_at = utcnow()
        self.revocation_reason = reason
        if revoked_by_user_id is not None:
            self.revoked_by_user_id = revoked_by_user_id

    @classmethod
    def touch_last_used(cls, api_key_id: int, *, min_interval_seconds: Optional[int] = None) -> None:
        """
        Best-effort ``last_used_at`` update in an isolated session.

        Uses a throttled UPDATE so high-volume clients (e.g. Power Query) do not
        block request auth on row-lock contention in the main transaction.
        """
        if api_key_id is None:
            return

        if min_interval_seconds is None:
            min_interval_seconds = int(
                current_app.config.get("API_KEY_LAST_USED_MIN_INTERVAL_SECONDS") or 60
            )

        now = utcnow()
        cutoff = now - timedelta(seconds=max(min_interval_seconds, 0))
        lock_timeout_ms = int(current_app.config.get("API_KEY_LAST_USED_LOCK_TIMEOUT_MS") or 500)
        temp_db = sessionmaker(bind=db.engine)()
        try:
            if lock_timeout_ms > 0:
                temp_db.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout_ms}ms'"))
            result = temp_db.execute(
                update(cls)
                .where(cls.id == api_key_id)
                .where((cls.last_used_at.is_(None)) | (cls.last_used_at < cutoff))
                .values(last_used_at=now)
            )
            if result.rowcount:
                temp_db.commit()
        except Exception:
            temp_db.rollback()
            raise
        finally:
            temp_db.close()

    def update_last_used(self):
        """Update last used timestamp (flush only; caller owns the transaction)."""
        self.last_used_at = utcnow()
        db.session.flush()

    def __repr__(self):
        return f'<APIKey {self.key_id[:8]}... ({self.client_name})>'


class APIKeyUsage(db.Model):
    """
    Per-key audit trail for DB-managed API keys.

    Written alongside rows in ``api_usage`` when a request authenticates with
    a database key. Use ``APIUsage`` for aggregate endpoint analytics;
    use ``APIKeyUsage`` for per-client drill-down in API Key Management.
    """
    __tablename__ = 'api_key_usage'

    id = db.Column(db.Integer, primary_key=True)
    api_key_id = db.Column(db.Integer, db.ForeignKey('api_keys.id', ondelete='CASCADE'), nullable=False, index=True)

    # Request details
    endpoint = db.Column(db.String(255), nullable=False, index=True)
    method = db.Column(db.String(10), nullable=False)
    ip_address = db.Column(db.String(45), nullable=False, index=True)
    user_agent = db.Column(db.String(500), nullable=True)

    # Response details
    status_code = db.Column(db.Integer, nullable=False)
    response_time_ms = db.Column(db.Float, nullable=False)

    # Timestamp
    # NOTE: Do not set index=True here; we define the named index explicitly in
    # __table_args__ to avoid duplicate CREATE INDEX attempts.
    timestamp = db.Column(db.DateTime, nullable=False, default=utcnow)

    # Optional request metadata
    request_data = db.Column(db.JSON, nullable=True)

    __table_args__ = (
        Index('ix_api_key_usage_timestamp', 'timestamp'),
        Index('ix_api_key_usage_key_timestamp', 'api_key_id', 'timestamp'),
    )

    def __repr__(self):
        return f'<APIKeyUsage {self.api_key_id} - {self.endpoint} at {self.timestamp}>'
