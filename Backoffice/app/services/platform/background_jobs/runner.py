"""
Background runner for batch jobs stored in ``ai_jobs`` / ``ai_job_items``.

Goals:
- Jobs continue when the browser closes (non-daemon worker threads).
- Orphan recovery: resume queued work when a worker thread died (app reload, crash).
- Stale detection: fail stuck items/jobs that stopped making progress.
- Cross-worker safety: DB-checked cancellation and PostgreSQL advisory locks.

Per-type policy (TTL, stale window, document hooks) lives in the job-type registry.
This module does not import AI documents or import-job helpers.
"""

from __future__ import annotations

import logging
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional, Sequence

from sqlalchemy import text

from app.services.platform.background_jobs.db import isolated_job_session as _isolated_job_session
from app.services.platform.background_jobs.db import status_str as _status_str
from app.utils.common.datetime_helpers import ensure_utc, utcnow

logger = logging.getLogger(__name__)

_JOB_THREADS_LOCK = threading.Lock()
_JOB_THREADS: dict[str, threading.Thread] = {}

_JOB_CANCEL_EVENTS: dict[str, threading.Event] = {}
_JOB_CANCEL_LOCK = threading.Lock()

_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})
_TERMINAL_ITEM_STATUSES = frozenset({"completed", "failed", "cancelled"})
_ACTIVE_ITEM_STATUSES = frozenset({"queued", "downloading", "processing"})

from app.services.platform.background_jobs.registry import AI_DOCUMENTS_JOB_TTL_SECONDS  # noqa: F401  re-exported

_AI_DOCS_JOB_LOCK_BASE = 950_000_000

# How often run_ai_job's wait loop pings the advisory-lock-holding connection while a
# batch of items is in flight. Keeps that connection from sitting fully idle for the
# whole (potentially long) job, well under typical idle/pool-recycle timeouts.
_LOCK_KEEPALIVE_SECONDS = 60

def _ai_document_job_types() -> frozenset[str]:
    """Job types the AI documents UI resumes. Derived from the registry."""
    from app.services.platform.background_jobs.registry import specs_where

    return frozenset(spec.job_type for spec in specs_where(resumable_in_ai_docs_ui=True))


def _import_job_types() -> frozenset[str]:
    """Import jobs are the ones that share the FDRS stale-window config key."""
    from app.services.platform.background_jobs.registry import iter_specs

    return frozenset(
        spec.job_type
        for spec in iter_specs()
        if spec.stale_config_key == "FDRS_DATA_SYNC_JOB_STALE_SECONDS"
    )


class _RegistryView(frozenset):
    """Read-only view that re-reads the registry on each use.

    ``from runner import AI_DOCUMENTS_JOB_TYPES`` still sees registrations that
    happen after this module loads. ``frozenset`` methods delegate to a fresh set.
    """

    def __new__(cls, loader):
        self = super().__new__(cls)
        object.__setattr__(self, "_loader", loader)
        return self

    def _current(self) -> frozenset:
        return self._loader()

    def __contains__(self, item) -> bool:
        return item in self._current()

    def __iter__(self):
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())

    def __eq__(self, other) -> bool:
        return self._current() == other

    def __hash__(self):  # pragma: no cover - equality view, not a dict key
        return hash(self._current())


# Job types surfaced to the AI documents UI for resume/polling.
AI_DOCUMENTS_JOB_TYPES = _RegistryView(_ai_document_job_types)


def _batch_job_types() -> frozenset[str]:
    return frozenset(set(_ai_document_job_types()) | set(_import_job_types()))


# Shared batch job types using this runner (AI docs + cross-domain imports).
BACKOFFICE_BATCH_JOB_TYPES = _RegistryView(_batch_job_types)


def _stale_seconds_for_job(job) -> int:
    from app.services.platform.background_jobs.registry import get_spec

    spec = get_spec(getattr(job, "job_type", None) or "")
    raw = spec.stale_seconds_default
    if spec.stale_config_key:
        try:
            from flask import current_app

            configured = current_app.config.get(spec.stale_config_key, raw)
            if configured is not None:
                raw = configured
        except Exception:
            raw = spec.stale_seconds_default
    try:
        value = int(raw if raw is not None else spec.stale_seconds_default)
    except (TypeError, ValueError):
        value = int(spec.stale_seconds_default)
    return max(int(spec.stale_min), min(value, int(spec.stale_max)))


