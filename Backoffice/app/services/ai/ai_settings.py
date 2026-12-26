"""
Single source of truth for AI model selection, HTTP timeouts, retries and
sampling-parameter support (AI-15).

Call sites must NOT hard-code ``"gpt-6.1-terra"`` / ``"gpt-4o-mini"`` fallbacks or
re-implement ``model.startswith("gpt-5")`` checks; use the helpers here instead.

All helpers accept an optional ``config`` mapping (defaults to ``flask.current_app.config``
when an app context is active, otherwise an empty dict) so they are unit-testable.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Mapping, Optional

from app.utils.ai.ai_utils import openai_model_supports_sampling_params

logger = logging.getLogger(__name__)

# Fallbacks only used when config carries no value (config.py normally defines OPENAI_MODEL).
# gpt-5-mini shut down on 2026-12-11; OpenAI's replacement is gpt-6.1-terra.
DEFAULT_CHAT_MODEL = "gpt-6.1-terra"
DEFAULT_AUX_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT_SECONDS = 60

# Models that no longer accept requests. Keys are lower-case ids, including dated snapshots.
SHUTDOWN_CHAT_MODEL_REPLACEMENTS = {
    "gpt-5-mini": "gpt-6.1-terra",
    "gpt-5-mini-2025-08-07": "gpt-6.1-terra",
    "gpt-5": "gpt-6.2-sol",
    "gpt-5-2025-08-07": "gpt-6.2-sol",
    "gpt-5-nano": "gpt-6-luna",
    "gpt-5-nano-2025-08-07": "gpt-6-luna",
    "gpt-5-pro": "gpt-6.2-sol",
    "gpt-5-pro-2025-10-06": "gpt-6.2-sol",
}

_REMAP_WARNED: set = set()

# role -> config keys checked in order for the model name.
_ROLE_MODEL_KEYS: Dict[str, tuple] = {
    "chat": ("OPENAI_MODEL",),
    "agent": ("OPENAI_MODEL",),
    "verifier": ("AI_VERIFIER_MODEL", "OPENAI_MODEL"),
    "synthesis": ("AI_SYNTHESIS_MODEL", "OPENAI_MODEL"),
    "multistep": ("AI_MULTISTEP_MODEL", "OPENAI_MODEL"),
    "validation": ("AI_VALIDATION_MODEL", "OPENAI_MODEL"),
    "form_builder": ("AI_FORM_BUILDER_MODEL", "OPENAI_MODEL"),
    "qa": ("AI_QA_MODEL", "OPENAI_MODEL"),
    "title": ("OPENAI_TITLE_MODEL",),
    "rewrite": ("AI_QUERY_REWRITE_MODEL",),
    "judge": ("AI_GROUNDING_JUDGE_MODEL",),
}

# Roles that fall back to the cheap non-reasoning model rather than the chat model.
_AUX_MODEL_ROLES = frozenset({"title", "rewrite", "judge"})

# role -> (timeout seconds cap or None for AI_HTTP_TIMEOUT_SECONDS, SDK max_retries).
# The agent stack disables SDK retries on purpose (multi-step flows handle fallbacks themselves);
# short side calls get a hard timeout so they can never stall a turn.
_ROLE_PROFILES: Dict[str, tuple] = {
    "chat": (None, 0),
    "agent": (None, 0),
    "verifier": (25, 0),
    "synthesis": (45, 0),
    "multistep": (45, 0),
    "validation": (None, 1),
    "form_builder": (None, 1),
    "qa": (None, 1),
    "title": (30, 0),
    "rewrite": (30, 0),
    "judge": (45, 0),
    # Embeddings: the provider owns the only retry layer (see get_max_attempts), so no SDK retries.
    "embedding": (None, 0),
}

# role -> total attempts for hand-rolled retry loops (1 = no retry). Only roles with their own
# retry loop are listed; everything else relies on the SDK ``max_retries`` above.
_ROLE_ATTEMPTS: Dict[str, int] = {"embedding": 3}

# Reasoning models spend completion tokens on hidden reasoning; a tiny ``max_completion_tokens``
# then yields an empty answer. Callers that ask for a small budget get this headroom added.
REASONING_TOKEN_HEADROOM = 1500


def _cfg(config: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
    if config is not None:
        return config
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            return current_app.config
    except Exception:  # pragma: no cover - flask always importable in this app
        pass
    return {}


def _clean_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def resolve_chat_model(model: Any) -> str:
    """Return ``model``, or the current replacement when that id has shut down.

    Deployments and saved admin settings can still name ``gpt-5-mini`` after the
    2026-12-11 shutdown. Remap those ids so chat keeps working without a manual
    settings edit.
    """
    name = _clean_str(model)
    if not name:
        return DEFAULT_CHAT_MODEL
    replacement = SHUTDOWN_CHAT_MODEL_REPLACEMENTS.get(name.lower())
    if not replacement:
        return name
    if name.lower() not in _REMAP_WARNED:
        _REMAP_WARNED.add(name.lower())
        logger.warning(
            "OpenAI model %s has shut down; using replacement %s",
            name,
            replacement,
        )
    return replacement


def get_model(role: str = "chat", config: Optional[Mapping[str, Any]] = None) -> str:
    """Model name for ``role`` (config overrides, else role default)."""
    cfg = _cfg(config)
    role_key = (role or "chat").strip().lower()
    for key in _ROLE_MODEL_KEYS.get(role_key, ("OPENAI_MODEL",)):
        val = _clean_str(cfg.get(key))
        if val:
            return resolve_chat_model(val)
    if role_key in _AUX_MODEL_ROLES:
        return DEFAULT_AUX_MODEL
    chat_model = _clean_str(cfg.get("OPENAI_MODEL"))
    return resolve_chat_model(chat_model or DEFAULT_CHAT_MODEL)


def get_timeout_seconds(role: str = "chat", config: Optional[Mapping[str, Any]] = None) -> int:
    """HTTP timeout (seconds) for ``role``. ``AI_<ROLE>_TIMEOUT_SECONDS`` overrides."""
    cfg = _cfg(config)
    role_key = (role or "chat").strip().lower()
    override = cfg.get(f"AI_{role_key.upper()}_TIMEOUT_SECONDS")
    try:
        if override not in (None, ""):
            return max(1, int(override))
    except (TypeError, ValueError):
        pass
    try:
        base = int(cfg.get("AI_HTTP_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        base = DEFAULT_TIMEOUT_SECONDS
    base = max(1, base)
    cap = _ROLE_PROFILES.get(role_key, (None, 0))[0]
    return min(base, cap) if cap else base


def get_max_retries(role: str = "chat", config: Optional[Mapping[str, Any]] = None) -> int:
    """SDK-level retries for ``role``. ``AI_<ROLE>_MAX_RETRIES`` overrides."""
    cfg = _cfg(config)
    role_key = (role or "chat").strip().lower()
    override = cfg.get(f"AI_{role_key.upper()}_MAX_RETRIES")
    try:
        if override not in (None, ""):
            return max(0, min(5, int(override)))
    except (TypeError, ValueError):
        pass
    return _ROLE_PROFILES.get(role_key, (None, 0))[1]


def get_max_attempts(role: str = "embedding", config: Optional[Mapping[str, Any]] = None) -> int:
    """Total attempts (first try + retries) for a role's own retry loop. ``AI_<ROLE>_MAX_ATTEMPTS`` overrides."""
    cfg = _cfg(config)
    role_key = (role or "").strip().lower()
    override = cfg.get(f"AI_{role_key.upper()}_MAX_ATTEMPTS")
    try:
        if override not in (None, ""):
            return max(1, min(8, int(override)))
    except (TypeError, ValueError):
        pass
    return _ROLE_ATTEMPTS.get(role_key, 1)


