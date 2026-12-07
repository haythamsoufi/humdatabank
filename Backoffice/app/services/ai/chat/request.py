"""
Shared AI chat request handling.

Centralizes parsing, validation, conversation resolution, and idempotency
for both HTTP (ai.py) and WebSocket (ai_ws.py) chat endpoints to avoid drift.
"""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from flask import current_app

from app.extensions import db
from app.models.ai_chat import AIConversation, AIMessage
from app.services.ai.chat import history_safety
from app.services.ai.chat.dlp import mask_conversation_history
from app.utils.common.datetime_helpers import utcnow
from app.utils.ai.ai_utils import (
    detect_query_language,
    is_form_builder_assistant_context,
    is_user_history_entry,
    normalize_language_code,
    sanitize_page_context,
)

logger = logging.getLogger(__name__)


MAX_CLIENT_MESSAGE_ID_CHARS = 64
# Cap user-provided history to avoid excessive payload/cost.
# (DB-backed history is already bounded by CHATBOT_MAX_HISTORY.)
MAX_CLIENT_CONVERSATION_HISTORY_ITEMS = 200


@dataclass
class ChatRequestParsed:
    """Parsed and validated chat request payload."""
    message: str
    page_context: Dict[str, Any]
    conversation_id: Optional[str]
    preferred_language: str
    conversation_history: List[Dict[str, Any]]
    client_message_id: Optional[str]
    branch_from_edit: bool
    sources_cfg: Optional[Dict[str, bool]] = None


def _ai_debug_enabled() -> bool:
    try:
        v = current_app.config.get("AI_CHAT_DEBUG_LOGS", None)
        if v is not None:
            return bool(v)
    except Exception as e:
        logger.debug("_ai_debug_enabled config check failed: %s", e)
    raw = (os.getenv("AI_CHAT_DEBUG_LOGS") or "").strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def _parse_sources_cfg(raw: Any) -> Optional[Dict[str, bool]]:
    """
    Parse optional source selection, e.g.:
      - ['historical','system_documents','upr_documents'] (list/tuple/set)
      - {'historical': True, 'system_documents': True, 'upr_documents': False} (dict-like)
      - 'historical,system_documents' (comma-separated string)

    UI labels may refer to "databank" which maps to "historical".
    Returns a normalized dict with keys: historical, system_documents, upr_documents.
    If raw is None, returns None (meaning "no explicit selection" => use default behavior).
    """
    if raw is None:
        return None

    allowed = {"historical", "system_documents", "upr_documents"}
    alias = {
        "databank": "historical",
        "database": "historical",
        "indicator_bank": "historical",
        "system": "system_documents",
        "system_docs": "system_documents",
        "upr": "upr_documents",
        "upr_docs": "upr_documents",
    }

    out: Dict[str, bool] = {"historical": False, "system_documents": False, "upr_documents": False}

    def _norm_key(k: Any) -> Optional[str]:
        try:
            s = str(k or "").strip().lower()
        except Exception as e:
            logger.debug("_norm_key failed for %r: %s", k, e)
            return None
        if not s:
            return None
        s = alias.get(s, s)
        return s if s in allowed else None

    selected_any = False

    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        for p in parts:
            k = _norm_key(p)
            if not k:
                continue
            out[k] = True
            selected_any = True
    elif isinstance(raw, (list, tuple, set)):
        for v in raw:
            k = _norm_key(v)
            if not k:
                continue
            out[k] = True
            selected_any = True
    elif isinstance(raw, dict):
        for k_raw, v in raw.items():
            k = _norm_key(k_raw)
            if not k:
                continue
            try:
                enabled = bool(v)
            except Exception as e:
                logger.debug("Could not coerce sources_cfg value to bool: %s", e)
                enabled = False
            out[k] = enabled
            selected_any = selected_any or enabled
    else:
        # Unknown shape: ignore
        return None

    # Guardrail: if the client sent an empty/invalid selection, preserve current behavior (all sources).
    if not selected_any:
        out["historical"] = True
        out["system_documents"] = True
        out["upr_documents"] = True

    return out