def _job_lock_id(job_id: str) -> int:
    """Stable advisory-lock id for *job_id* (namespace clear of digest/RBAC locks)."""
    digest = zlib.crc32(str(job_id).encode("utf-8")) & 0xFFFFFFFF
    return int(_AI_DOCS_JOB_LOCK_BASE + (digest % 49_000_000))


def _get_job_cancel_event(job_id: str) -> threading.Event:
    with _JOB_CANCEL_LOCK:
        ev = _JOB_CANCEL_EVENTS.get(str(job_id))
        if ev is None:
            ev = threading.Event()
            _JOB_CANCEL_EVENTS[str(job_id)] = ev
        return ev


def signal_job_cancel(job_id: str) -> None:
    """Same-process fast-path cancel signal (used by cancel endpoints)."""
    _get_job_cancel_event(str(job_id)).set()


def clear_job_cancel_event(job_id: str) -> None:
    with _JOB_CANCEL_LOCK:
        _JOB_CANCEL_EVENTS.pop(str(job_id), None)


def job_cancel_requested(job_id: str) -> bool:
    """True when cancel was requested in DB or via the in-process Event."""
    job_id = str(job_id)
    if _get_job_cancel_event(job_id).is_set():
        return True
    try:
        with _isolated_job_session() as session:
            from app.models import AIJob

            job = session.get(AIJob, job_id)
            if not job:
                return False
            return _status_str(job.status) == "cancel_requested"
    except Exception as exc:
        logger.debug("job_cancel_requested check failed for %s: %s", job_id, exc)
        return False


@contextmanager
def _job_runner_lock(app, job_id: str) -> Iterator[bool]:
    """Acquire a session advisory lock for running *job_id* (PostgreSQL only)."""
    from app.extensions import db
    from app.utils.database.pg_advisory_lock import release_session_advisory_lock, try_session_advisory_lock

    acquired = False
    lock_id = _job_lock_id(job_id)
    with app.app_context():
        if db.engine.dialect.name == "postgresql":
            acquired = try_session_advisory_lock(db.session, lock_id)
            if not acquired:
                logger.debug("AI job runner lock held elsewhere: job=%s lock=%s", job_id, lock_id)
                yield False
                return
        else:
            acquired = True
        try:
            yield True
        finally:
            if db.engine.dialect.name == "postgresql":
                try:
                    release_session_advisory_lock(db.session, lock_id, acquired=acquired)
                except Exception as exc:
                    logger.debug("AI job runner unlock failed: job=%s err=%s", job_id, exc)


def _touch_lock_connection(job_id: str) -> None:
    """
    Lightweight keepalive query on the *current* app context's session.

    Must be called from within the same outer app context that _job_runner_lock opened
    (i.e. not from inside one of run_ai_job's nested `with app.app_context()` blocks) so
    it lands on the connection actually holding the advisory lock, not a fresh one — a
    long batch would otherwise leave that connection sitting untouched for the whole
    wait, which is the exact situation that can trip an infra-level idle timeout and
    silently drop the lock mid-job.
    """
    from app.extensions import db

    try:
        db.session.execute(text("SELECT 1"))
        db.session.commit()
    except Exception as exc:
        logger.debug("AI job lock keepalive failed: job=%s err=%s", job_id, exc)
        try:
            db.session.rollback()
        except Exception:
            pass


def is_job_thread_alive(job_id: str) -> bool:
    with _JOB_THREADS_LOCK:
        thread = _JOB_THREADS.get(str(job_id))
        return thread is not None and thread.is_alive()


def _job_thread_wrapper(app, job_id: str, target: Callable) -> None:
    current = threading.current_thread()
    try:
        target(app, str(job_id))
    except Exception as exc:
        logger.error("AI job thread crashed: job=%s err=%s", job_id, exc, exc_info=True)
    finally:
        with _JOB_THREADS_LOCK:
            if _JOB_THREADS.get(str(job_id)) is current:
                _JOB_THREADS.pop(str(job_id), None)


