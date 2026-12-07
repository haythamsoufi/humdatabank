"""Registry of background job types.

Each ``job_type`` string stored on ``ai_jobs`` has one spec: how long finished
rows are kept, when a quiet job is stale, which callable resumes it, and the
hooks the generic runner uses instead of AI-document special cases.

Unknown types get a safe default (short stale window, never auto-deleted,
never auto-resumed) and log one warning.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Optional

logger = logging.getLogger(__name__)

AI_DOCUMENTS_JOB_TTL_SECONDS = 6 * 60 * 60
IMPORT_JOB_TTL_SECONDS = 6 * 60 * 60
ASSIGNMENT_NOTIFY_TTL_SECONDS = 30 * 24 * 60 * 60
EMERGENCY_OPS_JOB_TTL_SECONDS = 7 * 24 * 60 * 60

ACTIVE_JOB_STATUSES = ("queued", "running", "cancel_requested")
TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})


@dataclass(frozen=True)
class JobTypeSpec:
    """Behavior for one ``job_type``.

    ``runner`` is ``(app, job_id) -> None``. ``None`` means the work does not
    use the shared runner (for example a daemon thread) and must not be
    auto-resumed.

    ``plugin_id`` set: the resume sweep skips the type while that plugin is
    inactive. Cleanup and stale handling still run.

    ``ttl_seconds`` ``None`` means finished rows are never auto-deleted.
    """

    job_type: str
    domain: str
    plugin_id: Optional[str] = None
    runner: Optional[Callable[..., None]] = None
    ttl_seconds: Optional[int] = None
    stale_seconds_default: int = 180
    stale_config_key: Optional[str] = None
    stale_min: int = 60
    stale_max: int = 3600
    concurrency_config_keys: tuple[str, ...] = ()
    default_concurrency: int = 1
    heartbeat_in_meta: bool = False
    resumable_in_ai_docs_ui: bool = False
    on_cleanup: Optional[Callable[[Any], None]] = None
    item_activity: Optional[Callable[[Any], Any]] = None
    on_item_abandoned: Optional[Callable[..., None]] = None


# Alias used by the plugin hook so callers do not need two names.
BackgroundJobType = JobTypeSpec

_REGISTRY: dict[str, JobTypeSpec] = {}
_WARNED_UNKNOWN: set[str] = set()
_registry_lock = threading.Lock()
_core_ready = False
_core_lock = threading.Lock()


def register_job_type(spec: JobTypeSpec, *, replace: bool = False) -> None:
    """Register *spec*. A second registration of the same type raises unless *replace*."""
    if not isinstance(spec, JobTypeSpec):
        raise TypeError(f"Expected JobTypeSpec, got {type(spec).__name__}")
    if not spec.job_type:
        raise ValueError("job_type is required")
    with _registry_lock:
        existing = _REGISTRY.get(spec.job_type)
        if existing is not None and not replace:
            raise ValueError(f"Background job type already registered: {spec.job_type}")
        _REGISTRY[spec.job_type] = spec
        _WARNED_UNKNOWN.discard(spec.job_type)


def unregister_plugin_job_types(plugin_id: str) -> None:
    """Drop specs owned by *plugin_id* so a plugin reload can register them again."""
    with _registry_lock:
        for job_type, spec in list(_REGISTRY.items()):
            if spec.plugin_id == plugin_id:
                _REGISTRY.pop(job_type, None)


def is_registered(job_type: str) -> bool:
    ensure_core_job_types()
    return str(job_type) in _REGISTRY


def registered_job_types() -> frozenset[str]:
    ensure_core_job_types()
    return frozenset(_REGISTRY)


def get_spec(job_type: str) -> JobTypeSpec:
    """Return the spec for *job_type*, or a safe default when nothing registered it."""
    ensure_core_job_types()
    key = str(job_type or "")
    spec = _REGISTRY.get(key)
    if spec is not None:
        return spec
    if key and key not in _WARNED_UNKNOWN:
        _WARNED_UNKNOWN.add(key)
        logger.warning("No background job spec registered for %s; using safe defaults", key)
    return JobTypeSpec(job_type=key or "unknown", domain="unknown", runner=None, ttl_seconds=None)


def specs_where(**flags: Any) -> list[JobTypeSpec]:
    """Specs whose fields equal every keyword (for example ``resumable_in_ai_docs_ui=True``)."""
    ensure_core_job_types()
    out: list[JobTypeSpec] = []
    for spec in _REGISTRY.values():
        if all(getattr(spec, name) == value for name, value in flags.items()):
            out.append(spec)
    return out


def iter_specs() -> Iterator[JobTypeSpec]:
    ensure_core_job_types()
    yield from list(_REGISTRY.values())


def ensure_core_job_types() -> None:
    """Register AI-document and assignment-notification specs. Idempotent.

    Plugin-owned types are registered by ``PluginManager`` from
    ``BasePlugin.get_background_job_types``, not here. Core must not import
    ``plugins.*``.
    """
    global _core_ready
    if _core_ready:
        return
    with _core_lock:
        if _core_ready:
            return
        # Set before the imports so a spec hook that looks a type up cannot recurse.
        _core_ready = True
        try:
            from app.services.ai.background_job_types import register_ai_document_job_types
            from app.services.notification.assignment_notification_jobs import (
                register_assignment_notification_job_type,
            )

            register_ai_document_job_types()
            register_assignment_notification_job_type()
        except Exception:
            _core_ready = False
            raise


def reset_registry_for_tests() -> None:
    """Clear registrations. Tests that need a known set call this, then re-register."""
    global _core_ready
    with _registry_lock:
        _REGISTRY.clear()
        _WARNED_UNKNOWN.clear()
    _core_ready = False