def load_conversation_history_for_llm(conversation_id: str, user_id: int) -> List[Dict[str, Any]]:
    """
    Load recent conversation messages from DB for LLM context.
    Returns list of {"isUser": bool, "message": str} for user/assistant turns.
    """
    try:
        max_hist = int(current_app.config.get("CHATBOT_MAX_HISTORY", 10))
    except Exception as e:
        logger.debug("CHATBOT_MAX_HISTORY config invalid, using default: %s", e)
        max_hist = 10
    try:
        q = (
            AIMessage.query.filter_by(conversation_id=conversation_id, user_id=user_id)
            .order_by(AIMessage.created_at.desc())
            .limit(max_hist * 2)
            .all()
        )
        q = list(reversed(q))
        entries: List[Dict[str, Any]] = []
        trace_ids_by_index: Dict[int, int] = {}
        for m in q:
            if m.role not in ("user", "assistant") or not (m.content or "").strip():
                continue
            meta = m.meta if isinstance(m.meta, dict) else {}
            client_supplied = bool(
                meta.get("client_supplied") or meta.get("imported") or meta.get("untrusted_client_supplied")
            )
            if m.role == "assistant" and meta.get("is_error") and client_supplied:
                continue  # client-side error notices are UI-only, never model context
            entry: Dict[str, Any] = {"isUser": (m.role == "user"), "message": (m.content or "")}
            if m.role == "assistant":
                if client_supplied:
                    entry["untrusted"] = True
                else:
                    # trace_id is only honoured on rows the server itself persisted (AI-1).
                    _tid = meta.get("trace_id")
                    if isinstance(_tid, int) or (isinstance(_tid, str) and _tid.isdigit()):
                        trace_ids_by_index[len(entries)] = int(_tid)
            entries.append(entry)
        # Give the agent a factual record of tools used/failed per assistant turn so follow-ups
        # ("what did you check?") and attribution ("the numbers I reported") stay accurate.
        try:
            from app.services.ai.runtime.turn_digest import attach_turn_digests

            attach_turn_digests(
                entries,
                trace_ids_by_index,
                user_id=user_id,
                conversation_id=conversation_id,
            )
        except Exception as e_dig:
            logger.debug("AI chat: turn digest attach skipped: %s", e_dig)
        return history_safety.label_untrusted_for_llm(history_safety.enforce_total_cap(entries))
    except Exception as e_hist:
        current_app.logger.debug("AI chat: failed to load conversation history: %s", e_hist, exc_info=True)
        return []


def replace_conversation_messages(
    *,
    conversation_id: str,
    user_id: int,
    history: List[Dict[str, Any]],
) -> None:
    """
    Replace all messages in a conversation with the given history (edit branch).
    history: list of {"isUser": bool, "message": str}. Persisted as user/assistant AIMessage rows.
    """
    if not history or not isinstance(history, list):
        return
    try:
        # Ensure parent conversation exists first (FK safety).
        convo = AIConversation.query.filter_by(id=conversation_id, user_id=user_id).first()
        if not convo:
            # Best-effort title based on first user message in provided history.
            title_hint = None
            for entry in history:
                if isinstance(entry, dict) and entry.get("isUser"):
                    msg = (entry.get("message") or "").strip()
                    if msg:
                        title_hint = msg
                        break
            if not title_hint:
                title_hint = "Conversation"
            title = (title_hint[:80] + "…") if len(title_hint) > 80 else title_hint
            convo = AIConversation(
                id=conversation_id,
                user_id=user_id,
                title=title,
                created_at=utcnow(),
                updated_at=utcnow(),
                last_message_at=utcnow(),
                meta={"client": "unknown", "source": "branch_from_edit"},
            )
            db.session.add(convo)
            # Flush so inserts into ai_message cannot race FK constraints.
            db.session.flush()
        else:
            convo.updated_at = utcnow()

        # Replace messages (this effectively truncates any "later" messages after an edit).
        AIMessage.query.filter_by(
            conversation_id=conversation_id,
            user_id=user_id,
        ).delete(synchronize_session=False)

        inserted_any = False
        for entry in history:
            if not isinstance(entry, dict):
                continue
            role = "user" if entry.get("isUser") else "assistant"
            content = (entry.get("message") or "").strip()[: history_safety.item_max_chars()]
            if not content:
                continue
            inserted_any = True
            # Assistant rows that came from the client transcript (not DB-verified) are flagged
            # so they never receive a trace/tool digest and are labelled when fed to the LLM.
            row_meta = (
                {"client_supplied": True, "untrusted_client_supplied": True}
                if role == "assistant" and entry.get("untrusted")
                else None
            )
            db.session.add(
                AIMessage(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    role=role,
                    content=content,
                    client_message_id=None,
                    meta=row_meta,
                )
            )

        if inserted_any:
            convo.last_message_at = utcnow()
        convo.updated_at = utcnow()

        db.session.commit()
    except Exception as e:
        logger.debug("replace_conversation_messages failed: %s", e, exc_info=True)
        with db.session.no_autoflush:
            db.session.rollback()
        raise


