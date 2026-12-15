"""
Persistent appeals catalogue cache for the Emergency Operations plugin.

Stores the full IFRC GO API response via ``storage_service`` (filesystem
``UPLOAD_FOLDER`` or Azure Blob) so the snapshot survives container redeploys
when the upload provider is durable — unlike the old in-plugin ``data/`` path.

All country / date / type filtering continues to happen server-side at query
time; this module only stores and retrieves the raw catalogue.

Admins can:
  • Trigger a manual refresh from the settings page
  • Configure a schedule (off / daily / weekly / monthly)

On each request the module checks whether a scheduled refresh is overdue and,
if so, fires one in a background thread so the current request is never blocked.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _clock_label(dt: Optional[datetime]) -> str:
    """Clock time in the browsing user's zone. Falls back to UTC wall time."""
    if dt is None:
        return ""
    try:
        from app.utils.common.datetime_helpers import format_for_viewer

        return format_for_viewer(dt, "datetimeShort")
    except Exception:
        aware = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return aware.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")

# ── Process-level memory cache ─────────────────────────────────────────────────
# Avoids re-downloading and re-parsing the JSON on every Flask-cache miss.
# Fingerprint is (byte_size, fetched_at) so a refresh from another worker that
# changes size or timestamp invalidates this process's copy.

_mem_data: Optional[Dict[str, Any]] = None
_mem_fingerprint: Optional[Tuple[int, str]] = None
_mem_lock = threading.Lock()

# ── Constants ──────────────────────────────────────────────────────────────────

STORAGE_CATEGORY = 'emergency_operations'
CACHE_REL_PATH = 'appeals_cache.json'
# Pre-storage location (plugin package). Migrated once into storage_service.
_LEGACY_CACHE_FILE = Path(__file__).parent / 'data' / CACHE_REL_PATH

SCHEDULE_INTERVALS: Dict[str, Optional[timedelta]] = {
    'off':     None,
    'daily':   timedelta(days=1),
    'weekly':  timedelta(days=7),
    'monthly': timedelta(days=30),
}

# ── Thread safety ──────────────────────────────────────────────────────────────

_refresh_lock = threading.Lock()
_refresh_in_progress = False


