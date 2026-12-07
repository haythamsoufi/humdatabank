"""IFRC GO ``PublicSiteAppeals`` proxy for the mobile app (F11 / API-18).

The Flutter app used to call IFRC GO directly with credentials baked into the client. The
Backoffice now fetches the list server-side and the app calls
``GET /api/mobile/v1/data/unified-planning-documents``.

Design:

* The upstream address is a constant. Only the validated numeric ``AppealsTypeId`` list is
  put in the URL, so a caller cannot steer the request to another host or path. Redirects are
  never followed, and the host is re-checked before every request.
* Credentials come from the existing ``IFRC_API_USER`` / ``IFRC_API_PASSWORD`` config keys.
* Timeouts, and a hard cap on the body that is read (streamed, so an oversize response is
  dropped without being buffered).
* A small bounded in-process cache (a few minutes fresh; an older copy is served if IFRC is
  down). Distinct cache keys are limited to subsets of the known type ids.
* Hidden rows are dropped here, so unpublished documents are never exposed on a public route.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from flask import current_app

from app.utils.common.constants import APPEALS_TYPE_DISPLAY_NAMES, APPEALS_TYPE_IDS, APPEALS_TYPE_LEGACY_MAPPING

logger = logging.getLogger(__name__)

IFRC_APPEALS_URL = "https://go-api.ifrc.org/Api/PublicSiteAppeals"
IFRC_APPEALS_HOST = "go-api.ifrc.org"

MAX_TYPE_TOKENS = 10          # entries accepted in ``typeLabels`` (after splitting on commas)
MAX_TYPE_TOKEN_LENGTH = 40    # characters per entry
MAX_TYPE_PARAM_TOTAL = 400    # characters across all ``typeLabels`` values
MAX_RESPONSE_BYTES = 25 * 1024 * 1024
REQUEST_TIMEOUT = (5, 25)     # connect, read (seconds)
CACHE_TTL_SECONDS = 300
STALE_TTL_SECONDS = 3600
CACHE_MAX_ENTRIES = 8

_CACHE: "OrderedDict[Tuple[int, ...], Tuple[float, List[dict]]]" = OrderedDict()
_CACHE_LOCK = threading.Lock()


class AppealsProxyError(Exception):
    """A failure that maps to a mobile error response (``public_message`` is safe to show)."""

    def __init__(self, public_message: str, status: int = 502, code: str = "UPSTREAM_ERROR"):
        super().__init__(public_message)
        self.public_message = public_message
        self.status = status
        self.code = code


def _label_index() -> Dict[str, int]:
    """Lower-cased label / alias -> type id, for the known unified-planning types."""
    index: Dict[str, int] = {}
    for mapping in (APPEALS_TYPE_DISPLAY_NAMES, APPEALS_TYPE_LEGACY_MAPPING):
        for type_id, label in mapping.items():
            index[str(label).strip().lower()] = int(type_id)
    return index


def parse_type_ids(raw_values: Iterable[str]) -> Tuple[int, ...]:
    """Validate the ``typeLabels`` query values and return a sorted tuple of type ids.

    Accepts a repeated parameter (``typeLabels=1851&typeLabels=10009``) and/or comma-separated
    values; each entry is a numeric id or a known label (``Plan``, ``Mid-Year Report``, ``MYR``,
    ``Annual Report``, ``AR``). Only the known unified-planning types are allowed. No value (or
    only blanks) selects all of them. Raises ``AppealsProxyError`` (400) on anything else.
    """
    values = [v for v in (raw_values or []) if isinstance(v, str)]
    if sum(len(v) for v in values) > MAX_TYPE_PARAM_TOTAL:
        raise AppealsProxyError("typeLabels is too long.", 400, "VALIDATION_ERROR")
    tokens = [t.strip() for v in values for t in v.split(",") if t.strip()]
    if not tokens:
        return tuple(sorted(APPEALS_TYPE_IDS))
    if len(tokens) > MAX_TYPE_TOKENS:
        raise AppealsProxyError(f"typeLabels accepts at most {MAX_TYPE_TOKENS} entries.", 400, "VALIDATION_ERROR")

    labels = _label_index()
    ids = set()
    for token in tokens:
        if len(token) > MAX_TYPE_TOKEN_LENGTH:
            raise AppealsProxyError("typeLabels contains an entry that is too long.", 400, "VALIDATION_ERROR")
        if token.isascii() and token.isdigit():
            type_id = int(token)
        else:
            type_id = labels.get(token.lower())
        if type_id is None or type_id not in APPEALS_TYPE_IDS:
            raise AppealsProxyError("typeLabels contains an unknown document type.", 400, "VALIDATION_ERROR")
        ids.add(type_id)
    return tuple(sorted(ids))


def _build_url(type_ids: Tuple[int, ...]) -> str:
    url = f"{IFRC_APPEALS_URL}?AppealsTypeId={','.join(str(i) for i in type_ids)}"
    parts = urlsplit(url)
    # Defence in depth: the URL is built from constants and validated ints only.
    if parts.scheme != "https" or parts.hostname != IFRC_APPEALS_HOST or parts.port not in (None, 443):
        raise AppealsProxyError("Document source is not available.", 502, "UPSTREAM_ERROR")
    return url


def _basic_auth():
    from requests.auth import HTTPBasicAuth

    user = (current_app.config.get("IFRC_API_USER") or "").strip()
    password = (current_app.config.get("IFRC_API_PASSWORD") or "").strip()
    if not (user and password):
        return None
    return HTTPBasicAuth(user, password)


def _download(url: str, auth) -> Any:
    """GET ``url`` (already validated) and return the parsed JSON, bounded in time and size."""
    import json

    import requests

    try:
        response = requests.get(
            url,
            auth=auth,
            headers={"Accept": "application/json", "User-Agent": "hum-databank/1.0"},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
    except requests.exceptions.RequestException as exc:
        logger.warning("IFRC appeals request failed: %s", exc.__class__.__name__)
        raise AppealsProxyError("Document source is temporarily unavailable.", 502, "UPSTREAM_ERROR") from exc
    try:
        if response.status_code in (401, 403):
            # A credentials problem is ours to fix; the app only sees a generic upstream error.
            logger.error("IFRC appeals API rejected the configured credentials (HTTP %s)", response.status_code)
            raise AppealsProxyError("Document source is temporarily unavailable.", 502, "UPSTREAM_ERROR")
        if response.status_code != 200:
            logger.warning("IFRC appeals API answered HTTP %s", response.status_code)
            raise AppealsProxyError("Document source is temporarily unavailable.", 502, "UPSTREAM_ERROR")
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
            raise AppealsProxyError("Document source returned too much data.", 502, "UPSTREAM_ERROR")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise AppealsProxyError("Document source returned too much data.", 502, "UPSTREAM_ERROR")
        try:
            return json.loads(bytes(body))
        except ValueError as exc:
            raise AppealsProxyError("Document source returned an invalid response.", 502, "UPSTREAM_ERROR") from exc
    except requests.exceptions.RequestException as exc:
        logger.warning("IFRC appeals download failed: %s", exc.__class__.__name__)
        raise AppealsProxyError("Document source is temporarily unavailable.", 502, "UPSTREAM_ERROR") from exc
    finally:
        response.close()


def _visible_rows(payload: Any) -> List[dict]:
    if not isinstance(payload, list):
        raise AppealsProxyError("Document source returned an invalid response.", 502, "UPSTREAM_ERROR")
    return [row for row in payload if isinstance(row, dict) and not row.get("Hidden")]


def _cache_get(key: Tuple[int, ...], max_age: float, now: float) -> Optional[List[dict]]:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        stored_at, rows = entry
        if now - stored_at > max_age:
            return None
        _CACHE.move_to_end(key)
        return rows


def _cache_put(key: Tuple[int, ...], rows: List[dict], now: float) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (now, rows)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX_ENTRIES:
            _CACHE.popitem(last=False)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def fetch_appeal_documents(type_ids: Tuple[int, ...]) -> List[dict]:
    """Return the visible IFRC appeal rows for ``type_ids`` (cached; stale copy if IFRC is down)."""
    now = time.monotonic()
    fresh = _cache_get(type_ids, CACHE_TTL_SECONDS, now)
    if fresh is not None:
        return fresh

    auth = _basic_auth()
    if auth is None:
        logger.error("IFRC_API_USER / IFRC_API_PASSWORD are not configured; unified planning documents unavailable")
        raise AppealsProxyError("Document source is not available.", 503, "SERVICE_UNAVAILABLE")
    try:
        rows = _visible_rows(_download(_build_url(type_ids), auth))
    except AppealsProxyError:
        stale = _cache_get(type_ids, STALE_TTL_SECONDS, now)
        if stale is not None:
            logger.warning("Serving a stale unified planning document list (IFRC unavailable)")
            return stale
        raise
    _cache_put(type_ids, rows, now)
    return rows
