"""Shared form_data row upsert used by FDRS and UPR Excel import pipelines.

Lives in core ``scripts/imports/`` so plugin-local scripts can import it without
depending on each other.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class ImportRowsCancelled(Exception):
    """Raised when an in-flight form-data import is cancelled by the user."""


# Backward-compatible alias used by FDRS callers and tests.
FdrsSyncCancelled = ImportRowsCancelled

COL_ASSIGNMENT = "assignment_entity_status_id"
COL_PUBLIC = "public_submission_id"
COL_ITEM = "item_id"
COL_ITEM_ALT = "form_item_id"
COL_VALUE = "value"
COL_DISAGG = "disagg_data"
COL_DATA_NA = "data_not_available"
COL_NA = "not_applicable"
COL_PREFILLED = "prefilled_value"
COL_IMPUTED = "imputed_value"
COL_SUBMITTED = "submitted_at"
COL_PUBLISHED_VALUE = "published_value"
COL_PUBLISHED_DISAGG = "published_disagg_data"
COL_PUBLISHED_SOURCE = "published_source"

ALL_COLUMNS = (
    COL_ASSIGNMENT,
    COL_PUBLIC,
    COL_ITEM,
    COL_VALUE,
    COL_DISAGG,
    COL_DATA_NA,
    COL_NA,
    COL_PREFILLED,
    COL_IMPUTED,
    COL_SUBMITTED,
    COL_PUBLISHED_VALUE,
    COL_PUBLISHED_DISAGG,
)


def _normalize_headers(row: Dict[str, str]) -> Dict[str, str]:
    """Normalize keys to strip whitespace and match expected names."""
    return {k.strip(): v for k, v in row.items()}


def _parse_submitted_at(raw: Optional[str]) -> Optional[datetime]:
    """Parse submitted_at from Power Query style (e.g. 17/09/2025  14:56:03)."""
    if not raw or not str(raw).strip():
        return None
    raw = str(raw).strip()
    for fmt in ("%d/%m/%Y  %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _parse_json_field(raw: Optional[str]) -> Optional[Any]:
    """Parse a structured JSON field such as disagg_data."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    s = str(raw).strip()
    if s.lower() in ("null", "none", ""):
        return None
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return None


def _parse_scalar_field(raw: Optional[str]) -> Optional[str]:
    """Parse scalar auxiliary values into the same text shape as form_data.value."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    s = str(raw).strip()
    if s.lower() in ("null", "none", "undefined", ""):
        return None
    try:
        parsed = json.loads(s)
    except json.JSONDecodeError:
        return s

    parsed = _normalize_json_numbers_to_ints(parsed)
    if parsed is None:
        return None
    if isinstance(parsed, dict):
        return None
    if isinstance(parsed, list):
        return json.dumps(parsed, ensure_ascii=False)
    if isinstance(parsed, bool):
        return "true" if parsed else "false"
    return str(parsed)


def _disagg_data_for_db(val: Any) -> Optional[Any]:
    """Return value to store in disagg_data column; use None (DB NULL) when empty or 'null'."""
    if val is None:
        return None
    if isinstance(val, str):
        if not val.strip() or val.strip().lower() == "null":
            return None
        return val
    if isinstance(val, dict) and not val:
        return None
    return val


def _parse_bool(raw: Optional[str]) -> bool:
    """Parse boolean (data_not_available, not_applicable). Defaults to False when absent."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return False
    s = str(raw).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return False


_THOUSANDS_GROUPING_RE = re.compile(r"^\s*[-+]?\d{1,3}(,\d{3})+(\.\d+)?\s*$")


def _normalize_numeric_string_for_parse(s: str) -> str:
    t = (s or "").strip()
    if not t:
        return t
    if _THOUSANDS_GROUPING_RE.match(t) or ("," in t and "." in t):
        return t.replace(",", "")
    return t