def _user_and_following_assistant(
    *,
    conversation_id: str,
    user_id: int,
    client_message_id: str,
) -> Tuple[Optional[AIMessage], Optional[AIMessage]]:
    user_msg = (
        AIMessage.query.filter_by(
            conversation_id=conversation_id,
            user_id=user_id,
            client_message_id=client_message_id,
            role="user",
        )
        .order_by(AIMessage.id.asc())
        .first()
    )
    if not user_msg:
        return None, None
    assistant_msg = (
        AIMessage.query.filter(
            AIMessage.conversation_id == conversation_id,
            AIMessage.user_id == user_id,
            AIMessage.role == "assistant",
            AIMessage.id > user_msg.id,
        )
        .order_by(AIMessage.id.asc())
        .first()
    )
    return user_msg, assistant_msg


def find_existing_reply_for_client_message_id(
    *,
    conversation_id: str,
    user_id: int,
    client_message_id: str,
) -> Optional[Tuple[str, int, int]]:
    """
    Best-effort idempotency: if the same client_message_id was already answered,
    return (reply_text, user_msg_id, assistant_msg_id). Otherwise None.
    """
    try:
        user_msg, assistant_msg = _user_and_following_assistant(
            conversation_id=conversation_id,
            user_id=user_id,
            client_message_id=client_message_id,
        )
        if not user_msg or not assistant_msg or not (assistant_msg.content or "").strip():
            return None
        return (assistant_msg.content, int(user_msg.id), int(assistant_msg.id))
    except Exception as e:
        logger.debug("_last_assistant_message failed: %s", e, exc_info=True)
        return None


def load_stored_chat_reply(
    *,
    conversation_id: str,
    user_id: int,
    client_message_id: str,
) -> Optional[Dict[str, Any]]:
    """Full stored reply for a client message, including structured payloads.

    Used when a dropped stream (or a duplicate POST) should receive the answer
    the original run already persisted, instead of starting another agent.
    """
    try:
        user_msg, assistant_msg = _user_and_following_assistant(
            conversation_id=conversation_id,
            user_id=user_id,
            client_message_id=client_message_id,
        )
        if not user_msg or not assistant_msg or not (assistant_msg.content or "").strip():
            return None
        meta = assistant_msg.meta if isinstance(assistant_msg.meta, dict) else {}
        return {
            "conversation_id": conversation_id,
            "reply": assistant_msg.content or "",
            "map_payload": meta.get("map_payload"),
            "chart_payload": meta.get("chart_payload"),
            "table_payload": meta.get("table_payload"),
            "sources": meta.get("sources"),
            "trace_id": meta.get("trace_id"),
            "meta": {
                "provider": meta.get("provider") or "stored",
                "model": meta.get("model"),
                "joined": True,
                "confidence": meta.get("confidence"),
                "grounding_score": meta.get("grounding_score"),
            },
        }
    except Exception as e:
        logger.debug("load_stored_chat_reply failed: %s", e, exc_info=True)
        return None


def _form_builder_cap_authorized(data: Dict[str, Any], identity: Any) -> bool:
    """True only when the request claims form-builder mode AND the server authorizes it."""
    raw_page_ctx = data.get("page_context") or {}
    claimed = raw_page_ctx.get("formBuilder") if isinstance(raw_page_ctx, dict) else None
    if not isinstance(claimed, dict) or not claimed.get("enabled"):
        return False
    if identity is None or not getattr(identity, "is_authenticated", False):
        return False
    user = getattr(identity, "user", None)
    if user is None:
        return False
    from app.utils.ai.ai_utils import authorize_form_builder_context

    return authorize_form_builder_context(
        sanitize_page_context(raw_page_ctx).get("formBuilder"),
        user_id=int(user.id),
        auth_source=getattr(identity, "auth_source", None),
    ) is not None