def is_reasoning_model(model: str) -> bool:
    """True for reasoning-family models (gpt-5.x, o-series) whose hidden reasoning eats the
    completion budget - tiny side tasks should prefer a small non-reasoning model."""
    m = (model or "").strip().lower()
    return m.startswith("gpt-5") or m.startswith("gpt-6") or bool(re.match(r"^o\d", m))


def supports_sampling_params(model: str) -> bool:
    """Whether ``model`` accepts ``temperature`` / penalties (False for reasoning models)."""
    return openai_model_supports_sampling_params(model)


def sampling_kwargs(model: str, **params: Any) -> Dict[str, Any]:
    """Return ``params`` (e.g. ``temperature=0.0``) only when ``model`` accepts them, else ``{}``."""
    if not supports_sampling_params(model):
        return {}
    return {k: v for k, v in params.items() if v is not None}


def completion_token_kwargs(model: str, tokens: int) -> Dict[str, int]:
    """``max_completion_tokens`` kwarg with reasoning headroom for models that do not sample.

    ``max_tokens`` is rejected by reasoning models, and ``max_completion_tokens`` is accepted by
    every current chat model, so it is used unconditionally.
    """
    n = max(1, int(tokens))
    if not supports_sampling_params(model):
        n += REASONING_TOKEN_HEADROOM
    return {"max_completion_tokens": n}


_FALLBACK_COUNTS: Dict[str, int] = {}


def get_fallback_counts() -> Dict[str, int]:
    """Per-process count of degraded-mode fallbacks by component (cheap in-process metric)."""
    return dict(_FALLBACK_COUNTS)


def log_fallback(component: str, exc: BaseException, *, detail: str = "") -> None:
    """Uniform WARNING + counter for degraded-mode fallbacks (AI-6); never raises."""
    try:
        _FALLBACK_COUNTS[component] = _FALLBACK_COUNTS.get(component, 0) + 1
        logger.warning(
            "AI fallback engaged: component=%s error_type=%s error=%.200s%s",
            component,
            type(exc).__name__,
            exc,
            f" detail={detail}" if detail else "",
        )
    except Exception:  # pragma: no cover
        pass