# ── Helper ─────────────────────────────────────────────────────────────────────

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(s: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception as e:
        logger.debug("ISO date parse failed: %s", e)
        return None


def _invalidate_mem_cache() -> None:
    global _mem_data, _mem_fingerprint
    with _mem_lock:
        _mem_data = None
        _mem_fingerprint = None


def _set_mem_cache(data: Dict[str, Any], fingerprint: Tuple[int, str]) -> None:
    global _mem_data, _mem_fingerprint
    with _mem_lock:
        _mem_data = data
        _mem_fingerprint = fingerprint


# ── Core class ─────────────────────────────────────────────────────────────────

class EmergencyOperationsDataStore:
    """
    Manages a persistent JSON cache of the IFRC GO appeals API response.

    Cache file schema
    -----------------
    {
        "fetched_at":   "<ISO-8601 UTC>",
        "record_count": <int>,
        "query_params": { ... },   // params used for the fetch (for auditing)
        "results":      [ ... ]    // raw GO API results array, unfiltered
    }

    Bytes live under storage category ``emergency_operations`` / ``appeals_cache.json``.
    """

    def __init__(
        self,
        category: str = STORAGE_CATEGORY,
        rel_path: str = CACHE_REL_PATH,
    ):
        self.category = category
        self.rel_path = rel_path

    # ── Load / Save ────────────────────────────────────────────────────────────

    def _migrate_legacy_if_needed(self) -> None:
        """Copy the old plugin-local cache into storage once, if present."""
        from app.services.platform import storage_service

        try:
            if storage_service.exists(self.category, self.rel_path):
                return
            if not _LEGACY_CACHE_FILE.is_file():
                return
            raw = _LEGACY_CACHE_FILE.read_bytes()
            if not raw:
                return
            storage_service.upload(self.category, self.rel_path, raw)
            logger.info(
                '[EmOps DataStore] Migrated legacy cache (%s bytes) → storage %s/%s',
                len(raw),
                self.category,
                self.rel_path,
            )
        except Exception as e:
            logger.warning('[EmOps DataStore] Legacy cache migration skipped: %s', e)

    def load(self) -> Optional[Dict[str, Any]]:
        """Load cached data from storage. Returns None if absent or corrupt."""
        from app.services.platform import storage_service

        try:
            self._migrate_legacy_if_needed()
            if not storage_service.exists(self.category, self.rel_path):
                return None
            raw = storage_service.download(self.category, self.rel_path)
            data = json.loads(raw.decode('utf-8'))
            if not isinstance(data, dict) or 'results' not in data:
                logger.warning('[EmOps DataStore] Cache file has unexpected structure; ignoring')
                return None
            return data
        except Exception as e:
            logger.warning("[EmOps DataStore] Failed to load cache: %s", e)
            return None

    def load_cached(self) -> Optional[Dict[str, Any]]:
        """Like load() but served from the process memory cache when unchanged."""
        from app.services.platform import storage_service

        try:
            self._migrate_legacy_if_needed()
            if not storage_service.exists(self.category, self.rel_path):
                _invalidate_mem_cache()
                return None
            size = storage_service.get_size(self.category, self.rel_path)
        except Exception as e:
            logger.warning('[EmOps DataStore] Cache probe failed: %s', e)
            return None

        with _mem_lock:
            if (
                _mem_data is not None
                and _mem_fingerprint is not None
                and _mem_fingerprint[0] == size
            ):
                return _mem_data

        data = self.load()
        if data is not None:
            _set_mem_cache(data, (size, str(data.get('fetched_at') or '')))
        return data

    def save(self, results: List[Dict], query_params: Dict, source: Optional[str] = None) -> bool:
        """Serialize results and upload to storage_service."""
        from app.services.platform import storage_service

        try:
            payload = {
                'fetched_at':   _utcnow().isoformat(),
                'record_count': len(results),
                'query_params': query_params,
                'source':       source,
                'results':      results,
            }
            raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            storage_service.upload(self.category, self.rel_path, raw)
            _set_mem_cache(payload, (len(raw), payload['fetched_at']))
            logger.info(
                '[EmOps DataStore] Saved %s records → storage %s/%s (%s bytes)',
                len(results),
                self.category,
                self.rel_path,
                len(raw),
            )
            return True
        except Exception as e:
            logger.error("[EmOps DataStore] Failed to save cache: %s", e)
            return False

    # ── Status ─────────────────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        """Return a status dict suitable for the settings page API."""
        data = self.load_cached()
        if data is None:
            return {
                'exists':            False,
                'fetched_at':        None,
                'fetched_at_display': 'Never',
                'age_display':        '—',
                'record_count':       0,
                'age_days':           None,
                'is_stale':           True,
            }

        fetched_at_str = data.get('fetched_at', '')
        fetched_at = _parse_iso(fetched_at_str)
        age_days: Optional[int] = None
        age_display = 'Unknown'

        if fetched_at:
            age = _utcnow() - fetched_at
            age_days = age.days
            total_sec = int(age.total_seconds())
            if age_days == 0:
                if total_sec < 60:
                    age_display = 'Just now'
                elif total_sec < 3600:
                    age_display = f'{total_sec // 60}m ago'
                else:
                    hours = total_sec // 3600
                    age_display = f'{hours}h ago'
            elif age_days == 1:
                age_display = 'Yesterday'
            else:
                age_display = f'{age_days} days ago'

        return {
            'exists':             True,
            'fetched_at':         fetched_at_str,
            'fetched_at_display': _clock_label(fetched_at) if fetched_at else fetched_at_str,
            'age_display':        age_display,
            'record_count':       data.get('record_count', len(data.get('results', []))),
            'age_days':           age_days,
            'is_stale':           age_days is None or age_days > 30,
        }

    # ── Schedule ───────────────────────────────────────────────────────────────

    def is_refresh_due(self, schedule: str, fetched_at_iso: Optional[str]) -> bool:
        """
        Return True when a background auto-refresh should be triggered.

        schedule: one of 'off', 'daily', 'weekly', 'monthly'
        fetched_at_iso: ISO timestamp from the cache file's 'fetched_at' key
        """
        interval = SCHEDULE_INTERVALS.get(schedule)
        if not interval:
            return False
        if not fetched_at_iso:
            return True
        dt = _parse_iso(fetched_at_iso)
        if dt is None:
            return True
        return (_utcnow() - dt) >= interval

    def next_scheduled_refresh(self, schedule: str, fetched_at_iso: Optional[str]) -> Optional[str]:
        """When the next refresh is due, as an ISO-8601 UTC instant, or None if off."""
        interval = SCHEDULE_INTERVALS.get(schedule)
        if not interval or not fetched_at_iso:
            return None
        dt = _parse_iso(fetched_at_iso)
        if dt is None:
            return None
        return (dt + interval).isoformat()

    # ── Refresh ────────────────────────────────────────────────────────────────

    def refresh_from_api(self, api_url: str, query_params: Dict, timeout: int = 15) -> Dict[str, Any]:
        """
        Fetch a fresh copy from the GO API and save it to storage.
        Returns {'success': bool, 'record_count': int, 'error': str|None}.
        """
        import requests as req

        def _fmt(exc: Exception) -> str:
            if isinstance(exc, req.exceptions.HTTPError):
                if exc.response is not None:
                    c = exc.response.status_code
                    if c == 404:
                        return 'API endpoint not found (404). Check the GO API base URL in plugin settings.'
                    if c >= 500:
                        return f'API server error ({c}). Please try again later.'
                return 'API request failed. Check the GO API base URL in plugin settings.'
            if isinstance(exc, req.exceptions.Timeout):
                return 'Request timed out. The API may be slow or unreachable.'
            if isinstance(exc, req.exceptions.ConnectionError):
                return 'Could not connect to the API. Check the URL and network.'
            return str(exc) if exc else 'Unknown API error'

        try:
            logger.info("[EmOps DataStore] Fetching appeals: %s  params=%s", api_url, query_params)
            if 'appealgroupchild' in (api_url or ''):
                from .appeal_group import CACHE_SOURCE, fetch_appeal_group_records
                results = fetch_appeal_group_records(api_url, timeout=timeout)
                ok = self.save(results, query_params, source=CACHE_SOURCE)
            else:
                r = req.get(api_url, params=query_params, timeout=timeout)
                r.raise_for_status()
                data = r.json()
                results = data.get('results', [])
                ok = self.save(results, query_params)
            if ok:
                return {'success': True,  'record_count': len(results), 'error': None}
            return {'success': False, 'record_count': 0, 'error': 'Failed to write cache file'}
        except Exception as e:
            logger.error("[EmOps DataStore] Refresh failed: %s", e, exc_info=True)
            return {'success': False, 'record_count': 0, 'error': _fmt(e)}


# ── Module-level helpers ───────────────────────────────────────────────────────

def get_data_store() -> EmergencyOperationsDataStore:
    """Return the storage-backed appeals catalogue store."""
    return EmergencyOperationsDataStore()


def trigger_background_refresh(api_url: str, query_params: Dict, timeout: int = 15) -> bool:
    """
    Fire a refresh in a daemon thread.  Returns False immediately if a
    refresh is already in progress (single-flight guard).
    """
    global _refresh_in_progress
    if _refresh_in_progress:
        logger.debug('[EmOps DataStore] Background refresh already in progress; skipping')
        return False

    from flask import current_app, has_app_context

    if not has_app_context():
        logger.warning('[EmOps DataStore] Background refresh skipped — no Flask app context')
        return False
    app = current_app._get_current_object()

    def _worker():
        global _refresh_in_progress
        with _refresh_lock:
            _refresh_in_progress = True
            try:
                with app.app_context():
                    store = get_data_store()
                    result = store.refresh_from_api(api_url, query_params, timeout)
                    if result['success']:
                        logger.info(
                            "[EmOps DataStore] Background refresh completed: %s records", result["record_count"]
                        )
                    else:
                        logger.warning("[EmOps DataStore] Background refresh failed: %s", result["error"])
            finally:
                _refresh_in_progress = False

    t = threading.Thread(target=_worker, daemon=True, name='emops-refresh')
    t.start()
    return True
