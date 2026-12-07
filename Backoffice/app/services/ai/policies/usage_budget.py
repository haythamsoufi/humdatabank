"""Aggregate AI usage limits: per-user / anonymous / system daily request and cost budgets.

Per-run caps (``AI_AGENT_COST_LIMIT_USD``) bound a single agent run; these budgets bound what a user, the
anonymous public chat as a whole, and the platform can spend per UTC day. Cost is summed from persisted
``ai_reasoning_traces`` so it is shared by every worker process.

Config (``0`` disables a budget; defaults are deliberately finite):

- ``AI_CHAT_DAILY_USER_LIMIT``             requests per user per day        (default 1500)
- ``AI_CHAT_DAILY_MANAGER_LIMIT``          requests per system manager/day  (default 5000)
- ``AI_CHAT_DAILY_ANON_IP_LIMIT``          requests per anonymous IP/day    (default 150)
- ``AI_CHAT_DAILY_ANON_LIMIT``             requests for all anonymous/day   (default 20000)
- ``AI_CHAT_DAILY_SYSTEM_LIMIT``           requests for the platform/day    (default 100000)
- ``AI_DAILY_COST_BUDGET_USER_USD``        USD per user per day             (default 10)
- ``AI_DAILY_COST_BUDGET_ANON_USD``        USD for all anonymous per day    (default 25)
- ``AI_DAILY_COST_BUDGET_SYSTEM_USD``      USD for the platform per day     (default 250)
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from flask import current_app

logger = logging.getLogger(__name__)

_DEFAULTS: Dict[str, float] = {
    "AI_CHAT_DAILY_USER_LIMIT": 1500,
    "AI_CHAT_DAILY_MANAGER_LIMIT": 5000,
    "AI_CHAT_DAILY_ANON_IP_LIMIT": 150,
    "AI_CHAT_DAILY_ANON_LIMIT": 20000,
    "AI_CHAT_DAILY_SYSTEM_LIMIT": 100000,
    "AI_DAILY_COST_BUDGET_USER_USD": 10.0,
    "AI_DAILY_COST_BUDGET_ANON_USD": 25.0,
    "AI_DAILY_COST_BUDGET_SYSTEM_USD": 250.0,
}

_CACHE_TTL_SECONDS = 20.0
_cache: Dict[Tuple[str, Optional[int]], Tuple[float, float]] = {}
_cache_lock = threading.Lock()


def budget_setting(name: str) -> float:
    """Numeric config value; invalid or missing falls back to the finite default (never to unlimited)."""
    default = _DEFAULTS[name]
    try:
        raw = current_app.config.get(name)
    except Exception:
        raw = None
    if raw in (None, ""):
        return float(default)
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return float(default)


def daily_request_limit_string(name: str) -> str:
    """Flask-Limiter string for a request budget; ``0`` (disabled) maps to an effectively-unbounded ceiling."""
    value = int(budget_setting(name))
    return f"{value if value > 0 else 100000000} per day"


@dataclass(frozen=True)
class BudgetVerdict:
    allowed: bool
    scope: Optional[str] = None
    spent_usd: float = 0.0
    budget_usd: float = 0.0
    # "lookup_failed" when an anonymous caller is denied because spend could not be read (AI-17).
    reason: Optional[str] = None


def _today_start():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)


_AUTO = object()
_SHARED_TTL_SECONDS = 2 * 24 * 3600
_local_spend: Dict[Tuple[str, str, str], float] = {}
_local_spend_lock = threading.Lock()


def _today_str() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%d")


def _shared_redis():
    """Shared Redis client when ``REDIS_URL`` is configured, else ``None`` (in-process counters)."""
    try:
        from app.utils.realtime.ws_helpers import get_ws_redis_client

        return get_ws_redis_client()
    except Exception:
        return None


def _spend_scopes(user_id: Optional[int]) -> list:
    scopes = [("user", str(int(user_id)))] if user_id else [("anonymous", "-")]
    scopes.append(("system", "-"))
    return scopes


def record_untraced_spend(cost_usd: float, user_id: Optional[int] = None) -> None:
    """Add LLM spend that is not persisted in ``ai_reasoning_traces`` to the daily counters (AI-17).

    Title generation, verifier / rewrite helpers and document-QA calls are billed here so they
    count against the same budgets. Uses an atomic Redis ``INCRBYFLOAT`` when a shared store is
    configured (all workers see the same total), otherwise an in-process counter. Never raises.
    """
    try:
        cost = float(cost_usd or 0.0)
        if cost <= 0:
            return
        day = _today_str()
        redis_client = _shared_redis()
        for scope, uid in _spend_scopes(user_id):
            done = False
            if redis_client is not None:
                try:
                    key = f"ai:spend:{day}:{scope}:{uid}"
                    pipe = redis_client.pipeline()
                    pipe.incrbyfloat(key, cost)
                    pipe.expire(key, _SHARED_TTL_SECONDS)
                    pipe.execute()
                    done = True
                except Exception as exc:
                    logger.warning("AI spend counter (redis) failed, using in-process: %s", exc)
            if not done:
                with _local_spend_lock:
                    for k in [k for k in _local_spend if k[0] != day]:
                        _local_spend.pop(k, None)
                    k = (day, scope, uid)
                    _local_spend[k] = _local_spend.get(k, 0.0) + cost
    except Exception as exc:  # pragma: no cover - accounting must never break a request
        logger.debug("record_untraced_spend failed: %s", exc)


def record_untraced_usage(usage: Any, model: str, *, user_id: Any = _AUTO) -> float:
    """Price an OpenAI ``usage`` object and add it to the untraced-spend counters; returns USD."""
    try:
        if usage is None:
            return 0.0
        from app.utils.ai.ai_pricing import estimate_chat_cost

        cost = float(
            estimate_chat_cost(
                model,
                int(getattr(usage, "prompt_tokens", 0) or 0),
                int(getattr(usage, "completion_tokens", 0) or 0),
            )
        )
        if user_id is _AUTO:
            user_id = None
            try:
                from flask_login import current_user

                if current_user and current_user.is_authenticated:
                    user_id = int(current_user.id)
            except Exception:
                user_id = None
        record_untraced_spend(cost, user_id)
        return cost
    except Exception:
        return 0.0


def _shared_spent_today(scope: str, user_id: Optional[int]) -> float:
    uid = str(int(user_id)) if scope == "user" and user_id else "-"
    day = _today_str()
    total = 0.0
    with _local_spend_lock:
        total += _local_spend.get((day, scope, uid), 0.0)
    redis_client = _shared_redis()
    if redis_client is not None:
        try:
            total += float(redis_client.get(f"ai:spend:{day}:{scope}:{uid}") or 0.0)
        except Exception as exc:
            logger.warning("AI spend counter (redis) read failed: %s", exc)
    return total


def reset_untraced_spend() -> None:
    with _local_spend_lock:
        _local_spend.clear()


def _spent_today(scope: str, user_id: Optional[int]) -> float:
    """Persisted trace cost plus untraced counters; ``-1`` when the persisted lookup failed."""
    persisted = _persisted_spent_today(scope, user_id)
    if persisted < 0:
        return -1.0
    return persisted + _shared_spent_today(scope, user_id)


def _persisted_spent_today(scope: str, user_id: Optional[int]) -> float:
    key = (scope, user_id)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL_SECONDS:
            return hit[1]
    try:
        from sqlalchemy import func

        from app.extensions import db
        from app.models import AIReasoningTrace

        q = db.session.query(func.coalesce(func.sum(AIReasoningTrace.total_cost_usd), 0.0)).filter(
            AIReasoningTrace.created_at >= _today_start()
        )
        if scope == "user":
            q = q.filter(AIReasoningTrace.user_id == int(user_id))
        elif scope == "anonymous":
            q = q.filter(AIReasoningTrace.user_id.is_(None))
        spent = float(q.scalar() or 0.0)
    except Exception as exc:
        logger.warning("AI cost budget lookup failed (%s): %s", scope, exc)
        try:
            from app.extensions import db

            db.session.rollback()
        except Exception:
            pass
        return -1.0
    with _cache_lock:
        _cache[key] = (now, spent)
    return spent


def check_daily_cost_budget(user_id: Optional[int]) -> BudgetVerdict:
    """Deny when the caller's, the anonymous, or the platform daily cost budget is exhausted.

    A failing cost lookup does not block an *authenticated* request (the request-count limits and the
    per-run cap still apply) but is logged at warning level. Anonymous callers fail closed: the public
    endpoint is the abuse surface, so when spend cannot be read it is denied (AI-17).
    """
    checks = []
    if user_id:
        checks.append(("user", int(user_id), budget_setting("AI_DAILY_COST_BUDGET_USER_USD")))
    else:
        checks.append(("anonymous", None, budget_setting("AI_DAILY_COST_BUDGET_ANON_USD")))
    checks.append(("system", None, budget_setting("AI_DAILY_COST_BUDGET_SYSTEM_USD")))

    for scope, uid, budget in checks:
        if budget <= 0:
            continue
        spent = _spent_today(scope, uid)
        if spent < 0:
            if not user_id:
                return BudgetVerdict(False, scope, 0.0, budget, reason="lookup_failed")
            continue
        if spent >= budget:
            return BudgetVerdict(False, scope, spent, budget)
    return BudgetVerdict(True)


def reset_budget_cache() -> None:
    with _cache_lock:
        _cache.clear()


def budget_exceeded_payload(verdict: BudgetVerdict) -> Dict[str, Any]:
    if verdict.reason == "lookup_failed":
        return {
            "error": "The AI assistant is temporarily unavailable. Please try again shortly.",
            "error_type": "budget_unavailable",
            "scope": verdict.scope,
        }
    return {
        "error": "The AI assistant's daily usage budget has been reached. Please try again tomorrow.",
        "error_type": "budget_exceeded",
        "scope": verdict.scope,
    }
