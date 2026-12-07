"""TTL caches for OIDC discovery metadata and JWKS (Azure B2C login).

Before this, every login and every callback fetched the discovery document and the JWKS
synchronously (up to four sequential 10 s calls per sign-in). Now:

* discovery metadata is cached for ``METADATA_TTL_SECONDS`` and must contain the keys the
  login flow dereferences (``OidcMetadataError`` otherwise, instead of a later ``None`` URL);
* JWKS are cached for ``JWKS_TTL_SECONDS`` and refetched when a token names an unknown ``kid``
  (key rotation), at most once per ``JWKS_MIN_REFETCH_SECONDS`` so forged ``kid`` values cannot
  turn the endpoint into an amplifier;
* if a refresh fails, the previous copy is served for up to ``STALE_MAX_SECONDS`` so an IdP
  blip does not block sign-in (a warning is logged).

Caches are per process; they hold public data only.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

import requests
from jwt.algorithms import RSAAlgorithm

logger = logging.getLogger(__name__)

METADATA_TTL_SECONDS = 3600
JWKS_TTL_SECONDS = 3600
JWKS_MIN_REFETCH_SECONDS = 60
STALE_MAX_SECONDS = 24 * 3600
FETCH_TIMEOUT_SECONDS = 10

# Keys the login/callback flow dereferences. ``end_session_endpoint`` is optional (logout only).
REQUIRED_METADATA_KEYS = ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri")
_HTTPS_METADATA_KEYS = ("authorization_endpoint", "token_endpoint", "jwks_uri")


class OidcMetadataError(RuntimeError):
    """Discovery metadata or JWKS could not be obtained or is unusable."""


_lock = threading.Lock()
_metadata_cache: Dict[str, Tuple[float, dict]] = {}
# jwks_uri -> (fetched_at, keys)
_jwks_cache: Dict[str, Tuple[float, list]] = {}


def _now() -> float:
    return time.monotonic()


def reset_oidc_caches() -> None:
    """Drop every cached document (tests / config changes)."""
    with _lock:
        _metadata_cache.clear()
        _jwks_cache.clear()


def _fetch_json(url: str) -> dict:
    response = requests.get(url, timeout=FETCH_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise OidcMetadataError("OIDC document is not a JSON object")
    return data


def validate_metadata(meta: Any) -> dict:
    """Return ``meta`` when it has every required key (https endpoints); else raise."""
    if not isinstance(meta, dict):
        raise OidcMetadataError("OIDC metadata is not a JSON object")
    missing = [
        key for key in REQUIRED_METADATA_KEYS
        if not isinstance(meta.get(key), str) or not meta[key].strip()
    ]
    if missing:
        raise OidcMetadataError("OIDC metadata is missing required keys: " + ", ".join(missing))
    insecure = [key for key in _HTTPS_METADATA_KEYS if not meta[key].lower().startswith("https://")]
    if insecure:
        raise OidcMetadataError("OIDC metadata has non-https endpoints: " + ", ".join(insecure))
    return meta


def get_oidc_metadata(metadata_url: str, *, ttl: int = METADATA_TTL_SECONDS) -> dict:
    """Cached, validated discovery document for ``metadata_url``."""
    now = _now()
    with _lock:
        entry = _metadata_cache.get(metadata_url)
    if entry and now - entry[0] < ttl:
        return entry[1]
    try:
        meta = validate_metadata(_fetch_json(metadata_url))
    except Exception as exc:
        if entry and now - entry[0] < STALE_MAX_SECONDS:
            logger.warning("OIDC metadata refresh failed (%s); serving cached copy", type(exc).__name__)
            return entry[1]
        raise
    with _lock:
        _metadata_cache[metadata_url] = (now, meta)
    return meta


def _load_jwks(jwks_uri: str) -> list:
    keys = _fetch_json(jwks_uri).get("keys")
    if not isinstance(keys, list):
        raise OidcMetadataError("JWKS document has no 'keys' list")
    now = _now()
    with _lock:
        _jwks_cache[jwks_uri] = (now, keys)
    return keys


def _find_jwk(keys: list, kid: str) -> Optional[dict]:
    for jwk in keys:
        if isinstance(jwk, dict) and jwk.get("kid") == kid and jwk.get("kty") == "RSA":
            return jwk
    return None


def get_signing_key(jwks_uri: str, kid: str, *, ttl: int = JWKS_TTL_SECONDS):
    """RSA public key for ``kid`` or ``None`` when the IdP does not publish it.

    Raises ``OidcMetadataError`` when the JWKS cannot be fetched and no cached copy exists.
    """
    if not jwks_uri or not kid:
        return None
    now = _now()
    with _lock:
        entry = _jwks_cache.get(jwks_uri)
    keys = entry[1] if entry else None
    fetched_at = entry[0] if entry else None

    if keys is None or now - fetched_at >= ttl:
        try:
            keys = _load_jwks(jwks_uri)
            fetched_at = now
        except Exception as exc:
            if keys is None or now - fetched_at >= STALE_MAX_SECONDS:
                raise
            logger.warning("JWKS refresh failed (%s); using cached keys", type(exc).__name__)

    jwk = _find_jwk(keys, kid)
    if jwk is None and fetched_at is not None and now - fetched_at >= JWKS_MIN_REFETCH_SECONDS:
        # Unknown kid on a copy older than the throttle: the IdP may have rotated keys.
        try:
            keys = _load_jwks(jwks_uri)
            jwk = _find_jwk(keys, kid)
        except Exception as exc:
            logger.warning("JWKS refetch for unknown kid failed (%s)", type(exc).__name__)
    if jwk is None:
        return None
    return RSAAlgorithm.from_jwk(json.dumps(jwk))
