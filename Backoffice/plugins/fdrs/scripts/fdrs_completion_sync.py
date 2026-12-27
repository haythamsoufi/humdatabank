"""Refresh stored assignment completion rates after an FDRS sync.

FDRS import writes ``form_data``, document rows, and workflow status. The
dashboard and assignment lists read ``assignment_entity_status.completion_rate``,
which those writes previously left unchanged until someone opened the form.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set

logger = logging.getLogger(__name__)


def assignment_ids_for_completion_refresh(
    *,
    assignment_rows: Optional[Sequence[Dict[str, Any]]] = None,
    import_rows: Optional[Sequence[Dict[str, Any]]] = None,
    years: Optional[Iterable[Any]] = None,
) -> List[int]:
    """AES ids whose stored completion rate this sync should recompute.

    A data-api sync covers every country assignment in the requested years, so a
    later template change or a previous stale rate is corrected even when that
    country's form_data did not change. File imports only touch the assignment
    ids present on the imported rows.
    """
    ids: Set[int] = set()
    if assignment_rows:
        from fdrs_documents_sync import scoped_fdrs_assignment_ids

        ids.update(scoped_fdrs_assignment_ids(assignment_rows, years))
    for row in import_rows or []:
        raw = row.get("assignment_entity_status_id")
        if raw is None or str(raw).strip() == "":
            continue
        try:
            ids.add(int(raw))
        except (TypeError, ValueError):
            continue
    return sorted(ids)


def refresh_fdrs_completion_rates(
    aes_ids: Sequence[int],
    *,
    dry_run: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_start_pct: float = 96.5,
    progress_end_pct: float = 98.0,
    refresh_fn: Optional[Callable[[int], float]] = None,
) -> Dict[str, int]:
    """Recompute and persist completion_rate for each assignment id."""
    stats = {
        "completion_refreshed": 0,
        "completion_changed": 0,
        "completion_errors": 0,
    }
    ids = [int(aes_id) for aes_id in aes_ids]
    total = len(ids)
    if dry_run or not ids:
        return stats

    from app.extensions import db
    from app.models.assignments import AssignmentEntityStatus
    from app.services.assignments.completion_service import AssignmentCompletionService
    from plugins.fdrs.scripts_path import ensure_fdrs_scripts_in_path

    ensure_fdrs_scripts_in_path()
    from form_row_upsert import ImportRowsCancelled

    refresh = refresh_fn or (
        lambda aes_id: AssignmentCompletionService.refresh_and_persist(aes_id, log_refresh=False)
    )
    span = max(0.0, float(progress_end_pct) - float(progress_start_pct))
    batch_size = 40
    progress_every = 40

    def _progress(current: int) -> None:
        if cancel_check and cancel_check():
            raise ImportRowsCancelled()
        if not progress_cb:
            return
        percent = progress_start_pct + (span * (current / total) if total else span)
        progress_cb(
            {
                "stage": "completion",
                "message": f"Updating completion rates ({current}/{total})...",
                "current": current,
                "total": total,
                "percent": percent,
            }
        )

    def _refresh_one(aes_id: int) -> None:
        aes = db.session.get(AssignmentEntityStatus, aes_id)
        previous = None
        if aes is not None and aes.completion_rate is not None:
            previous = float(aes.completion_rate)
        rate = float(refresh(aes_id))
        stats["completion_refreshed"] += 1
        if previous is None or round(previous, 1) != round(rate, 1):
            stats["completion_changed"] += 1

    def _refresh_ids(batch: List[int]) -> None:
        refreshed_before = stats["completion_refreshed"]
        changed_before = stats["completion_changed"]
        try:
            for aes_id in batch:
                if cancel_check and cancel_check():
                    raise ImportRowsCancelled()
                _refresh_one(aes_id)
            db.session.commit()
        except ImportRowsCancelled:
            db.session.rollback()
            raise
        except Exception:
            db.session.rollback()
            stats["completion_refreshed"] = refreshed_before
            stats["completion_changed"] = changed_before
            for aes_id in batch:
                try:
                    if cancel_check and cancel_check():
                        raise ImportRowsCancelled()
                    _refresh_one(aes_id)
                    db.session.commit()
                except ImportRowsCancelled:
                    db.session.rollback()
                    raise
                except Exception as exc:
                    stats["completion_errors"] += 1
                    logger.error(
                        "FDRS completion refresh failed for aes_id=%s: %s",
                        aes_id,
                        exc,
                        exc_info=True,
                    )
                    try:
                        db.session.rollback()
                    except Exception:
                        logger.debug("rollback after completion refresh failure failed", exc_info=True)

    _progress(0)
    batch: List[int] = []
    done = 0
    for aes_id in ids:
        batch.append(aes_id)
        if len(batch) < batch_size and done + len(batch) < total:
            continue
        _refresh_ids(batch)
        done += len(batch)
        batch = []
        if done == total or done % progress_every == 0:
            _progress(done)
        time.sleep(0)
    logger.info(
        "FDRS completion rates: refreshed=%s changed=%s errors=%s planned=%s",
        stats["completion_refreshed"],
        stats["completion_changed"],
        stats["completion_errors"],
        total,
    )
    return stats
