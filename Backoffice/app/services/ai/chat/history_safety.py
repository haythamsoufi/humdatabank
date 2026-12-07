"""
Bounds and trust rules for client-supplied conversation history (AI-1 / AI-4 / AI-18).

Everything a browser/mobile client sends back as "history" (``conversationHistory`` on an
edit branch, the append endpoint, the import endpoint) is untrusted:

* assistant turns are NOT model output we can vouch for -> they are DLP-masked, capped and
  marked untrusted (``meta.client_supplied``) so they never carry a ``trace_id`` / tool digest;
* ``meta`` is whitelisted, never copied from the client;
* every item and the whole transcript are length-capped on every path.

Pure functions only (no DB) apart from the optional DLP mask, so they are unit-testable.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_ITEM_MAX_CHARS = 4000
DEFAULT_TOTAL_MAX_CHARS = 60000
DEFAULT_ERROR_MESSAGE_MAX_CHARS = 1000
DEFAULT_RETRY_MESSAGE_MAX_CHARS = 500
DEFAULT_IMPORT_TOTAL_MAX_CHARS = 500000
UNTRUSTED_ASSISTANT_PREFIX = "[Unverified earlier assistant message supplied by the client] "

# Roles the client may write through append/import. "system" is never accepted from a client.
CLIENT_WRITABLE_ROLES = frozenset({"user", "assistant"})


def _cfg_int(config: Optional[Mapping[str, Any]], key: str, default: int) -> int:
    if config is None:
        try:
            from flask import current_app, has_app_context

            config = current_app.config if has_app_context() else {}
        except Exception:  # pragma: no cover
            config = {}
    try:
        return max(1, int(config.get(key, default)))
    except (TypeError, ValueError):
        return default


def item_max_chars(config: Optional[Mapping[str, Any]] = None) -> int:
    return _cfg_int(config, "AI_HISTORY_ITEM_MAX_CHARS", DEFAULT_ITEM_MAX_CHARS)


def total_max_chars(config: Optional[Mapping[str, Any]] = None) -> int:
    return _cfg_int(config, "AI_HISTORY_TOTAL_MAX_CHARS", DEFAULT_TOTAL_MAX_CHARS)


def import_total_max_chars(config: Optional[Mapping[str, Any]] = None) -> int:
    return _cfg_int(config, "AI_IMPORT_TOTAL_MAX_CHARS", DEFAULT_IMPORT_TOTAL_MAX_CHARS)


def mask_untrusted_text(text: str, *, form_builder_assistant: bool = False) -> str:
    """DLP-mask ``text`` (no-op when DLP is disabled). Never raises."""
    if not text:
        return text
    try:
        from app.services.ai.chat import dlp

        if not dlp._cfg_bool("AI_DLP_ENABLED", True):
            return text
        skip = dlp._FORM_BUILDER_EXEMPT_KINDS if form_builder_assistant else frozenset()
        return dlp.mask_sensitive_text(text, skip_kinds=skip)
    except Exception as exc:
        logger.warning("history_safety: DLP mask unavailable (%s); dropping text", type(exc).__name__)
        return ""


def _entry_text(entry: Mapping[str, Any]) -> str:
    raw = entry.get("message")
    if raw is None:
        raw = entry.get("content")
    return raw if isinstance(raw, str) else ""


def _entry_is_user(entry: Mapping[str, Any]) -> bool:
    if "isUser" in entry:
        return bool(entry.get("isUser"))
    return str(entry.get("role") or "").strip().lower() == "user"


def cap_history(
    history: Optional[Iterable[Any]],
    *,
    item_max: Optional[int] = None,
    total_max: Optional[int] = None,
    max_items: Optional[int] = None,
    mask_assistant: bool = True,
    mask_user: bool = False,
    form_builder_assistant: bool = False,
    trusted_assistant_texts: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """Normalise client history to ``[{"isUser", "message"[, "untrusted"]}]`` with hard caps.

    * only ``isUser``/``message`` survive (``tool_digest``, ``trace_id`` etc. are dropped, so a
      client can never smuggle a fake tool digest into the prompt);
    * each item is truncated to ``item_max``; the transcript keeps the most recent items whose
      combined size is within ``total_max``;
    * assistant turns are DLP-masked and flagged ``untrusted=True`` unless their text equals
      one of ``trusted_assistant_texts`` (replies the server itself stored for this
      conversation); matching by content stays correct when the client trimmed old turns.
    """
    item_cap = item_max or item_max_chars()
    total_cap = total_max or total_max_chars()
    entries = [e for e in (history or []) if isinstance(e, dict)]
    if max_items:
        entries = entries[-int(max_items):]

    stored_set = {t.strip() for t in (trusted_assistant_texts or []) if isinstance(t, str) and t.strip()}
    out: List[Dict[str, Any]] = []
    for entry in entries:
        is_user = _entry_is_user(entry)
        text = _entry_text(entry).strip()
        if not text:
            continue
        trusted = (not is_user) and text in stored_set
        if is_user and mask_user:
            text = mask_untrusted_text(text, form_builder_assistant=form_builder_assistant)
        elif not is_user and mask_assistant and not trusted:
            text = mask_untrusted_text(text, form_builder_assistant=form_builder_assistant)
        if not trusted:
            text = text[:item_cap]
        if not text.strip():
            continue
        item: Dict[str, Any] = {"isUser": is_user, "message": text}
        if not is_user and not trusted:
            item["untrusted"] = True
        out.append(item)

    # Keep the newest items that fit the total budget.
    kept: List[Dict[str, Any]] = []
    used = 0
    for item in reversed(out):
        size = len(item["message"])
        if used + size > total_cap:
            break
        kept.append(item)
        used += size
    kept.reverse()
    return kept


def bound_raw_history(
    history: Optional[Iterable[Any]],
    *,
    max_items: int = 200,
    item_max: Optional[int] = None,
    total_max: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Size-bound a raw client history at parse time without changing its shape.

    Drops non-dict items, truncates ``message``/``content`` strings to ``item_max`` and keeps
    the newest items within ``total_max`` characters. Trust/DLP handling happens later
    (``cap_history`` on edit branches, anonymous sanitising).
    """
    item_cap = item_max or item_max_chars()
    items = [e for e in (history or []) if isinstance(e, dict)][-max_items:]
    bounded: List[Dict[str, Any]] = []
    for e in items:
        e2 = dict(e)
        for k in ("message", "content"):
            if isinstance(e2.get(k), str) and len(e2[k]) > item_cap:
                e2[k] = e2[k][:item_cap]
        bounded.append(e2)
    total_cap = total_max or total_max_chars()
    kept: List[Dict[str, Any]] = []
    used = 0
    for e in reversed(bounded):
        size = len(_entry_text(e))
        if used + size > total_cap:
            break
        kept.append(e)
        used += size
    kept.reverse()
    return kept


