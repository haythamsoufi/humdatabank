"""
Remote Indicator Bank sync service.

Purpose:
- The external IFRC Indicator Bank is still the source of truth.
- We need a reusable sync implementation that can be triggered from:
  - CLI (`flask indicatorbank sync-remote`)
  - Admin UI button (calls a backend endpoint)

Important behavior:
- Local `indicator_bank.id` is set to the remote `indicatorId` (authoritative).
- We do NOT store any extra sync marker in comments.
- We clear translations when the base English source text changes:
  - If `name` changes -> clear `name_translations`
  - If `definition` changes -> clear `definition_translations`
- Remote IFRC metadata synced on each run: area (SPEF), data_source, disaggregation_guidance,
  monitoring_questions (q1-q3), tags. aggregated_label is local-only and is not overwritten.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext, suppress
from datetime import datetime
import json
import secrets
import threading
from typing import Any

from app.utils.auth.auth_state import AuthStateUnavailable, NS_REMOTE_SYNC
from app.utils.common.datetime_helpers import utcnow as _aware_now


logger = logging.getLogger(__name__)

# Legacy Indicator Bank calls this sector "WASH". Backoffice stores that same
# sector under the spelled-out name, with the logo and the WASH subsectors.
# A sync that inserts a second sector named "WASH" shows two home-page tiles.
SECTOR_NAME_ALIASES = {
    "wash": "Water, Sanitation, and Hygiene",
}

# Sync status lives in the shared auth-state store (Redis, or the ``auth_state_entry`` table), so
# every Gunicorn worker reports the same status and only one worker can sync at a time (the lock
# is an atomic set-if-absent with a TTL, so a crashed worker cannot block syncs forever).
# ``_sync_state`` is only the in-process mirror / fallback used when the store is unreachable.
_sync_lock = threading.Lock()
_sync_state: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "last_result": None,
    "last_error": None,
}

_STATE_KEY = "state"
_LOCK_KEY = "lock"
_STATE_TTL_SECONDS = 7 * 24 * 3600
_LOCK_TTL_SECONDS = 30 * 60  # longer than any realistic sync (HTTP timeout alone is 180 s)
# Clients only ever see this; the exception text goes to the server log.
SYNC_FAILED_MESSAGE = "Sync failed"


def _shared_store():
    try:
        from app.utils.auth.auth_state import get_auth_state

        return get_auth_state()
    except Exception:
        return None


def _dt_iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value:
        return value
    return None


def _local_snapshot() -> dict[str, Any]:
    with _sync_lock:
        return {
            "running": bool(_sync_state.get("running")),
            "started_at": _dt_iso(_sync_state.get("started_at")),
            "finished_at": _dt_iso(_sync_state.get("finished_at")),
            "last_result": _sync_state.get("last_result"),
            "last_error": _sync_state.get("last_error"),
        }


def _persist_state(store, snapshot: dict[str, Any]) -> None:
    if store is None:
        return
    try:
        store.put(NS_REMOTE_SYNC, _STATE_KEY, json.dumps(snapshot), _STATE_TTL_SECONDS)
    except AuthStateUnavailable:
        pass


def _release_lock(store) -> None:
    if store is None:
        return
    try:
        store.delete(NS_REMOTE_SYNC, _LOCK_KEY)
    except AuthStateUnavailable:
        pass


def resolve_sector_alias(name: str, existing_names) -> str:
    """Return the Backoffice sector name a legacy name should attach to.

    If the spelled-out sector is not in ``existing_names``, the original name is
    kept so a fresh database can still create it.
    """
    key = (name or "").strip()
    if not key:
        return key
    target = SECTOR_NAME_ALIASES.get(key.casefold())
    if not target:
        return key
    by_fold = {existing.casefold(): existing for existing in existing_names if existing}
    return by_fold.get(target.casefold(), key)


def rewrite_sector_levels(payload: Any, source_id: int, target_id: int) -> tuple[dict | None, bool]:
    """Replace ``source_id`` with ``target_id`` in a primary/secondary/tertiary map.

    Drops a level that would repeat the same sector after the rewrite.
    """
    if not isinstance(payload, dict):
        return None, False

    def _as_id(value: Any) -> int | None:
        if value is None or value == "":
            return None
        if value == source_id or str(value) == str(source_id):
            return target_id
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    updated: dict[str, int] = {}
    seen: set[int] = set()
    for level in ("primary", "secondary", "tertiary"):
        sector_id = _as_id(payload.get(level))
        if sector_id is None or sector_id in seen:
            continue
        seen.add(sector_id)
        updated[level] = sector_id

    original: dict[str, int] = {}
    for level in ("primary", "secondary", "tertiary"):
        raw = payload.get(level)
        if raw in (None, ""):
            continue
        try:
            original[level] = int(raw)
        except (TypeError, ValueError):
            return (updated or None), True
    return (updated or None), updated != original


def get_remote_sync_state() -> dict[str, Any]:
    """Get current/last sync state (safe to serialize to JSON)."""
    local = _local_snapshot()
    store = _shared_store()
    if store is None:
        return local
    try:
        raw = store.get(NS_REMOTE_SYNC, _STATE_KEY)
        lock_held = store.exists(NS_REMOTE_SYNC, _LOCK_KEY)
    except AuthStateUnavailable:
        return local
    data = local
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except (TypeError, ValueError):
            data = local
    return {
        "running": bool(lock_held),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "last_result": data.get("last_result"),
        "last_error": data.get("last_error"),
    }


def start_remote_sync(app, api_url: str, api_key: str, limit: int | None = None) -> tuple[bool, str]:
    """Start the remote sync in a background thread.

    Returns (success, message).
    """
    if not api_key:
        return False, "Missing IFRC Indicator Bank API key."

    store = _shared_store()
    acquired_shared = False
    if store is not None:
        try:
            acquired_shared = bool(
                store.add_once(
                    NS_REMOTE_SYNC,
                    _LOCK_KEY,
                    _LOCK_TTL_SECONDS,
                    secrets.token_hex(16),
                )
            )
            if not acquired_shared:
                return False, "A sync is already running."
        except AuthStateUnavailable:
            store = None
            acquired_shared = False

    with _sync_lock:
        if not acquired_shared and _sync_state.get("running"):
            return False, "A sync is already running."
        _sync_state["running"] = True
        _sync_state["started_at"] = _aware_now()
        _sync_state["finished_at"] = None
        _sync_state["last_result"] = None
        _sync_state["last_error"] = None

    _persist_state(store, _local_snapshot())

    def _runner():
        try:
            with app.app_context():
                result = sync_remote_indicator_bank(api_url=api_url, api_key=api_key, limit=limit, apply=True)
            with _sync_lock:
                _sync_state["last_result"] = result
                _sync_state["last_error"] = None
        except Exception:
            logger.exception("Remote indicator bank sync failed")
            with _sync_lock:
                _sync_state["last_error"] = SYNC_FAILED_MESSAGE
        finally:
            with _sync_lock:
                _sync_state["running"] = False
                _sync_state["finished_at"] = _aware_now()
            _persist_state(store, _local_snapshot())
            if acquired_shared:
                _release_lock(store)

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return True, "Sync started."


def sync_remote_indicator_bank(
    *,
    api_url: str,
    api_key: str,
    limit: int | None = None,
    apply: bool = True,
) -> dict[str, int]:
    """Fetch and sync indicators from the remote IFRC Indicator Bank API.

    - When apply=False, performs a dry-run and returns the counts without DB writes.
    - When apply=True, performs upserts and commits via the caller's transaction/atomic wrapper.
    """
    import requests
    from sqlalchemy import text

    from app.extensions import db
    from app.models import IndicatorBank, Sector, SubSector
    from .measurement_sync import backfill_fk_from_strings_bank
    from app.utils.database.transactions import atomic

    if not api_url:
        raise ValueError("Missing api_url")
    if not api_key:
        raise ValueError("Missing api_key")

    def _get_text_list(items):
        out: list[str] = []
        if not items:
            return out
        for it in items:
            with suppress(Exception):
                txt = it.get("text") if isinstance(it, dict) else None
                if txt and str(txt).strip():
                    out.append(str(txt).strip())
                elif isinstance(it, str) and it.strip():
                    out.append(it.strip())
        # de-dupe, keep order
        seen: set[str] = set()
        deduped: list[str] = []
        for x in out:
            if x not in seen:
                seen.add(x)
                deduped.append(x)
        return deduped

    def _first_text(item: dict, *keys: str) -> str | None:
        for key in keys:
            with suppress(Exception):
                val = item.get(key)
                if val is not None and str(val).strip():
                    return str(val).strip()
        return None

    def _build_monitoring_questions(item: dict) -> list[str] | None:
        questions: list[str] = []
        for key in (
            "q1", "q2", "q3",
            "monitoringQuestion1", "monitoringQuestion2", "monitoringQuestion3",
        ):
            val = _first_text(item, key)
            if val:
                questions.append(val)
        raw = item.get("monitoringQuestions")
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict):
                    val = _first_text(entry, "text", "question")
                else:
                    val = str(entry).strip() if entry is not None else ""
                if val and val not in questions:
                    questions.append(val)
        return questions or None

    def _apply_remote_metadata(existing: IndicatorBank, item: dict) -> None:
        from app.models import IndicatorBankSpef

        area_code = _first_text(item, "spef", "SPEF", "area")
        if area_code:
            code = area_code.strip().upper()
            existing.area = code
            spef_row = IndicatorBankSpef.query.filter(
                db.func.upper(IndicatorBankSpef.code) == code
            ).first()
            if spef_row:
                existing.indicator_spef_id = spef_row.id
                existing.area_label = spef_row.name
            else:
                existing.indicator_spef_id = None
                existing.area_label = None
        else:
            existing.area = None
            existing.indicator_spef_id = None
            existing.area_label = None
        existing.data_source = _first_text(
            item, "indicatorSource", "indicator_source", "dataSource"
        )
        existing.disaggregation_guidance = _first_text(
            item, "disaggregation", "disaggregationGuidance"
        )
        existing.monitoring_questions = _build_monitoring_questions(item)
        tags = _get_text_list(item.get("tags"))
        existing.tags = tags or None

    def _is_emergency(item: dict) -> bool:
        try:
            val = (item.get("emergency") or "").strip().lower()
            if val == "emergency":
                return True
        except Exception as e:
            logger.debug("Emergency check failed: %s", e)
        tags = _get_text_list(item.get("tags"))
        return any(t.strip().lower() == "emergency" for t in tags)

    def _normalize_type(type_of_measurement: str | None) -> str:
        t = (type_of_measurement or "").strip()
        if not t:
            return "Number"
        allowed = {"Number", "Percentage", "Text", "YesNo", "Date"}
        if t in allowed:
            return t
        tl = t.lower()
        if tl in ("number", "numeric", "count"):
            return "Number"
        if tl in ("percentage", "percent", "%"):
            return "Percentage"
        if tl in ("text", "string"):
            return "Text"
        if tl in ("yesno", "yes/no", "boolean", "bool"):
            return "YesNo"
        if tl in ("date", "datetime"):
            return "Date"
        return "Number"

    def _build_levels_json(primary_id, secondary_id, tertiary_id):
        data: dict[str, int] = {}
        if primary_id:
            data["primary"] = int(primary_id)
        if secondary_id:
            data["secondary"] = int(secondary_id)
        if tertiary_id:
            data["tertiary"] = int(tertiary_id)
        return data or None

    def _name_conflicts(target_id: int, new_name: str) -> bool:
        if not new_name:
            return False
        other = (
            IndicatorBank.query.filter(IndicatorBank.name == new_name)
            .filter(IndicatorBank.id != target_id)
            .first()
        )
        return other is not None

    # Fetch remote
    resp = requests.get(api_url, headers={"X-API-KEY": api_key}, timeout=180)
    resp.raise_for_status()
    payload = resp.json()
    if not isinstance(payload, list):
        raise ValueError(f"Unexpected response type: {type(payload)} (expected list)")
    if limit is not None and limit > 0:
        payload = payload[:limit]

    stats = {
        "sectors_created": 0,
        "subsectors_created": 0,
        "indicators_created": 0,
        "indicators_updated": 0,
        "name_translations_cleared": 0,
        "definition_translations_cleared": 0,
        # Remote indicatorId did not match an existing row id, but the name existed already.
        # We update the existing row by name to avoid unique-name insert failures.
        "name_id_mismatches": 0,
        "skipped": 0,
    }

    sector_cache: dict[str, Sector] = {}
    subsector_cache: dict[str, SubSector] = {}
    existing_sector_names = [row[0] for row in Sector.query.with_entities(Sector.name).all()]

    def _get_or_create_sector_by_name(name: str | None):
        key = resolve_sector_alias((name or "").strip(), existing_sector_names)
        if not key:
            return None
        if key in sector_cache:
            return sector_cache[key]
        obj = Sector.query.filter_by(name=key).first()
        if obj is None and apply:
            obj = Sector(name=key, is_active=True, display_order=0)
            db.session.add(obj)
            db.session.flush()
            stats["sectors_created"] += 1
        if obj is not None:
            sector_cache[key] = obj
        return obj

    def _get_or_create_subsector_by_name(name: str | None, parent_sector: Sector | None):
        key = (name or "").strip()
        if not key:
            return None
        if key in subsector_cache:
            ss = subsector_cache[key]
            if apply and parent_sector and getattr(ss, "sector_id", None) is None:
                ss.sector_id = parent_sector.id
            return ss
        obj = SubSector.query.filter_by(name=key).first()
        if obj is None and apply:
            obj = SubSector(name=key, is_active=True, display_order=0)
            if parent_sector:
                obj.sector_id = parent_sector.id
            db.session.add(obj)
            db.session.flush()
            stats["subsectors_created"] += 1
        if obj is not None:
            if apply and parent_sector and getattr(obj, "sector_id", None) is None:
                obj.sector_id = parent_sector.id
            subsector_cache[key] = obj
        return obj

    tx = atomic(remove_session=True) if apply else nullcontext()
    with tx:
        for item in payload:
            # Use a savepoint per item so one bad row doesn't rollback the whole sync.
            # (The outer `atomic()` handles the final commit.)
            savepoint = db.session.begin_nested() if apply else nullcontext()
            with savepoint:
                try:
                    if not isinstance(item, dict):
                        stats["skipped"] += 1
                        continue

                    remote_indicator_id = item.get("indicatorId")
                    try:
                        remote_indicator_id_int = int(remote_indicator_id) if remote_indicator_id is not None else None
                    except Exception as e:
                        logger.debug("Could not parse remote indicatorId %r: %s", remote_indicator_id, e)
                        remote_indicator_id_int = None
                    if remote_indicator_id_int is None:
                        stats["skipped"] += 1
                        continue

                    name = (item.get("title") or "").strip()
                    if not name:
                        stats["skipped"] += 1
                        continue

                    definition = (item.get("definition") or "").strip()
                    unit = (item.get("unitOfMeasurement") or "").strip() or None
                    indicator_type = _normalize_type(item.get("typeOfMeasurement"))
                    archived = bool(item.get("isArchived")) if item.get("isArchived") is not None else False
                    emergency_flag = _is_emergency(item)
                    related_programs_list = _get_text_list(item.get("relatedPrograms")) or None
                    remote_comments = (item.get("comments") or "").strip() or None

                    p_sector = _get_or_create_sector_by_name(item.get("primarySector"))
                    s_sector = _get_or_create_sector_by_name(item.get("secondarySector"))
                    t_sector = _get_or_create_sector_by_name(item.get("tertiarySector"))

                    p_subsector = _get_or_create_subsector_by_name(item.get("primarySubsector"), p_sector)
                    s_subsector = _get_or_create_subsector_by_name(item.get("secondarySubsector"), s_sector)
                    t_subsector = _get_or_create_subsector_by_name(item.get("tertiarySubsector"), t_sector)

                    sector_json = _build_levels_json(
                        p_sector.id if p_sector else None,
                        s_sector.id if s_sector else None,
                        t_sector.id if t_sector else None,
                    )
                    subsector_json = _build_levels_json(
                        p_subsector.id if p_subsector else None,
                        s_subsector.id if s_subsector else None,
                        t_subsector.id if t_subsector else None,
                    )

                    existing = IndicatorBank.query.get(remote_indicator_id_int)
                    if existing is None:
                        # Avoid unique-name violations when the indicator already exists locally by title/name.
                        by_name = IndicatorBank.query.filter_by(name=name).first()
                        if by_name is not None:
                            existing = by_name
                            if existing.id != remote_indicator_id_int:
                                stats["name_id_mismatches"] += 1

                    if existing is None:
                        if not apply:
                            stats["indicators_created"] += 1
                            continue
                        existing = IndicatorBank(
                            id=remote_indicator_id_int,
                            name=name,
                            definition=definition,
                            type=indicator_type,
                            unit=unit,
                            emergency=emergency_flag,
                            archived=archived,
                        )
                        existing.related_programs_list = related_programs_list
                        existing.sector = sector_json
                        existing.sub_sector = subsector_json
                        existing.comments = remote_comments
                        _apply_remote_metadata(existing, item)
                        db.session.add(existing)
                        # Flush inside savepoint to surface uniqueness problems per row.
                        db.session.flush()
                        backfill_fk_from_strings_bank(existing)
                        stats["indicators_created"] += 1
                    else:
                        if not apply:
                            stats["indicators_updated"] += 1
                            continue

                        # If base EN text changes, clear translations so missing translations
                        # are visible and can be re-generated.
                        old_name = (existing.name or "").strip()
                        old_def = (existing.definition or "").strip()

                        # Name update (guarded by uniqueness)
                        if not _name_conflicts(existing.id, name):
                            if old_name != name:
                                had = isinstance(existing.name_translations, dict) and len(existing.name_translations) > 0
                                existing.name = name
                                if apply:
                                    existing.name_translations = {}
                                if had:
                                    stats["name_translations_cleared"] += 1

                        # Definition update (no uniqueness constraint)
                        if old_def != definition:
                            had = isinstance(existing.definition_translations, dict) and len(existing.definition_translations) > 0
                            existing.definition = definition
                            if apply:
                                existing.definition_translations = {}
                            if had:
                                stats["definition_translations_cleared"] += 1

                        existing.type = indicator_type
                        existing.unit = unit
                        existing.emergency = emergency_flag
                        existing.related_programs_list = related_programs_list
                        existing.archived = archived
                        existing.sector = sector_json
                        existing.sub_sector = subsector_json
                        existing.comments = remote_comments
                        _apply_remote_metadata(existing, item)
                        db.session.flush()
                        backfill_fk_from_strings_bank(existing)
                        stats["indicators_updated"] += 1
                except Exception as e:
                    logger.debug("Skipping indicator item during sync: %s", e)
                    stats["skipped"] += 1
                    continue

        # Ensure the Postgres sequence is not behind MAX(id) when we insert explicit IDs.
        if apply:
            db.session.execute(text(
                "SELECT setval("
                "pg_get_serial_sequence('indicator_bank','id'), "
                "(SELECT COALESCE(MAX(id), 1) FROM indicator_bank), "
                "true)"
            ))

    return stats