def start_ai_job_thread(app, job_id: str, target: Callable) -> None:
    """Start a background job thread when one is not already running for *job_id*."""
    job_id = str(job_id)
    with _JOB_THREADS_LOCK:
        existing = _JOB_THREADS.get(job_id)
        if existing is not None and existing.is_alive():
            return
        thread = threading.Thread(
            target=_job_thread_wrapper,
            args=(app, job_id, target),
            name=f"ai-job-{job_id[:8]}",
            daemon=False,
        )
        _JOB_THREADS[job_id] = thread
        thread.start()
    logger.info("AI job thread started: job=%s", job_id)


def _resolve_concurrency(job, *, config_keys: Sequence[str], default: int) -> int:
    from flask import current_app

    meta = job.meta if isinstance(job.meta, dict) else {}
    raw = meta.get("concurrency")
    if raw is None:
        for key in config_keys:
            if key and current_app.config.get(key) is not None:
                raw = current_app.config.get(key)
                break
    try:
        value = int(raw if raw is not None else default)
    except (TypeError, ValueError):
        value = int(default)
    return max(1, min(value, 4))


def _claim_job_item(item_id: int) -> bool:
    """Atomically claim a queued item before processing."""
    from app.extensions import db
    from app.models import AIJobItem

    updated = (
        db.session.query(AIJobItem)
        .filter(AIJobItem.id == int(item_id), AIJobItem.status == "queued")
        .update({"status": "processing", "error": None}, synchronize_session=False)
    )
    if updated:
        db.session.commit()
        return True
    db.session.rollback()
    return False


def _fail_item_after_crash(item_id: int, exc: BaseException) -> None:
    """Mark an item failed when its processor raised before recording a terminal status."""
    logger.error("AI job item processor raised: item=%s err=%s", item_id, exc, exc_info=exc)
    try:
        with _isolated_job_session() as session:
            from app.models import AIJobItem

            row = session.get(AIJobItem, int(item_id))
            if row and _status_str(row.status) in _ACTIVE_ITEM_STATUSES:
                row.status = "failed"
                row.error = row.error or "Processing failed unexpectedly."
    except Exception:
        logger.exception("Could not mark crashed AI job item failed: item=%s", item_id)


_RESUME_ATTEMPTS_KEY = "_resume_attempts"
DEFAULT_MAX_RESUME_ATTEMPTS = 2


def _resume_orphaned_items(job_id: str, *, max_attempts: int) -> int:
    """Re-queue items left in-flight by a runner that died (recycle, deploy, OOM).

    Called by a runner that already owns the job (PostgreSQL advisory lock held),
    so any ``downloading``/``processing`` item has no live worker. Without this the
    new runner sees no queued work, exits its loop immediately, and finalizes the job
    as "worker stopped unexpectedly" even though only the *previous* worker died.

    Each item may be resumed at most ``max_attempts`` times (counter kept in the item
    payload) so a deterministic crash (e.g. OOM) cannot loop forever. Only for
    idempotent item processors -- see ``run_ai_job(resume_orphaned_items=...)``.
    Returns the number of items re-queued.
    """
    from app.extensions import db
    from app.models import AIJobItem

    requeued = 0
    try:
        items = (
            AIJobItem.query.filter(AIJobItem.job_id == str(job_id))
            .order_by(AIJobItem.item_index)
            .all()
        )
        for item in items:
            if _status_str(item.status) not in ("downloading", "processing"):
                continue
            payload = dict(item.payload or {})
            attempts = int(payload.get(_RESUME_ATTEMPTS_KEY) or 0)
            if attempts >= max_attempts:
                item.status = "failed"
                item.error = (
                    f"Processing was interrupted {attempts + 1} times (worker restarted or "
                    "ran out of memory). Re-run the job."
                )
                continue
            payload[_RESUME_ATTEMPTS_KEY] = attempts + 1
            item.payload = payload  # new dict so JSONB change is detected
            item.status = "queued"
            item.error = None
            requeued += 1
        if requeued or db.session.dirty:
            db.session.commit()
        if requeued:
            logger.warning(
                "Re-queued %s orphaned in-flight item(s) after worker loss: job=%s", requeued, job_id
            )
    except Exception:
        db.session.rollback()
        logger.exception("Could not resume orphaned items: job=%s", job_id)
    return requeued


