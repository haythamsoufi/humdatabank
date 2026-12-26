"""
Centralized AI model pricing (chat and embedding).

Pricing can be overridden via config AI_MODEL_PRICING (JSON). Values are per 1M tokens.
Defaults are kept here for maintainability; update when provider pricing changes.

Fail-closed policy (AI-16): a model that is not in the table (after normalising dated
snapshot suffixes such as ``-2024-08-06``) is billed at ``CONSERVATIVE_UNKNOWN_CHAT_PRICING``
and a WARNING is logged once per model. Under-estimating cost would let the usage budget be
exceeded silently, so an unknown model must never be priced as the cheapest tier.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Chat: USD per 1M input tokens, USD per 1M output tokens (divide by 1_000_000 for per-token)
DEFAULT_CHAT_PRICING: Dict[str, Dict[str, float]] = {
    "gpt-6.1-terra": {"input": 1.00, "output": 5.00},
    "gpt-6.2-sol": {"input": 2.00, "output": 10.00},
    "gpt-6-luna": {"input": 0.10, "output": 0.50},
    "gpt-5-mini": {"input": 0.25, "output": 2.00},
    "gpt-5-nano": {"input": 0.05, "output": 0.40},
    "gpt-5": {"input": 1.25, "output": 10.00},
    "gpt-5.2": {"input": 1.75, "output": 14.00},
    "gpt-5.2-pro": {"input": 21.00, "output": 168.00},
    "gpt-4.1": {"input": 2.00, "output": 8.00},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},
    "gpt-4.1-nano": {"input": 0.10, "output": 0.40},
    "gpt-4-turbo": {"input": 10.00, "output": 30.00},
    "gpt-4-turbo-preview": {"input": 10.00, "output": 30.00},
    "gpt-4o": {"input": 2.50, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "output": 0.60},
    "gpt-4": {"input": 30.00, "output": 60.00},
    "gpt-3.5-turbo": {"input": 0.50, "output": 1.50},
}

# Rate used for any model we cannot identify. Deliberately the most expensive non-"pro"
# frontier tier we price (over-estimating is the safe direction for a spend budget).
CONSERVATIVE_UNKNOWN_CHAT_PRICING: Dict[str, float] = {"input": 1.75, "output": 14.00}
# "pro" variants of unknown generations are billed at the pro tier.
CONSERVATIVE_UNKNOWN_PRO_PRICING: Dict[str, float] = DEFAULT_CHAT_PRICING["gpt-5.2-pro"]

# Embedding: USD per 1M tokens
DEFAULT_EMBEDDING_PRICING: Dict[str, float] = {
    "text-embedding-3-small": 0.02,
    "text-embedding-3-large": 0.13,
    "text-embedding-ada-002": 0.10,
}
CONSERVATIVE_UNKNOWN_EMBEDDING_PRICING: float = max(DEFAULT_EMBEDDING_PRICING.values())

_SNAPSHOT_SUFFIX_RE = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{4})$")

_WARNED_LOCK = threading.Lock()
_WARNED_MODELS: set = set()


def _warn_unknown_once(kind: str, model: str, rate_desc: str) -> None:
    key = f"{kind}:{model}"
    with _WARNED_LOCK:
        if key in _WARNED_MODELS:
            return
        _WARNED_MODELS.add(key)
    logger.warning(
        "AI pricing: unknown %s model %r - billing at conservative rate %s. "
        "Add it to DEFAULT_CHAT_PRICING or AI_MODEL_PRICING.",
        kind,
        model,
        rate_desc,
    )


def _get_config_overrides() -> Optional[Dict[str, Any]]:
    """Return AI_MODEL_PRICING from Flask config if set and valid (requires app context)."""
    try:
        from flask import current_app
        raw = current_app.config.get("AI_MODEL_PRICING")
        if raw is None:
            return None
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            return json.loads(raw)
    except RuntimeError:
        # No app context
        pass
    except Exception as e:
        logger.debug("AI_MODEL_PRICING parse failed: %s", e)
    return None


def _per_token(v: Dict[str, float]) -> Dict[str, float]:
    return {"input": v["input"] / 1_000_000, "output": v["output"] / 1_000_000}


def _lookup_known_chat_model(model: str) -> Optional[Dict[str, float]]:
    """Exact (case-insensitive) match, optionally after stripping a dated snapshot suffix."""
    m = str(model or "").strip().lower()
    if not m:
        return None
    if m in DEFAULT_CHAT_PRICING:
        return DEFAULT_CHAT_PRICING[m]
    base = _SNAPSHOT_SUFFIX_RE.sub("", m)
    if base != m and base in DEFAULT_CHAT_PRICING:
        return DEFAULT_CHAT_PRICING[base]
    return None


def get_chat_pricing(model: str) -> Dict[str, float]:
    """
    Return {input: per_token_usd, output: per_token_usd} for the given chat model.
    Per-token = per_1M / 1_000_000.

    Unknown models (including unlisted gpt-5.x variants) fail closed to a conservative rate
    and log a warning once per model name.
    """
    overrides = _get_config_overrides()
    if overrides:
        chat = overrides.get("chat")
        if isinstance(chat, dict) and model in chat:
            entry = chat[model]
            if isinstance(entry, dict) and "input" in entry and "output" in entry:
                return {
                    "input": float(entry["input"]) / 1_000_000,
                    "output": float(entry["output"]) / 1_000_000,
                }

    known = _lookup_known_chat_model(model)
    if known is not None:
        return _per_token(known)

    m = str(model or "").strip()
    if "pro" in m.lower():
        rate = CONSERVATIVE_UNKNOWN_PRO_PRICING
    else:
        rate = CONSERVATIVE_UNKNOWN_CHAT_PRICING
    _warn_unknown_once("chat", m or "<empty>", f"{rate['input']}/{rate['output']} per 1M tokens")
    return _per_token(rate)


def get_embedding_pricing(model: str) -> float:
    """Return cost per token (USD) for the given embedding model (unknown -> highest known rate)."""
    overrides = _get_config_overrides()
    if overrides:
        emb = overrides.get("embedding")
        if isinstance(emb, dict) and model in emb:
            try:
                return float(emb[model]) / 1_000_000
            except (TypeError, ValueError):
                pass

    known = DEFAULT_EMBEDDING_PRICING.get(model)
    if known is not None:
        return known / 1_000_000
    _warn_unknown_once(
        "embedding",
        str(model or "<empty>"),
        f"{CONSERVATIVE_UNKNOWN_EMBEDDING_PRICING} per 1M tokens",
    )
    return CONSERVATIVE_UNKNOWN_EMBEDDING_PRICING / 1_000_000


def estimate_chat_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate chat completion cost in USD."""
    p = get_chat_pricing(model)
    return (input_tokens * p["input"]) + (output_tokens * p["output"])
