"""Privacy controls for persisted AI reasoning traces and tool-usage rows.

``ai_reasoning_traces`` and ``ai_tool_usage`` used to store the full user query and complete tool
outputs (which include country-scoped form values) indefinitely. This module is the one place that
decides what is persisted, who may see raw payloads, and when payloads are purged.

Config:

- ``AI_TRACE_STORE_MODE``               ``redacted`` (default) | ``full`` | ``minimal``
    - ``redacted``: text is masked with the DLP patterns (e-mail, phone, tokens, IBAN, cards, secrets)
      and structured payloads pass through ``redact_payload_for_storage`` (sensitive keys, size caps).
    - ``minimal``: queries/answers are redacted and tool inputs/outputs are replaced by a shape summary.
    - ``full``: legacy behaviour (no redaction) - not recommended.
- ``AI_TRACE_RETENTION_DAYS``           purge trace content older than N days      (default 90, 0 = keep)
- ``AI_TOOL_USAGE_PAYLOAD_RETENTION_DAYS`` null tool input/output older than N days  (default 30, 0 = keep)
- ``AI_TRACE_RAW_OUTPUT_PERMISSION``    RBAC permission that may view raw step observations / tool output in the
                                        admin trace viewer (default: system managers only)
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict, Optional

from flask import current_app
from sqlalchemy import null, or_

logger = logging.getLogger(__name__)

MODE_REDACTED = "redacted"
MODE_FULL = "full"
MODE_MINIMAL = "minimal"

PURGED_TEXT = "[purged]"


def _config(name: str, default: Any) -> Any:
    try:
        value = current_app.config.get(name)
    except Exception:
        value = None
    return default if value in (None, "") else value


def store_mode() -> str:
    mode = str(_config("AI_TRACE_STORE_MODE", MODE_REDACTED)).strip().lower()
    return mode if mode in {MODE_REDACTED, MODE_FULL, MODE_MINIMAL} else MODE_REDACTED


def _days(name: str, default: int) -> int:
    try:
        return max(0, int(_config(name, default)))
    except (TypeError, ValueError):
        return default


def redact_text(value: Optional[str], *, max_length: int = 20000) -> Optional[str]:
    """Mask DLP-detectable spans in free text stored on a trace (query, answer, error)."""
    if value is None or store_mode() == MODE_FULL:
        return value
    from app.services.ai.chat.dlp import mask_sensitive_text

    text = mask_sensitive_text(str(value))
    if len(text) > max_length:
        text = text[:max_length] + "…"
    return text


def _redact_strings(value: Any, depth: int = 0) -> Any:
    from app.services.ai.chat.dlp import mask_sensitive_text

    if isinstance(value, str):
        return mask_sensitive_text(value)
    if depth > 8:
        return value
    if isinstance(value, dict):
        return {k: _redact_strings(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_strings(v, depth + 1) for v in value]
    return value


def _shape(value: Any, depth: int = 0) -> Any:
    if isinstance(value, dict):
        if depth >= 2:
            return {"_keys": len(value)}
        return {str(k): _shape(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)):
        return {"_items": len(value)}
    if isinstance(value, str):
        return {"_chars": len(value)}
    return type(value).__name__ if value is not None else None


def redact_payload(value: Any, *, max_bytes: int = 60_000) -> Any:
    """Structured payload (tool input/output, reasoning steps) as it may be persisted."""
    mode = store_mode()
    if mode == MODE_FULL or value is None:
        return value
    if mode == MODE_MINIMAL:
        return _shape(value)
    from app.utils.security.logging_security import redact_payload_for_storage

    return _redact_strings(redact_payload_for_storage(value, max_bytes=max_bytes))


def redact_tool_input(value: Any) -> Any:
    return redact_payload(value, max_bytes=20_000)


def redact_tool_output(value: Any) -> Any:
    return redact_payload(value)


def redact_trace_steps(steps: Any) -> Any:
    """Reasoning steps: thought text, action inputs and observations are all redacted."""
    if store_mode() == MODE_FULL or not isinstance(steps, list):
        return steps
    out = []
    for step in steps:
        if not isinstance(step, dict):
            out.append(step)
            continue
        cleaned: Dict[str, Any] = dict(step)
        for key in ("thought", "reasoning"):
            if isinstance(cleaned.get(key), str):
                cleaned[key] = redact_text(cleaned[key], max_length=4000)
        if "action_input" in cleaned:
            cleaned["action_input"] = redact_tool_input(cleaned["action_input"])
        if "observation" in cleaned:
            cleaned["observation"] = redact_tool_output(cleaned["observation"])
        out.append(cleaned)
    return out


def can_view_raw_tool_output(user: Any) -> bool:
    """Raw ``tool_output`` may contain country-scoped values; only AI managers see it."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    try:
        from app.services.organization.authorization_service import AuthorizationService

        if AuthorizationService.is_system_manager(user):
            return True
        perm = str(_config("AI_TRACE_RAW_OUTPUT_PERMISSION", "")).strip()
        return bool(perm) and bool(AuthorizationService.has_rbac_permission(user, perm))
    except Exception as exc:
        logger.debug("can_view_raw_tool_output failed (denying): %s", exc)
        return False