def _to_whole_number_int(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        try:
            d = Decimal(str(val))
            if d.is_finite():
                return int(d.to_integral_value(rounding=ROUND_HALF_UP))
        except Exception as e:
            logger.debug("_parse_value_int fallback: %s", e)
            return int(Decimal(val).to_integral_value(rounding=ROUND_HALF_UP))
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return val
        s = _normalize_numeric_string_for_parse(s)
        try:
            d = Decimal(s)
        except InvalidOperation:
            return val
        if not d.is_finite():
            return val
        return int(d.to_integral_value(rounding=ROUND_HALF_UP))
    return val


def _normalize_json_numbers_to_ints(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, (float, str)):
        return _to_whole_number_int(obj)
    if isinstance(obj, list):
        return [_normalize_json_numbers_to_ints(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _normalize_json_numbers_to_ints(v) for k, v in obj.items()}
    return obj


def _excel_cell_value(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if val != val or val in (float("inf"), float("-inf")):
            return val
        if val == int(val):
            return int(val)
        return val
    if isinstance(val, Decimal):
        if not val.is_finite():
            return val
        try:
            as_int = int(val.to_integral_value(rounding=ROUND_HALF_UP))
            if Decimal(as_int) == val:
                return as_int
        except Exception as e:
            logger.debug("_excel_cell_value decimal: %s", e)
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in ("null", "none"):
            return ""
        s_norm = _normalize_numeric_string_for_parse(s)
        try:
            d = Decimal(s_norm)
        except InvalidOperation:
            return val
        if not d.is_finite():
            return val
        try:
            as_int = int(d.to_integral_value(rounding=ROUND_HALF_UP))
            if Decimal(as_int) == d:
                return as_int
        except Exception as e:
            logger.debug("_excel_cell_value str decimal: %s", e)
        return val
    return val


def _coerce_value(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.lower() in ("null", "none"):
        return None

    s_norm = _normalize_numeric_string_for_parse(s)
    try:
        d = Decimal(s_norm)
        if d.is_finite():
            s = str(int(d.to_integral_value(rounding=ROUND_HALF_UP)))
        else:
            return None
    except InvalidOperation:
        pass

    # form_data.value is TEXT. Section comments are longer than the old VARCHAR(255).
    return s if s else None


def write_rows_to_excel(
    rows: List[Dict[str, str]],
    path: str,
    columns: Optional[Tuple[str, ...]] = None,
    extra_sheets: Optional[List[Tuple[str, List[Dict[str, Any]], Optional[Tuple[str, ...]]]]] = None,
    sheet_title: str = "Ready to import",
) -> None:
    """Write list of row dicts to Excel; first row = headers. Optionally add extra sheets."""
    try:
        import openpyxl
    except ImportError:
        import sys
        sys.exit("Excel support requires openpyxl: pip install openpyxl")
    cols = columns or (ALL_COLUMNS if rows else ())
    if rows and not cols:
        cols = tuple(rows[0].keys())
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = (sheet_title or "Ready to import")[:31]
    for c, key in enumerate(cols, 1):
        sheet.cell(row=1, column=c, value=key)
    for r, row in enumerate(rows, 2):
        for c, key in enumerate(cols, 1):
            val = row.get(key, "")
            if isinstance(val, (dict, list)):
                val = json.dumps(_normalize_json_numbers_to_ints(val))
            else:
                val = _excel_cell_value(val)
            sheet.cell(row=r, column=c, value=val)
    for sheet_name, extra_rows, extra_cols in extra_sheets or []:
        if not extra_rows and not extra_cols:
            continue
        ws = wb.create_sheet(title=sheet_name[:31])
        ec = extra_cols or (tuple(extra_rows[0].keys()) if extra_rows else ())
        for c, key in enumerate(ec, 1):
            ws.cell(row=1, column=c, value=key)
        for r, row in enumerate(extra_rows, 2):
            for c, key in enumerate(ec, 1):
                val = row.get(key, "")
                if isinstance(val, (dict, list)):
                    val = json.dumps(_normalize_json_numbers_to_ints(val))
                else:
                    val = _excel_cell_value(val)
                ws.cell(row=r, column=c, value=val)
    wb.save(path)


def row_to_payload(row: Dict[str, str]) -> Tuple[Optional[int], Optional[int], Optional[int], Dict[str, Any]]:
    aes_raw = row.get(COL_ASSIGNMENT)
    item_raw = row.get(COL_ITEM) or row.get(COL_ITEM_ALT)
    if not aes_raw and not row.get(COL_PUBLIC):
        return None, None, None, {}
    try:
        assignment_entity_status_id = int(aes_raw) if aes_raw else None
    except (ValueError, TypeError):
        assignment_entity_status_id = None
    try:
        form_item_id = int(item_raw) if item_raw else None
    except (ValueError, TypeError):
        form_item_id = None
    public_raw = row.get(COL_PUBLIC)
    try:
        public_submission_id = int(public_raw) if public_raw else None
    except (ValueError, TypeError):
        public_submission_id = None

    if not form_item_id:
        return None, None, None, {}
    if not assignment_entity_status_id and not public_submission_id:
        return None, None, None, {}

    disagg_data = _parse_json_field(row.get(COL_DISAGG))
    prefilled_value = _parse_scalar_field(row.get(COL_PREFILLED))
    imputed_value = _parse_scalar_field(row.get(COL_IMPUTED))

    payload = {
        "value": _coerce_value(row.get(COL_VALUE)),
        "disagg_data": _normalize_json_numbers_to_ints(disagg_data),
        "data_not_available": _parse_bool(row.get(COL_DATA_NA)),
        "not_applicable": _parse_bool(row.get(COL_NA)),
        "prefilled_value": prefilled_value,
        "imputed_value": imputed_value,
        "submitted_at": _parse_submitted_at(row.get(COL_SUBMITTED)),
        "disagg_type": (row.get("_debug_disagg_type") or "").strip() or None,
    }
    # Absent published columns mean this import does not own the snapshot
    # (UPR and older FDRS files). Present columns, even when blank, replace it.
    if COL_PUBLISHED_VALUE in row or COL_PUBLISHED_DISAGG in row:
        published_disagg = _parse_json_field(row.get(COL_PUBLISHED_DISAGG))
        payload["set_published"] = True
        payload["published_value"] = _coerce_value(row.get(COL_PUBLISHED_VALUE))
        payload["published_disagg_data"] = _normalize_json_numbers_to_ints(published_disagg)
        payload["published_source"] = (row.get(COL_PUBLISHED_SOURCE) or "").strip().lower()
    else:
        payload["set_published"] = False
    return assignment_entity_status_id, public_submission_id, form_item_id, payload


def flask_app_for_import():
    """Reuse the running Flask app when a worker already pushed a context."""
    from flask import current_app, has_app_context

    if has_app_context():
        return current_app._get_current_object()
    from app import create_app

    return create_app()


def _payload_is_empty_clear(payload: Dict[str, Any]) -> bool:
    """True when the row would wipe form_data and insert nothing new."""
    if payload.get("value") not in (None, ""):
        return False
    if payload.get("prefilled_value") not in (None, ""):
        return False
    if payload.get("imputed_value") not in (None, ""):
        return False
    if payload.get("data_not_available") or payload.get("not_applicable"):
        return False
    if payload.get("disagg_data"):
        return False
    if payload.get("published_value") not in (None, ""):
        return False
    if payload.get("published_disagg_data"):
        return False
    return True


def _published_snapshot_fields(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[Any], Optional[str]]:
    """(published_value, published_disagg, published_source) for a row that sets the snapshot."""
    published_value = payload.get("published_value")
    published_disagg = payload.get("published_disagg_data")
    if published_value is None and not published_disagg:
        return None, None, None
    from app.models.forms import FormData

    if (payload.get("published_source") or "") == FormData.PUBLISHED_SOURCE_IMPUTED:
        return published_value, published_disagg, FormData.PUBLISHED_SOURCE_IMPUTED
    return published_value, published_disagg, FormData.PUBLISHED_SOURCE_REPORTED


def _apply_published_snapshot(entry: Any, payload: Dict[str, Any]) -> None:
    """Copy FDRS State 500 into published_*, or clear them when the row is not published."""
    if not payload.get("set_published"):
        return
    from app.models.forms import FormData
    from app.utils.common.datetime_helpers import utcnow

    published_value, published_disagg, published_source = _published_snapshot_fields(payload)
    entry.published_value = published_value
    entry.published_disagg_data = published_disagg
    entry.published_numeric_value = FormData._parse_numeric_string(published_value)
    entry.published_source = published_source
    if published_source is None:
        entry.published_at = None
        entry.published_by_user_id = None
    else:
        entry.published_at = utcnow()


def _commit_upsert_and_yield() -> None:
    from app.extensions import db

    db.session.commit()
    db.session.expire_all()
    time.sleep(0.05)


def _commit_and_expunge_chunk() -> None:
    """Flush the current prefetch chunk and fully detach it from the session.

    Called once per outer prefetch chunk (see ``prefetch_size`` below), never
    mid-chunk. ``expire_all()`` (used by ``_commit_upsert_and_yield`` for the
    periodic in-chunk commits) keeps every object in the session's identity
    map forever, which is required mid-chunk so a duplicate (aes_id, item_id)
    pair later in the *same* chunk still resolves to the live object instead
    of re-inserting it. Once a whole chunk is done, nothing later needs those
    objects, so we can fully ``expunge_all()`` them and keep the identity map
    bounded to ~``prefetch_size`` objects instead of growing for the entire
    run (tens of thousands of rows for a full FDRS/UPR sync).
    """
    from app.extensions import db

    if db.session.dirty or db.session.new:
        db.session.commit()
    db.session.expunge_all()


# Above this many distinct form_item_ids in one prefetch chunk, the two-column
# IN() fastpath below (aes_ids × item_ids) could pull back a much larger result
# set than the exact pairs we need, so we fall back to the exact tuple_ IN().
# FDRS has ~28 form_items; keep this generous so UPR (more indicators) still
# uses the fastpath while never risking an unbounded fetch.
_PREFETCH_ITEM_FASTPATH_MAX = 300


def upsert_form_data_rows(
    rows: List[Dict[str, str]],
    *,
    dry_run: bool = False,
    batch_size: int = 1000,
    valid_form_item_ids: Optional[set] = None,
    valid_assignment_entity_status_ids: Optional[set] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_start_pct: float = 20.0,
    progress_end_pct: float = 100.0,
    stats: Optional[Dict[str, int]] = None,
    change_recorder: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, int]:
    """Upsert ready-to-import rows into form_data (shared by FDRS and UPR Excel pipelines)."""
    from sqlalchemy import tuple_
    from sqlalchemy.exc import IntegrityError

    from app.extensions import db
    from app.models.assignments import AssignmentEntityStatus
    from app.models.forms import FormData

    if stats is None:
        stats = {"loaded": 0, "skipped": 0, "inserted": 0, "updated": 0, "errors": 0}
    stats.setdefault("unchanged", 0)
    stats["loaded"] = len(rows)

    def _check_cancel() -> None:
        if cancel_check and cancel_check():
            try:
                db.session.rollback()
            except Exception as e:
                logger.debug("rollback on cancel failed: %s", e)
            raise ImportRowsCancelled()

    if valid_assignment_entity_status_ids is not None:
        valid_aes_ids = valid_assignment_entity_status_ids
    else:
        valid_aes_ids = set(aid for (aid,) in db.session.query(AssignmentEntityStatus.id).all())
    total_rows = len(rows)
    span = max(progress_end_pct - progress_start_pct, 0.0)

    if progress_cb:
        progress_cb({
            "stage": "upsert",
            "message": "Starting upsert...",
            "current": 0,
            "total": total_rows,
            "percent": progress_start_pct,
            "stats": dict(stats),
        })

    def _maybe_report(i: int, row: Dict[str, Any]) -> None:
        if i == 1 or i % 50 == 0 or i == total_rows:
            _check_cancel()
        if not progress_cb:
            return
        if not (i == 1 or i % 250 == 0 or i == total_rows):
            return
        pct = progress_start_pct + (span * (i / total_rows)) if total_rows else progress_end_pct
        kpi = (row.get("_debug_kpi_code") or "").strip()
        iso3 = (row.get("_debug_iso3") or "").strip()
        yr = (row.get("_debug_year") or "").strip()
        details = " ".join(b for b in (iso3, yr, kpi) if b).strip()
        msg = f"Processing {i}/{total_rows} ({pct:.1f}%)" + (f" - {details}" if details else "")
        progress_cb({
            "stage": "upsert",
            "message": msg,
            "current": i,
            "total": total_rows,
            "percent": pct,
            "stats": dict(stats),
        })

    prefetch_size = max(2000, int(batch_size or 1000))

    for batch_start in range(0, total_rows, prefetch_size):
        _check_cancel()
        batch = rows[batch_start: batch_start + prefetch_size]

        parsed_batch = []
        aes_pairs_set = set()
        pub_pairs_set = set()
        for r in batch:
            try:
                p = row_to_payload(r)
            except Exception as e:
                logger.debug("row_to_payload failed: %s", e)
                p = (None, None, None, {})
            parsed_batch.append(p)
            aes_id, pub_id, item_id, _ = p
            if not item_id:
                continue
            if aes_id:
                aes_pairs_set.add((int(aes_id), int(item_id)))
            elif pub_id:
                pub_pairs_set.add((int(pub_id), int(item_id)))

        existing_by_aes: Dict[Tuple[int, int], FormData] = {}
        existing_by_pub: Dict[Tuple[int, int], FormData] = {}

        # A composite tuple_(...).in_([...2000 tuples...]) forces Postgres to plan
        # a large literal IN-list of row-value comparisons every chunk. When the
        # chunk only touches a small, bounded set of form_item_ids (true for FDRS:
        # ~28 items total), filtering on the two plain columns separately lets the
        # planner use a much cheaper index scan; we still get exactly the same
        # rows because results are only ever consulted via the exact-pair dicts
        # built below (an oversized fetch here is filtered out, never wrong).
        distinct_item_ids = {item_id for (_, item_id) in aes_pairs_set} | {item_id for (_, item_id) in pub_pairs_set}
        use_item_fastpath = 0 < len(distinct_item_ids) <= _PREFETCH_ITEM_FASTPATH_MAX

        if aes_pairs_set:
            if use_item_fastpath:
                aes_ids_only = {aid for (aid, _) in aes_pairs_set}
                q = FormData.query.filter(
                    FormData.assignment_entity_status_id.in_(aes_ids_only),
                    FormData.form_item_id.in_(distinct_item_ids),
                )
            else:
                q = FormData.query.filter(
                    tuple_(FormData.assignment_entity_status_id, FormData.form_item_id).in_(list(aes_pairs_set))
                )
            for fd in q.all():
                key = (int(fd.assignment_entity_status_id), int(fd.form_item_id))
                if key in aes_pairs_set:
                    existing_by_aes.setdefault(key, fd)
        if pub_pairs_set:
            if use_item_fastpath:
                pub_ids_only = {pid for (pid, _) in pub_pairs_set}
                q = FormData.query.filter(
                    FormData.public_submission_id.in_(pub_ids_only),
                    FormData.form_item_id.in_(distinct_item_ids),
                )
            else:
                q = FormData.query.filter(
                    tuple_(FormData.public_submission_id, FormData.form_item_id).in_(list(pub_pairs_set))
                )
            for fd in q.all():
                key = (int(fd.public_submission_id), int(fd.form_item_id))
                if key in pub_pairs_set:
                    existing_by_pub.setdefault(key, fd)

        for j_rel, (row, (assignment_entity_status_id, public_submission_id, form_item_id, payload)) in enumerate(
            zip(batch, parsed_batch)
        ):
            j = batch_start + j_rel + 1
            if not form_item_id or (not assignment_entity_status_id and not public_submission_id):
                stats["skipped"] += 1
                _maybe_report(j, row)
                continue
            if valid_form_item_ids is not None and form_item_id not in valid_form_item_ids:
                stats["skipped"] += 1
                _maybe_report(j, row)
                continue
            if assignment_entity_status_id and assignment_entity_status_id not in valid_aes_ids:
                stats["skipped"] += 1
                _maybe_report(j, row)
                continue

            if assignment_entity_status_id:
                existing = existing_by_aes.get((int(assignment_entity_status_id), int(form_item_id)))
            else:
                existing = existing_by_pub.get((int(public_submission_id), int(form_item_id)))

            if not existing and _payload_is_empty_clear(payload):
                stats["skipped"] += 1
                _maybe_report(j, row)
                continue

            try:
                disagg_new = _disagg_data_for_db(payload["disagg_data"])
                prefilled_for_db = FormData._coerce_scalar_text_value(payload["prefilled_value"])
                imputed_for_db = FormData._coerce_scalar_text_value(payload["imputed_value"])
                disagg_type = payload.get("disagg_type")
                if not disagg_type:
                    if isinstance(payload.get("disagg_data"), dict) and payload["disagg_data"].get("mode"):
                        disagg_type = "standard_disagg"
                    elif payload.get("value") not in (None, ""):
                        disagg_type = "simple"
                    elif isinstance(payload.get("disagg_data"), dict) and payload["disagg_data"]:
                        disagg_type = "matrix"
                new_submitted_at = payload["submitted_at"]
            except Exception as e:
                stats["errors"] += 1
                if j < 5 or stats["errors"] <= 3:
                    logger.error("Row %d error: %s", j, e)
                _maybe_report(j, row)
                continue

            # Re-syncing the same period twice (the common case for FDRS/UPR,
            # which re-pull recent years every run) mostly rewrites rows whose
            # values haven't actually changed. Detecting that here skips both
            # the DB write and the ORM attribute-history bookkeeping that would
            # otherwise mark every touched row "dirty" regardless of whether
            # SQLAlchemy ends up emitting a no-op UPDATE for it.
            # submitted_at is not part of this check. FDRS stamps every row with
            # the sync clock, so comparing it would rewrite every existing row
            # and overwrite the previous submitted_at.
            published_same = True
            if existing and payload.get("set_published"):
                published_value, published_disagg, published_source = _published_snapshot_fields(payload)
                published_same = (
                    existing.published_value == published_value
                    and existing.published_disagg_data == published_disagg
                    and existing.published_source == published_source
                    and existing.published_numeric_value == FormData._parse_numeric_string(published_value)
                )
            unchanged = bool(existing) and published_same and (
                existing.value == payload["value"]
                and existing.disagg_data == disagg_new
                and existing.disagg_type == disagg_type
                and bool(existing.data_not_available) == bool(payload["data_not_available"])
                and bool(existing.not_applicable) == bool(payload["not_applicable"])
                and existing.prefilled_value == prefilled_for_db
                and existing.imputed_value == imputed_for_db
            )

            if change_recorder and not unchanged:
                try:
                    change_recorder({
                        "op": "update" if existing else "insert",
                        "aes_id": assignment_entity_status_id,
                        "item_id": form_item_id,
                        "iso3": (row.get("_debug_iso3") or "").strip() or None,
                        "year": (row.get("_debug_year") or "").strip() or None,
                        "kpi": (row.get("_debug_kpi_code") or "").strip() or None,
                        "old_value": getattr(existing, "value", None) if existing else None,
                        "old_disagg": getattr(existing, "disagg_data", None) if existing else None,
                        "new_value": payload.get("value"),
                        "new_disagg": payload.get("disagg_data"),
                        "old_data_not_available": bool(existing.data_not_available) if existing else False,
                        "new_data_not_available": bool(payload["data_not_available"]),
                        "old_not_applicable": bool(existing.not_applicable) if existing else False,
                        "new_not_applicable": bool(payload["not_applicable"]),
                    })
                except Exception:
                    logger.debug("import change recorder failed", exc_info=True)

            if dry_run:
                if existing:
                    stats["unchanged" if unchanged else "updated"] += 1
                else:
                    stats["inserted"] += 1
                _maybe_report(j, row)
                continue

            if unchanged:
                stats["unchanged"] += 1
                _maybe_report(j, row)
                continue

            try:
                disagg_for_db = disagg_new if disagg_new is not None else db.null()

                def _update_existing(target: Any) -> None:
                    target.value = payload["value"]
                    target._sync_numeric_value_from_string()
                    target.disagg_data = disagg_for_db
                    target.disagg_type = disagg_type
                    target.data_not_available = payload["data_not_available"]
                    target.not_applicable = payload["not_applicable"]
                    target.prefilled_value = prefilled_for_db
                    FormData.sync_imputed_numeric_value(target, imputed_for_db)
                    _apply_published_snapshot(target, payload)
                    if new_submitted_at is not None:
                        target.submitted_at = new_submitted_at
                    db.session.add(target)

                if existing:
                    _update_existing(existing)
                    stats["updated"] += 1
                else:
                    entry = FormData(
                        assignment_entity_status_id=assignment_entity_status_id,
                        public_submission_id=public_submission_id,
                        form_item_id=form_item_id,
                        value=payload["value"],
                        disagg_data=disagg_for_db,
                        disagg_type=disagg_type,
                        data_not_available=payload["data_not_available"],
                        not_applicable=payload["not_applicable"],
                        prefilled_value=prefilled_for_db,
                        submitted_at=new_submitted_at,
                    )
                    entry._sync_numeric_value_from_string()
                    FormData.sync_imputed_numeric_value(entry, imputed_for_db)
                    _apply_published_snapshot(entry, payload)
                    # Flush inside a savepoint so a row inserted by another writer
                    # after the chunk prefetch (entry form autosave, a second sync)
                    # cannot abort the whole run on uq_form_data_aes_item; we adopt
                    # the winner's row and update it instead.
                    inserted_ok = True
                    try:
                        with db.session.begin_nested():
                            db.session.add(entry)
                            db.session.flush()
                    except IntegrityError:
                        inserted_ok = False
                        if assignment_entity_status_id:
                            winner = FormData.query.filter_by(
                                assignment_entity_status_id=assignment_entity_status_id,
                                form_item_id=form_item_id,
                            ).first()
                        else:
                            winner = FormData.query.filter_by(
                                public_submission_id=public_submission_id,
                                form_item_id=form_item_id,
                            ).first()
                        if winner is None:
                            raise
                        logger.warning(
                            "form_data row appeared during upsert (aes=%s pub=%s item=%s); updating it instead of inserting",
                            assignment_entity_status_id,
                            public_submission_id,
                            form_item_id,
                        )
                        _update_existing(winner)
                        entry = winner
                    stats["inserted" if inserted_ok else "updated"] += 1
                    if assignment_entity_status_id:
                        existing_by_aes[(int(assignment_entity_status_id), int(form_item_id))] = entry
                    else:
                        existing_by_pub[(int(public_submission_id), int(form_item_id))] = entry
            except Exception as e:
                stats["errors"] += 1
                if j < 5 or stats["errors"] <= 3:
                    logger.error("Row %d error: %s", j, e)

            if batch_size and ((stats["inserted"] + stats["updated"]) % batch_size == 0) and (stats["inserted"] + stats["updated"]) > 0:
                _commit_upsert_and_yield()
            _maybe_report(j, row)

        if not dry_run:
            _commit_and_expunge_chunk()

    if not dry_run and (stats["inserted"] + stats["updated"]) > 0:
        _commit_upsert_and_yield()

    return stats