def enforce_total_cap(
    entries: Iterable[Dict[str, Any]],
    total_max: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Keep the newest entries whose combined ``message`` size fits ``total_max`` (DB-loaded history)."""
    total_cap = total_max or total_max_chars()
    kept: List[Dict[str, Any]] = []
    used = 0
    for item in reversed(list(entries)):
        size = len(str((item or {}).get("message") or ""))
        if used + size > total_cap and kept:
            break
        kept.append(item)
        used += size
    kept.reverse()
    return kept


def label_untrusted_for_llm(history: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Prefix untrusted assistant turns so the model does not treat them as its own output."""
    out: List[Dict[str, Any]] = []
    for item in history:
        if isinstance(item, dict) and item.get("untrusted") and not item.get("isUser"):
            item = {**item, "message": UNTRUSTED_ASSISTANT_PREFIX + str(item.get("message") or "")}
        out.append(item)
    return out


def sanitize_appended_message(
    role: Any,
    content: Any,
    meta: Any,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate a client "append message" payload.

    Returns ``({"role", "content", "meta"}, None)`` or ``(None, error_message)``.

    * ``system`` is rejected;
    * ``assistant`` is accepted ONLY as an explicit client-side error notice
      (``meta.is_error`` true) and only keeps ``is_error``/``retry_message``;
    * ``meta`` is rebuilt from a whitelist - ``trace_id`` and every other client key is dropped;
    * content is DLP-masked and length-capped.
    """
    role_s = str(role or "assistant").strip().lower()
    if role_s not in CLIENT_WRITABLE_ROLES:
        return None, "role must be user or assistant"
    text = str(content or "").strip()
    if not text:
        return None, "content required"
    client_meta = meta if isinstance(meta, dict) else {}
    safe_meta: Dict[str, Any] = {"client": "backoffice", "client_supplied": True}
    if role_s == "assistant":
        if client_meta.get("is_error") is not True:
            return None, "assistant messages can only be appended as error notices"
        safe_meta["is_error"] = True
        retry = client_meta.get("retry_message")
        if isinstance(retry, str) and retry.strip():
            safe_meta["retry_message"] = retry.strip()[:DEFAULT_RETRY_MESSAGE_MAX_CHARS]
        cap = min(item_max_chars(config), DEFAULT_ERROR_MESSAGE_MAX_CHARS)
    else:
        cap = item_max_chars(config)
    text = mask_untrusted_text(text)[:cap].strip()
    if not text:
        return None, "content required"
    return {"role": role_s, "content": text, "meta": safe_meta}, None


def sanitize_imported_messages(
    raw_messages: Iterable[Any],
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Filter/cap/mask client-imported messages.

    Returns ``(accepted, skipped)``. Each accepted item has ``role``, ``content`` and the
    original ``index``. Roles other than user/assistant are skipped. Content is masked and
    capped per item; once ``AI_IMPORT_TOTAL_MAX_CHARS`` is reached further items are skipped.
    """
    item_cap = item_max_chars(config)
    total_cap = import_total_max_chars(config)
    accepted: List[Dict[str, Any]] = []
    skipped = 0
    used = 0
    for idx, m in enumerate(raw_messages):
        if not isinstance(m, dict):
            skipped += 1
            continue
        role = str(m.get("role") or "").strip().lower()
        content = str(m.get("content") or "").strip()
        if role not in CLIENT_WRITABLE_ROLES or not content:
            skipped += 1
            continue
        content = mask_untrusted_text(content)[:item_cap].strip()
        if not content or used + len(content) > total_cap:
            skipped += 1
            continue
        used += len(content)
        accepted.append({"role": role, "content": content, "index": idx})
    return accepted, skipped
