"""
Shared helper functions for the AI documents package.

Route-only permission and library-filter helpers live here. Storage, IFRC
download, JSON/LLM, and search primitives are re-exported from
``app.services.ai.documents.pipeline_helpers`` so the route module and the
service module do not keep two copies of the same functions.
"""

from typing import Dict

from app.extensions import db
from app.services.ai.documents.pipeline_helpers import (  # noqa: F401
    IFRC_APPEALS_TITLE_YEAR_RE,
    MAX_AI_DOCUMENT_SIZE,
    _NO_RELEVANT_INFO_SENTINEL,
    _NUM_RE,
    _YEAR_RANGE_RE,
    _YEAR_RE,
    _ai_doc_exists,
    _ai_doc_source_ready,
    _ai_doc_storage_delete,
    _apply_min_score,
    _coerce_json_object,
    _download_ifrc_document,
    _extract_years_from_query,
    _get_ifrc_basic_auth,
    _has_country_filter,
    _ifrc_get_with_validated_redirects,
    _ifrc_url_basename,
    _ifrc_url_match_variants,
    _is_truthy,
    _keyword_search_cached,
    _norm_key,
    _normalize_ifrc_source_url,
    _openai_chat_completions_create,
    _plan_query_with_llm,
    _query_prefers_upr_documents,
    _release_inflight_document,
    _resolve_country_from_text,
    _run_document_search,
    _score_retrieval_results,
    _strip_country_filters,
    _summarize_processing_error,
    _supports_kwarg,
    _try_claim_inflight_document,
    _validate_ifrc_fetch_url,
)

# RBAC: AI Knowledge Base and legacy document-admin API callers.
AI_DOCUMENTS_MANAGE_PERMISSIONS = ("admin.ai.manage", "admin.documents.manage")


def _can_manage_ai_documents(user=None) -> bool:
    """True for admins and holders of ``admin.documents.manage`` / ``admin.ai.manage``.

    Single definition for every AI-document route (management, upload, ...); defaults to
    ``current_user`` when no user is passed.
    """
    from flask_login import current_user as _current_user

    from app.services.organization.authorization_service import AuthorizationService

    u = user if user is not None else _current_user
    return AuthorizationService.is_admin(u) or any(
        AuthorizationService.has_rbac_permission(u, perm) for perm in AI_DOCUMENTS_MANAGE_PERMISSIONS
    )

# ---------------------------------------------------------------------------
# AI Knowledge Base list filters (shared by admin page + /api/ai/documents/)
# ---------------------------------------------------------------------------


def parse_ai_document_library_filters(args) -> Dict[str, str]:
    """Extract filter params from Flask request.args or any mapping."""
    def _get(key: str) -> str:
        raw = args.get(key, "") if hasattr(args, "get") else ""
        return (raw or "").strip()

    return {
        "status": _get("status"),
        "file_type": _get("file_type"),
        "category": _get("category"),
        "language": _get("language"),
        "q": _get("q"),
    }


def ai_document_library_filters_active(filters: Dict[str, str]) -> bool:
    """True when any library filter param is non-empty."""
    return any((filters or {}).get(k) for k in ("status", "file_type", "category", "language", "q"))


def apply_ai_document_library_filters(query, filters: Dict[str, str]):
    """
    Apply Knowledge Base filter params to an AIDocument query.
    Mirrors knowledge_base() / list_documents() filter semantics.
    """
    from app.models import AIDocument
    from app.utils.database.sql_utils import safe_ilike_pattern

    status = (filters or {}).get("status") or ""
    file_type = (filters or {}).get("file_type") or ""
    category = (filters or {}).get("category") or ""
    language = (filters or {}).get("language") or ""
    search_query = (filters or {}).get("q") or ""

    if status:
        query = query.filter(AIDocument.processing_status == status)
    if file_type:
        query = query.filter(AIDocument.file_type == file_type)
    if category:
        query = query.filter(AIDocument.document_category == category)
    if language:
        query = query.filter(AIDocument.document_language == language)
    if search_query:
        safe_pattern = safe_ilike_pattern(search_query)
        query = query.filter(
            db.or_(
                AIDocument.title.ilike(safe_pattern),
                AIDocument.filename.ilike(safe_pattern),
            )
        )
    return query


def compute_ai_document_status_stats(query) -> Dict[str, int]:
    """Return document status counts for rows matching *query*."""
    from app.models import AIDocument

    return {
        "total_documents": query.count(),
        "completed": query.filter(AIDocument.processing_status == "completed").count(),
        "pending": query.filter(AIDocument.processing_status == "pending").count(),
        "processing": query.filter(AIDocument.processing_status == "processing").count(),
        "failed": query.filter(AIDocument.processing_status == "failed").count(),
    }