def _finalize_running_job(job_id: str, *, cancelled: bool) -> None:
    from app.extensions import db
    from app.models import AIJob, AIJobItem

    job = AIJob.query.get(str(job_id))
    if not job:
        return
    if job.status in _TERMINAL_JOB_STATUSES:
        return

    if cancelled or job.status == "cancel_requested" or job_cancel_requested(job_id):
        try:
            (
                db.session.query(AIJobItem)
                .filter(AIJobItem.job_id == str(job_id), AIJobItem.status == "queued")
                .update({"status": "cancelled", "error": None}, synchronize_session=False)
            )
            db.session.commit()
        except Exception as exc:
            logger.debug("AI job cancel item update failed: job=%s err=%s", job_id, exc)
            db.session.rollback()
        job.status = "cancelled"
    else:
        items = job.items or []
        terminal = set(_TERMINAL_ITEM_STATUSES)
        all_terminal = all((it.status in terminal) for it in items)
        # NOTE: all_terminal only means every item *reached* a final state — it says
        # nothing about which one. Must check for "failed" explicitly, or a batch where
        # every single item failed would still get reported to the user as "completed".
        if not all_terminal:
            # Don't leave the unfinished rows "processing" forever: nothing will ever
            # claim them again, and the UI would keep showing them as in flight.
            for it in items:
                if _status_str(it.status) in _ACTIVE_ITEM_STATUSES:
                    it.status = "failed"
                    it.error = it.error or _STALE_ITEM_ERROR
            job.status = "failed"
            job.error = job.error or "Processing did not finish for all items (worker stopped unexpectedly)."
        elif any(_status_str(it.status) == "failed" for it in items):
            job.status = "failed"
            job.error = job.error or "One or more items failed."
        else:
            job.status = "completed"

    job.finished_at = utcnow()
    db.session.commit()
    logger.info("AI job finished: job=%s status=%s", job_id, job.status)


def run_ai_job(
    app,
    job_id: str,
    item_processor: Callable,
    *,
    concurrency_config_keys: Optional[Sequence[str]] = None,
    default_concurrency: Optional[int] = None,
    stagger_seconds: float = 0,
    resume_orphaned_items: bool = False,
    max_resume_attempts: int = DEFAULT_MAX_RESUME_ATTEMPTS,
) -> None:
    """
    Generic background runner for batch jobs.

    *item_processor* signature: ``(app, *, job_id: str, item_id: int) -> None``

    Concurrency comes from the arguments when they are passed, otherwise from
    the job type's spec. Unregistered types keep the historical AI-docs default.

    *resume_orphaned_items*: when this runner starts and finds items still
    ``downloading``/``processing`` (a previous runner died mid-item), re-queue them
    (up to *max_resume_attempts* each) instead of failing the job. Only enable for
    idempotent processors.
    """
    job_id = str(job_id)
    with _job_runner_lock(app, job_id) as acquired:
        if not acquired:
            return

        with app.app_context():
            from app.extensions import db
            from app.models import AIJob

            job = AIJob.query.get(job_id)
            if not job:
                return
            if job.status in _TERMINAL_JOB_STATUSES:
                return
            job.status = "running"
            job.started_at = job.started_at or utcnow()
            db.session.commit()
            if resume_orphaned_items and not job_cancel_requested(job_id):
                _resume_orphaned_items(job_id, max_attempts=max(0, int(max_resume_attempts)))
            from app.services.platform.background_jobs.registry import get_spec, is_registered

            spec = get_spec(job.job_type)
            registered = is_registered(job.job_type)
            keys = concurrency_config_keys
            if keys is None:
                keys = spec.concurrency_config_keys if registered else ("AI_DOCS_REPROCESS_CONCURRENCY",)
            fallback = default_concurrency
            if fallback is None:
                fallback = spec.default_concurrency if registered else 1
            concurrency = _resolve_concurrency(
                job,
                config_keys=keys,
                default=int(fallback),
            )

        try:
            while not job_cancel_requested(job_id):
                with app.app_context():
                    from app.models import AIJob

                    job = AIJob.query.get(job_id)
                    if not job or job.status in _TERMINAL_JOB_STATUSES:
                        break
                    queued_ids = [
                        int(it.id)
                        for it in (job.items or [])
                        if _status_str(it.status) == "queued"
                    ]

                if not queued_ids:
                    break

                # Claim at most *concurrency* items per batch. _claim_job_item flips status to
                # "processing" immediately, so claiming the entire queue in one go makes every
                # row look in-flight in the UI even though the pool only runs concurrency workers.
                batch_ids = queued_ids[:concurrency]

                with ThreadPoolExecutor(max_workers=concurrency) as pool:
                    futures = []
                    future_items = {}
                    for item_id in batch_ids:
                        if job_cancel_requested(job_id):
                            break
                        if not _claim_job_item(item_id):
                            continue
                        future = pool.submit(item_processor, app, job_id=job_id, item_id=int(item_id))
                        futures.append(future)
                        future_items[future] = int(item_id)
                        if stagger_seconds > 0:
                            time.sleep(stagger_seconds)

                    # Wait for the batch in slices (instead of a plain as_completed/pool-exit
                    # block) so we can ping the lock-holding connection periodically — see
                    # _touch_lock_connection.
                    pending = set(futures)
                    while pending:
                        _done, pending = wait_futures(pending, timeout=_LOCK_KEEPALIVE_SECONDS)
                        if pending:
                            _touch_lock_connection(job_id)

                    for future, done_item_id in future_items.items():
                        crash = future.exception()
                        if crash is not None:
                            _fail_item_after_crash(done_item_id, crash)

            _finalize_running_job(job_id, cancelled=job_cancel_requested(job_id))
        except Exception as exc:
            logger.error("AI job failed: job=%s err=%s", job_id, exc, exc_info=True)
            with app.app_context():
                from app.extensions import db
                from app.models import AIJob

                job = AIJob.query.get(job_id)
                if job and job.status not in _TERMINAL_JOB_STATUSES:
                    job.status = "failed"
                    job.error = job.error or "Processing failed."
                    job.finished_at = utcnow()
                    db.session.commit()
        finally:
            clear_job_cancel_event(job_id)