def parse_chat_request(
    data: Dict[str, Any],
    *,
    max_message_chars: Optional[int] = None,
    identity: Any = None,
) -> Tuple[Optional[ChatRequestParsed], Optional[str], int]:
    """
    Parse and validate chat request payload.

    ``identity`` is the resolved AI identity; the larger form-builder message cap is applied
    only when it passes ``authorize_form_builder_context`` (AI-18) - a client-asserted
    ``page_context.formBuilder.enabled`` alone never raises the cap.

    Returns:
        (parsed, error_message, status_code). If error_message is set, parsed is None.
    """
    if max_message_chars is None:
        try:
            # Form-builder requests embed extracted document/image text and legitimately
            # need a much higher limit than the general chat UI.  Use a dedicated config
            # key (AI_FORM_BUILDER_MAX_MESSAGE_CHARS) when the request comes from an
            # AUTHORIZED form-builder panel; fall back to the general limit otherwise.
            is_form_builder = _form_builder_cap_authorized(data, identity)
            if is_form_builder:
                max_message_chars = int(
                    current_app.config.get("AI_FORM_BUILDER_MAX_MESSAGE_CHARS", 16000)
                )
            else:
                max_message_chars = int(current_app.config.get("AI_MAX_MESSAGE_CHARS", 4000))
        except Exception as e:
            logger.debug("AI_MAX_MESSAGE_CHARS config invalid, using default: %s", e)
            max_message_chars = 4000

    message = (data.get("message") or "").strip()
    if not message:
        return None, "Message is required", 400
    if len(message) > max_message_chars:
        return None, "Message too long", 413

    page_context = sanitize_page_context(data.get("page_context") or {})

    conversation_id = data.get("conversation_id")
    if isinstance(conversation_id, str):
        conversation_id = conversation_id.strip() or None
        if conversation_id:
            if len(conversation_id) > 64:
                conversation_id = None
            else:
                try:
                    uuid.UUID(conversation_id)
                except Exception as e:
                    logger.debug("Invalid conversation_id UUID format: %s", e)
                    conversation_id = None
    else:
        conversation_id = None

    # Client/UI language (may be different from the message language)
    preferred_language_raw = (data.get("preferred_language") or "en")
    # AI/chat supported languages (kept consistent with chatbot prompt language support)
    allowed_langs = {"en", "fr", "es", "ar", "ru", "zh", "hi"}
    ui_language = normalize_language_code(preferred_language_raw, default="en", allowed=allowed_langs)

    # Detect language from the user's query and use it for the LLM response language.
    # This ensures: if UI is Arabic but the user asks in English, the LLM answers in English.
    detected_lang, confidence = detect_query_language(message, allowed=allowed_langs)
    preferred_language = detected_lang if confidence >= 0.20 else ui_language

    conversation_history = data.get("conversationHistory") or []
    if not isinstance(conversation_history, list):
        conversation_history = []
    # Keep the most recent items (the client typically sends oldest->newest) and bound the
    # per-item and total size on every path (edit branch, anonymous, ...).
    conversation_history = history_safety.bound_raw_history(
        conversation_history, max_items=MAX_CLIENT_CONVERSATION_HISTORY_ITEMS
    )

    client_message_id = data.get("client_message_id")
    if isinstance(client_message_id, str):
        client_message_id = client_message_id.strip() or None
        if client_message_id:
            client_message_id = client_message_id[:MAX_CLIENT_MESSAGE_ID_CHARS]
    else:
        client_message_id = None

    branch_from_edit = bool(data.get("branch_from_edit"))

    sources_cfg = _parse_sources_cfg(data.get("sources"))

    parsed = ChatRequestParsed(
        message=message,
        page_context=page_context,
        conversation_id=conversation_id,
        preferred_language=preferred_language,
        conversation_history=conversation_history,
        client_message_id=client_message_id,
        branch_from_edit=branch_from_edit,
        sources_cfg=sources_cfg,
    )
    return parsed, None, 0


def _load_stored_assistant_texts(conversation_id: str, user_id: int) -> List[str]:
    """Server-persisted (non client-supplied) assistant replies, oldest first. Best effort."""
    try:
        rows = (
            AIMessage.query.filter_by(conversation_id=conversation_id, user_id=user_id, role="assistant")
            .order_by(AIMessage.created_at.asc(), AIMessage.id.asc())
            .limit(MAX_CLIENT_CONVERSATION_HISTORY_ITEMS)
            .all()
        )
    except Exception as e:
        logger.debug("_load_stored_assistant_texts failed: %s", e)
        return []
    out: List[str] = []
    for r in rows:
        meta = r.meta if isinstance(r.meta, dict) else {}
        if meta.get("client_supplied") or meta.get("imported") or meta.get("is_error"):
            continue
        out.append(r.content or "")
    return out