def strip_raw_outputs(trace_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Replace step observations in a serialized trace with a summary for viewers without raw access."""
    out = dict(trace_dict)
    steps = out.get("steps")
    if isinstance(steps, list):
        cleaned = []
        for step in steps:
            if isinstance(step, dict) and "observation" in step:
                step = dict(step)
                summary = step.get("observation_summary")
                step["observation"] = {"redacted": True, **({"summary": summary} if summary else {})}
            cleaned.append(step)
        out["steps"] = cleaned
    return out


def run_batched_purge(
    process_batch,
    *,
    batch_size: int,
    max_batches: int,
    max_seconds: float,
    clock=None,
) -> Dict[str, Any]:
    """Call ``process_batch()`` repeatedly until the backlog is drained or a cap is hit.

    ``process_batch`` handles at most ``batch_size`` rows and returns how many it processed. The
    loop stops when a batch comes back smaller than ``batch_size`` (drained), after
    ``max_batches`` iterations, or once ``max_seconds`` elapsed - whichever is first - so a large
    backlog can never turn one scheduler tick into an unbounded job.

    Returns ``{"processed", "batches", "drained"}``; ``drained`` is False when a cap stopped the loop
    while the last batch was still full (a backlog likely remains).
    """
    import time as _time

    now = clock or _time.monotonic
    started = now()
    processed = 0
    batches = 0
    drained = False
    while batches < max(1, int(max_batches)):
        n = int(process_batch() or 0)
        batches += 1
        processed += n
        if n < batch_size:
            drained = True
            break
        if (now() - started) >= float(max_seconds):
            break
    return {"processed": processed, "batches": batches, "drained": drained}


def purge_expired_trace_content(
    *,
    dry_run: bool = False,
    batch_size: int = 500,
    max_batches: int = 200,
    max_seconds: float = 120.0,
) -> Dict[str, int]:
    """Scrub old trace/tool-usage content while keeping the analytics columns (cost, status, timings).

    Work is done in committed batches of ``batch_size`` and repeated until fewer than ``batch_size``
    rows remain (AI-11): a single batch per run used to leave a permanent backlog whenever more than
    ``batch_size`` rows expired between runs. ``max_batches`` / ``max_seconds`` bound one run; when a
    cap stops the loop early a WARNING with the remaining backlog is logged and the next run continues.
    """
    from app.extensions import db
    from app.models import AIReasoningTrace, AIToolUsage
    from app.utils.common.datetime_helpers import utcnow

    batch_size = max(1, int(batch_size))
    stats = {"traces_scrubbed": 0, "tool_usage_scrubbed": 0, "batches": 0, "backlog": 0}
    now = utcnow()
    import time as _time

    deadline = _time.monotonic() + float(max_seconds)

    def _remaining_seconds() -> float:
        return max(0.0, deadline - _time.monotonic())

    trace_days = _days("AI_TRACE_RETENTION_DAYS", 90)
    trace_cutoff = now - timedelta(days=trace_days) if trace_days > 0 else None
    usage_days = _days("AI_TOOL_USAGE_PAYLOAD_RETENTION_DAYS", 30)
    usage_cutoff = now - timedelta(days=usage_days) if usage_days > 0 else None

    def _trace_query():
        return db.session.query(AIReasoningTrace).filter(
            AIReasoningTrace.created_at < trace_cutoff, AIReasoningTrace.query != PURGED_TEXT
        )

    def _usage_query():
        return db.session.query(AIToolUsage).filter(
            AIToolUsage.created_at < usage_cutoff,
            or_(
                AIToolUsage.tool_input.isnot(None),
                AIToolUsage.tool_output.isnot(None),
                AIToolUsage.error_message.isnot(None),
            ),
        )

    if dry_run:
        # Report only: nothing changes, so looping would never terminate - count instead.
        if trace_cutoff is not None:
            stats["traces_scrubbed"] = _trace_query().count()
        if usage_cutoff is not None:
            stats["tool_usage_scrubbed"] = _usage_query().count()
        return stats

    def _trace_batch() -> int:
        rows = _trace_query().order_by(AIReasoningTrace.id).limit(batch_size).all()
        for trace in rows:
            trace.query = PURGED_TEXT
            trace.original_query = None
            trace.final_answer = None
            trace.steps = []
            trace.output_payloads = None
            trace.progress_steps = None
            trace.error_message = None
            trace.llm_quality_reasoning = None
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        return len(rows)

    def _usage_batch() -> int:
        ids = [r[0] for r in _usage_query().with_entities(AIToolUsage.id).order_by(AIToolUsage.id).limit(batch_size).all()]
        if not ids:
            return 0
        try:
            db.session.query(AIToolUsage).filter(AIToolUsage.id.in_(ids)).update(
                {AIToolUsage.tool_input: null(), AIToolUsage.tool_output: null(), AIToolUsage.error_message: None},
                synchronize_session=False,
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        return len(ids)

    if trace_cutoff is not None:
        result = run_batched_purge(
            _trace_batch, batch_size=batch_size, max_batches=max_batches, max_seconds=_remaining_seconds()
        )
        stats["traces_scrubbed"] = result["processed"]
        stats["batches"] += result["batches"]
    if usage_cutoff is not None:
        result = run_batched_purge(
            _usage_batch, batch_size=batch_size, max_batches=max_batches, max_seconds=_remaining_seconds()
        )
        stats["tool_usage_scrubbed"] = result["processed"]
        stats["batches"] += result["batches"]

    # Backlog line: cheap COUNTs only when a cap may have stopped us early.
    try:
        backlog = 0
        if trace_cutoff is not None:
            backlog += _trace_query().count()
        if usage_cutoff is not None:
            backlog += _usage_query().count()
        stats["backlog"] = backlog
        if backlog:
            logger.warning(
                "AI trace purge stopped with a backlog: remaining=%s scrubbed_traces=%s scrubbed_tool_usage=%s "
                "batches=%s (will continue on the next run)",
                backlog, stats["traces_scrubbed"], stats["tool_usage_scrubbed"], stats["batches"],
            )
        else:
            logger.info(
                "AI trace purge complete: traces=%s tool_usage=%s batches=%s",
                stats["traces_scrubbed"], stats["tool_usage_scrubbed"], stats["batches"],
            )
    except Exception as exc:  # the purge itself succeeded; the report must never fail the job
        db.session.rollback()
        logger.debug("trace purge backlog count failed: %s", exc)
    return stats