def cleanup_expired_ai_document_jobs(now_ts: Optional[float] = None) -> None:
    """Delete finished jobs past their registered TTL.

    The name is historical. Every registered type is cleaned, not only AI documents.
    """
    from app.services.platform.background_jobs.cleanup import cleanup_expired_jobs

    cleanup_expired_jobs(now_ts)


def _maybe_cleanup_expired_jobs() -> None:
    from app.services.platform.background_jobs.cleanup import maybe_cleanup_expired_jobs

    maybe_cleanup_expired_jobs()


def _item_last_activity(item, spec) -> Optional[object]:
    """Latest progress signal for an in-flight item, plus the spec's activity hook."""
    latest = ensure_utc(getattr(item, "updated_at", None) or getattr(item, "created_at", None))
    if spec.item_activity is None:
        return latest
    try:
        extra = spec.item_activity(item)
    except Exception:
        logger.debug("item_activity hook failed", exc_info=True)
        return latest
    extra = ensure_utc(extra) if extra is not None else None
    if extra and (latest is None or extra > latest):
        latest = extra
    return latest


def _latest_item_activity(job) -> Optional[object]:
    from app.services.platform.background_jobs.registry import get_spec

    spec = get_spec(getattr(job, "job_type", None) or "")
    latest = ensure_utc(job.started_at or job.created_at)
    for item in job.items or []:
        touched = _item_last_activity(item, spec)
        if touched and (latest is None or touched > latest):
            latest = touched
    return latest


def _latest_job_activity(job) -> Optional[object]:
    """Latest activity timestamp for stale detection (items + optional meta heartbeat)."""
    from app.services.platform.background_jobs.registry import get_spec

    latest = ensure_utc(_latest_item_activity(job))
    spec = get_spec(getattr(job, "job_type", None) or "")
    if not spec.heartbeat_in_meta:
        return latest
    meta = job.meta if isinstance(job.meta, dict) else {}
    updated_ts = meta.get("updated_ts")
    if updated_ts is None:
        return latest
    try:
        meta_dt = datetime.fromtimestamp(float(updated_ts), tz=timezone.utc)
        if latest is None or meta_dt > latest:
            latest = meta_dt
    except (TypeError, ValueError, OSError):
        pass
    return latest