def _edit_branch_history(
    parsed: ChatRequestParsed,
    *,
    stored_assistant_texts: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """The client's transcript for an edit/retry branch, made safe to persist and send to the LLM.

    It ends with the message being (re)sent and was captured before DLP ran, so its user
    turns are masked and the trailing user turn becomes ``parsed.message``: the text the
    route's DLP gate already screened (and masked where needed).

    Assistant turns are never trusted from the client (AI-4): where the conversation already
    exists server-side a client assistant turn is trusted only if its text equals a reply the
    server stored; any other assistant turn is DLP-masked, capped and flagged ``untrusted``. Only
    ``isUser``/``message`` survive, so client-forged ``tool_digest``/``trace_id`` are dropped.
    """
    history = history_safety.cap_history(
        parsed.conversation_history,
        mask_user=True,
        mask_assistant=True,
        form_builder_assistant=is_form_builder_assistant_context(parsed.page_context),
        trusted_assistant_texts=stored_assistant_texts,
    )
    if history and is_user_history_entry(history[-1]):
        history[-1] = {**history[-1], "isUser": True, "message": parsed.message}
    else:
        history.append({"isUser": True, "message": parsed.message})
    return history


def resolve_conversation_and_history(
    identity: Any,
    parsed: ChatRequestParsed,
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """
    Apply persistence rules: resolve conversation_id and conversation_history
    for the given identity (authenticated vs anonymous).

    Returns (conversation_id, conversation_history) to use for the LLM.
    For anonymous users, conversation_id is None and history is cleared.
    """
    if not getattr(identity, "is_authenticated", False) or not getattr(identity, "user", None):
        return None, []

    user_id = int(identity.user.id)
    conversation_id = parsed.conversation_id
    if not conversation_id:
        conversation_id = str(uuid.uuid4())

    history = parsed.conversation_history
    if _ai_debug_enabled():
        try:
            current_app.logger.debug(
                "AI chat resolve_conversation_and_history user_id=%s conv_id=%s branch_from_edit=%s client_history_items=%s client_message_id=%s",
                user_id,
                conversation_id,
                bool(parsed.branch_from_edit),
                len(history or []),
                parsed.client_message_id,
            )
        except Exception as e:
            logger.debug("resolve_conversation_and_history debug log failed: %s", e)
    if parsed.branch_from_edit and conversation_id and history:
        history = _edit_branch_history(
            parsed,
            stored_assistant_texts=_load_stored_assistant_texts(conversation_id, user_id),
        )
        try:
            replace_conversation_messages(
                conversation_id=conversation_id,
                user_id=user_id,
                history=history,
            )
            history = history_safety.label_untrusted_for_llm(history)
        except Exception as e_replace:
            current_app.logger.debug(
                "AI chat: failed to replace conversation on edit branch: %s", e_replace, exc_info=True
            )
            history = []
    elif conversation_id:
        history = load_conversation_history_for_llm(conversation_id, user_id)
        if _ai_debug_enabled():
            try:
                current_app.logger.debug(
                    "AI chat loaded DB history user_id=%s conv_id=%s db_items=%s",
                    user_id,
                    conversation_id,
                    len(history or []),
                )
            except Exception as e:
                logger.debug("resolve_conversation_and_history history debug log failed: %s", e)

    return conversation_id, history


def get_idempotent_reply(
    identity: Any,
    conversation_id: Optional[str],
    client_message_id: Optional[str],
) -> Optional[Tuple[str, int, int]]:
    """
    If the client resubmitted with the same client_message_id, return the
    existing assistant reply. Otherwise return None.
    """
    if not getattr(identity, "is_authenticated", False) or not getattr(identity, "user", None):
        return None
    if not conversation_id or not client_message_id:
        return None
    return find_existing_reply_for_client_message_id(
        conversation_id=conversation_id,
        user_id=int(identity.user.id),
        client_message_id=client_message_id,
    )


_MAX_ANONYMOUS_HISTORY_ITEMS = 10
_MAX_ANONYMOUS_HISTORY_MSG_CHARS = 500


def _sanitize_anonymous_history(
    history: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Validate and cap conversation history from unauthenticated callers.

    Only keep the most recent items with known-safe keys to limit prompt
    injection surface and payload size from anonymous/proxy users.
    """
    if not history:
        return []
    sanitized: List[Dict[str, Any]] = []
    for item in history[-_MAX_ANONYMOUS_HISTORY_ITEMS:]:
        if not isinstance(item, dict):
            continue
        msg = item.get("message")
        if not isinstance(msg, str):
            continue
        sanitized.append({
            "isUser": bool(item.get("isUser")),
            "message": msg[:_MAX_ANONYMOUS_HISTORY_MSG_CHARS],
        })
    return sanitized


def apply_anonymous_rules(parsed: ChatRequestParsed) -> ChatRequestParsed:
    """For anonymous users: clear conversation_id and persistence fields; cap and DLP-mask client conversation_history."""
    return ChatRequestParsed(
        message=parsed.message,
        page_context=parsed.page_context,
        conversation_id=None,
        preferred_language=parsed.preferred_language,
        conversation_history=mask_conversation_history(
            _sanitize_anonymous_history(parsed.conversation_history), mask_assistant=True
        ),
        client_message_id=None,
        branch_from_edit=False,
        sources_cfg=getattr(parsed, "sources_cfg", None),
    )