def _finalize_job_status(job) -> None:
    from app.extensions import db

    items = job.items or []
    if not items:
        if job.status not in _TERMINAL_JOB_STATUSES:
            job.status = "failed"
            job.error = job.error or "Job has no items."
            job.finished_at = utcnow()
            db.session.commit()
        return

    if not all((it.status in _TERMINAL_ITEM_STATUSES) for it in items):
        return

    if job.status in _TERMINAL_JOB_STATUSES:
        return

    if job.status == "cancel_requested":
        job.status = "cancelled"
    elif any(it.status == "failed" for it in items):
        job.status = "failed"
        job.error = job.error or "One or more items failed."
    else:
        job.status = "completed"
    job.finished_at = utcnow()
    db.session.commit()
    logger.info("AI job finalized: job=%s status=%s", job.id, job.status)


_STALE_ITEM_ERROR = "Processing interrupted (worker stopped). Re-run import or reprocess."
_HUNG_ITEM_ERROR = "Processing stalled (no progress). Re-run import or reprocess."
_ABANDONED_JOB_ERROR = (
    "The background worker stopped responding (likely after an app restart). Re-run the job."
)


def _fail_linked_in_progress_document(item, error: str) -> None:
    """Run the job type's abandon hook (AI documents fail the linked row)."""
    from app.services.platform.background_jobs.registry import get_spec

    job = getattr(item, "job", None)
    spec = get_spec(getattr(job, "job_type", None) or "")
    if spec.on_item_abandoned is None:
        return
    try:
        spec.on_item_abandoned(item, error)
    except Exception:
        logger.debug("on_item_abandoned hook failed", exc_info=True)


def _abandon_remaining_ai_job(job, *, reason: str) -> bool:
    from app.extensions import db

    try:
        for item in job.items or []:
            if _status_str(item.status) in _ACTIVE_ITEM_STATUSES:
                item.status = "failed"
                item.error = _STALE_ITEM_ERROR
                _fail_linked_in_progress_document(item, item.error)
        job.status = "failed"
        job.error = reason
        job.finished_at = utcnow()
        db.session.commit()
        logger.warning("Abandoned stale AI job: job=%s", job.id)
        return True
    except Exception as exc:
        db.session.rollback()
        logger.debug("Stale AI job abandon failed: %s", exc)
        return False


def _recover_stuck_job_items(job, *, stale_seconds: int) -> bool:
    """
    Fail in-flight items that have stopped making progress.

    A live worker thread no longer pins items as ``processing`` forever. Live
    threads still get a longer grace window so a large download/embed is not
    failed after a few minutes — but days-old hung workers are recovered.
    Document ``processing_heartbeat_at`` counts as progress when the current
    run is still pending/processing.
    """
    from app.extensions import db
    from app.services.platform.background_jobs.registry import get_spec

    spec = get_spec(getattr(job, "job_type", None) or "")
    thread_alive = is_job_thread_alive(str(job.id))
    # Hung-but-alive workers: use the same hard window as job abandon.
    effective_seconds = max(int(stale_seconds) * 10, 1800) if thread_alive else int(stale_seconds)
    cutoff = utcnow() - timedelta(seconds=effective_seconds)
    changed = False
    recovered_in_flight = False
    error = _HUNG_ITEM_ERROR if thread_alive else _STALE_ITEM_ERROR

    for item in job.items or []:
        if _status_str(item.status) not in ("downloading", "processing"):
            continue
        touched = _item_last_activity(item, spec)
        if touched and touched > cutoff:
            continue
        item.status = "failed"
        item.error = error
        _fail_linked_in_progress_document(item, error)
        changed = True
        recovered_in_flight = True

    if recovered_in_flight and thread_alive:
        # The hung runner still holds the job lock, so leftover queued items
        # will never be claimed. Fail them so the job can finalize.
        for item in job.items or []:
            if _status_str(item.status) == "queued":
                item.status = "failed"
                item.error = _HUNG_ITEM_ERROR
                _fail_linked_in_progress_document(item, _HUNG_ITEM_ERROR)
                changed = True

    if changed:
        db.session.commit()
        logger.warning(
            "Recovered stuck AI job items: job=%s thread_alive=%s",
            job.id,
            thread_alive,
        )
    return changed


def reconcile_stale_ai_job(job_id: str) -> bool:
    """
    Recover stuck items, finalize finished jobs, or abandon hopelessly idle jobs.

    Returns True when the job was moved to a terminal status.
    """
    from app.models import AIJob

    job = AIJob.query.get(str(job_id))
    if not job:
        return False
    if _status_str(job.status) in _TERMINAL_JOB_STATUSES:
        return False

    stale_seconds = _stale_seconds_for_job(job)
    abandon_seconds = max(stale_seconds * 10, 1800)

    _recover_stuck_job_items(job, stale_seconds=stale_seconds)
    job = AIJob.query.get(str(job_id))
    if not job or _status_str(job.status) in _TERMINAL_JOB_STATUSES:
        return job is not None and _status_str(job.status) in _TERMINAL_JOB_STATUSES

    items = job.items or []
    has_pending = any((_status_str(it.status) in _ACTIVE_ITEM_STATUSES) for it in items)
    if not has_pending:
        _finalize_job_status(job)
        job = AIJob.query.get(str(job_id))
        return bool(job and _status_str(job.status) in _TERMINAL_JOB_STATUSES)

    last_activity = ensure_utc(_latest_job_activity(job) or job.created_at)
    activity_is_fresh = bool(
        last_activity and last_activity > utcnow() - timedelta(seconds=abandon_seconds)
    )

    if is_job_thread_alive(str(job.id)):
        if activity_is_fresh:
            return False
        return _abandon_remaining_ai_job(job, reason=_ABANDONED_JOB_ERROR)

    if activity_is_fresh:
        # Worker thread may have died recently — caller can resume queued work.
        return False

    return _abandon_remaining_ai_job(job, reason=_ABANDONED_JOB_ERROR)


def ensure_ai_job_running(app, job_id: str, target: Callable) -> None:
    """
    Reconcile stale state, finalize finished jobs, and resume orphaned runners.

    Safe to call from status polling endpoints and page load.
    """
    from app.extensions import db
    from app.models import AIJob

    job_id = str(job_id)
    _maybe_cleanup_expired_jobs()
    reconcile_stale_ai_job(job_id)

    job = AIJob.query.get(job_id)
    if not job:
        return
    if job.status in _TERMINAL_JOB_STATUSES:
        return

    has_pending = any((it.status in _ACTIVE_ITEM_STATUSES) for it in (job.items or []))
    if not has_pending:
        _finalize_job_status(job)
        return

    if job.status == "queued":
        job.status = "running"
        job.started_at = job.started_at or utcnow()
        db.session.commit()

    if is_job_thread_alive(job_id):
        return

    start_ai_job_thread(app, job_id, target)


def get_active_ai_document_jobs_for_user(user_id: int) -> list[dict]:
    """Return non-terminal AI document jobs owned by *user_id* (for UI resume)."""
    from app.models import AIJob

    if not user_id:
        return []

    jobs = (
        AIJob.query.filter(
            AIJob.user_id == int(user_id),
            AIJob.job_type.in_(tuple(AI_DOCUMENTS_JOB_TYPES)),
            AIJob.status.in_(("queued", "running", "cancel_requested")),
        )
        .order_by(AIJob.created_at.desc())
        .all()
    )

    out: list[dict] = []
    for job in jobs:
        items = job.items or []
        completed = sum(1 for it in items if it.status == "completed")
        failed = sum(1 for it in items if it.status == "failed")
        cancelled = sum(1 for it in items if it.status == "cancelled")
        in_progress = sum(1 for it in items if it.status in _ACTIVE_ITEM_STATUSES)
        out.append(
            {
                "job_id": str(job.id),
                "job_type": job.job_type,
                "status": job.status,
                "total_items": int(job.total_items or 0),
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "counts": {
                    "completed": completed,
                    "failed": failed,
                    "cancelled": cancelled,
                    "in_progress": in_progress,
                },
            }
        )
    return out
