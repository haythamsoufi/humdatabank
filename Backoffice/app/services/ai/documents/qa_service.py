"""
Document Q&A pipeline (AI-23): one retrieval + answer implementation for ``POST /answer`` and
for any other transport (the WebSocket chat QA path should call :func:`answer_document_question`
rather than re-implementing plan -> search -> filter -> deterministic answerers -> LLM).

The pipeline was extracted verbatim from ``routes/ai_documents/qa.py::answer_documents``; the
behaviour is intentionally unchanged:

1. LLM query plan (retrieval rewrite + focus country)
2. Hybrid / vector search, with a country-filter fallback when nothing matches
3. Scoring + ``min_score`` filter (second country fallback)
4. Optional full-document answering
5. Doc scoping + de-duplication, then deterministic answerers (table, metric, UPR, PNS, people)
6. Single-pass LLM answer over the top sources

The low-level helper functions still live in ``app.routes.ai_documents.qa`` / ``helpers``
(splitting those giant modules is a separate workstream), so they are imported lazily inside
:func:`answer_document_question` to keep ``services`` import-time independent of ``routes``.
"""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from flask import current_app

from app.services.ai.policies.prompt_policy import (
    build_document_qa_system_prompt,
    build_document_qa_user_prompt,
)
from app.utils.http.pagination_params import clamp_int

logger = logging.getLogger(__name__)

TOP_K_DEFAULT = 5
TOP_K_MAX = 20
MAX_DOCS_DEFAULT = 3
MAX_DOCS_MAX = 5
MIN_SCORE_DEFAULT = 0.35
MAX_QUERY_CHARS = 4000


class QARequestError(ValueError):
    """Invalid QA request payload (maps to HTTP 400)."""


class QAConfigurationError(RuntimeError):
    """The QA backend is not configured (e.g. no OpenAI key); maps to HTTP 500 with a message."""


@dataclass
class DocumentQARequest:
    query: str
    user_id: int
    user_role: str
    is_admin: bool
    top_k: int = TOP_K_DEFAULT
    file_type: Optional[str] = None
    min_score: float = MIN_SCORE_DEFAULT
    use_full_document: bool = True
    max_docs: int = MAX_DOCS_DEFAULT
    search_mode: str = "hybrid"


@dataclass
class DocumentQAResult:
    answer: str
    sources: List[Dict[str, Any]] = field(default_factory=list)
    answer_html: Optional[str] = None
    model: Optional[str] = None
    #: True when the response is the "nothing found" short-circuit (no ``model`` / ``answer_html``).
    empty: bool = False

    def to_payload(self) -> Dict[str, Any]:
        """JSON body fields in the shape ``/answer`` has always returned."""
        if self.empty:
            return {"answer": self.answer, "sources": self.sources}
        return {
            "answer": self.answer,
            "answer_html": self.answer_html,
            "sources": self.sources,
            "model": self.model,
        }


def resolve_qa_user_role(user: Any) -> str:
    """Role label used for retrieval permissioning (system_manager / admin / focal_point / user)."""
    from app.services.organization.authorization_service import AuthorizationService

    if AuthorizationService.is_system_manager(user):
        return "system_manager"
    if AuthorizationService.is_admin(user):
        return "admin"
    if AuthorizationService.has_role(user, "assignment_editor_submitter"):
        return "focal_point"
    return "user"


def _as_clean_str(value: Any) -> str:
    """Strings only: JSON like ``{"query": ["x"]}`` must not raise ``AttributeError`` (500)."""
    return value.strip() if isinstance(value, str) else ""


def parse_qa_request(data: Any, user: Any) -> DocumentQARequest:
    """Validate/clamp an ``/answer``-style payload (BE-8: no raw ``int()``/``.strip()`` on input)."""
    from app.routes.ai_documents.helpers import _is_truthy
    from app.services.organization.authorization_service import AuthorizationService

    payload = data if isinstance(data, dict) else {}
    query = _as_clean_str(payload.get("query"))
    if not query:
        raise QARequestError("Query is required")
    if len(query) > MAX_QUERY_CHARS:
        query = query[:MAX_QUERY_CHARS]

    top_k = clamp_int(payload.get("top_k"), TOP_K_DEFAULT, minimum=1, maximum=TOP_K_MAX)
    max_docs = clamp_int(payload.get("max_docs"), MAX_DOCS_DEFAULT, minimum=1, maximum=MAX_DOCS_MAX)

    try:
        min_score = float(payload.get("min_score", MIN_SCORE_DEFAULT))
    except (TypeError, ValueError, OverflowError):
        min_score = MIN_SCORE_DEFAULT
    if min_score != min_score:  # NaN
        min_score = MIN_SCORE_DEFAULT

    search_mode = _as_clean_str(payload.get("search_mode") or "hybrid").lower()
    if search_mode not in {"hybrid", "vector"}:
        search_mode = "hybrid"

    return DocumentQARequest(
        query=query,
        user_id=int(user.id),
        user_role=resolve_qa_user_role(user),
        is_admin=bool(AuthorizationService.is_admin(user) or AuthorizationService.is_system_manager(user)),
        top_k=top_k,
        file_type=_as_clean_str(payload.get("file_type")) or None,
        min_score=min_score,
        use_full_document=_is_truthy(payload.get("use_full_document", True)),
        max_docs=max_docs,
        search_mode=search_mode,
    )


def build_used_source(used: Dict[str, Any], query: str, *, snippet_builder) -> Dict[str, Any]:
    """Source card for a deterministic answer that used a single chunk."""
    used_content = (used.get("content") or "").strip()
    score = used.get("__filter_score")
    if score is None:
        score = (
            used.get("similarity_score")
            or used.get("keyword_score")
            or used.get("combined_score")
            or used.get("score")
        )
    return {
        "id": 1,
        "document_id": used.get("document_id"),
        "title": used.get("document_title"),
        "filename": used.get("document_filename"),
        "page_number": used.get("page_number"),
        "chunk_index": used.get("chunk_index"),
        "score": score,
        "rank_score": used.get("__rank_score"),
        "similarity_score": used.get("similarity_score"),
        "snippet": snippet_builder(used_content, query, max_len=1400),
    }


def top_document_id(prompt_results: List[Dict[str, Any]]) -> Optional[int]:
    """Document id of the best-ranked result (``None`` when missing/invalid)."""
    if not prompt_results:
        return None
    try:
        return int((prompt_results[0] or {}).get("document_id") or 0) or None
    except Exception as e:
        logger.debug("top document id parse failed: %s", e)
        return None


class _BilledCompletions:
    def __init__(self, inner: Any, user_id: int):
        self._inner = inner
        inner_create = inner.create

        def create(*args: Any, **kwargs: Any) -> Any:
            resp = inner_create(*args, **kwargs)
            # QA is untraced: bill each completion to the daily budget (AI-17). Never raises.
            from app.services.ai.policies.usage_budget import record_untraced_usage

            record_untraced_usage(getattr(resp, "usage", None), str(kwargs.get("model") or ""), user_id=user_id)
            return resp

        # ``__wrapped__`` keeps ``inspect.signature(client.chat.completions.create)`` truthful: the
        # helpers probe it for ``response_format`` support.
        functools.update_wrapper(create, inner_create)
        self.create = create

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _BilledChat:
    def __init__(self, inner: Any, user_id: int):
        self._inner = inner
        self.completions = _BilledCompletions(inner.completions, user_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class BilledOpenAIClient:
    """Thin proxy over an OpenAI client that records spend for every ``chat.completions.create``.

    The pipeline and helpers only use ``client.chat.completions.create``; everything else is
    delegated unchanged.
    """

    def __init__(self, client: Any, user_id: int):
        self._client = client
        self.chat = _BilledChat(client.chat, user_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def _try_hit(fn, *args) -> Any:
    try:
        return fn(*args)
    except Exception as e:
        logger.debug("%s failed: %s", getattr(fn, "__name__", "answerer"), e)
        return None


def answer_document_question(req: DocumentQARequest) -> DocumentQAResult:
    """Run the full document QA pipeline for ``req``.

    Raises :class:`QAConfigurationError` when the LLM backend is unavailable; any other
    exception propagates to the caller (the route maps it to a generic 500).
    """
    from app.services.ai import ai_settings
    from app.services.ai.documents.vector_store import AIVectorStore
    from app.services.ai.providers.openai_client import OpenAIClientUnavailable, get_openai_client
    from app.routes.ai_documents import helpers as h
    from app.routes.ai_documents import qa as q

    query = req.query
    search_mode = req.search_mode
    user_id = req.user_id
    user_role = req.user_role
    file_type = req.file_type
    min_score = req.min_score
    top_k = req.top_k
    max_docs = req.max_docs
    use_full_document = req.use_full_document

    retrieval_top_k = top_k
    if use_full_document:
        retrieval_top_k = max(top_k, max_docs * 50)
        retrieval_top_k = min(retrieval_top_k, 200)

    logger.info(
        "AI answer request: user_id=%s role=%s mode=%s top_k=%s retrieval_top_k=%s full_doc=%s max_docs=%s min_score=%s file_type=%s query=%s",
        user_id,
        user_role,
        search_mode,
        top_k,
        retrieval_top_k,
        use_full_document,
        max_docs,
        min_score,
        file_type,
        (query[:200] + "...") if len(query) > 200 else query,
    )

    vector_store = AIVectorStore()
    plan = h._plan_query_with_llm(query=query, file_type=file_type)
    retrieval_query = (plan.get("retrieval_query") or query).strip() or query
    focus_country_text = plan.get("focus_country_text")
    focus_country_id, focus_country_name = h._resolve_country_from_text(focus_country_text)

    filters: Dict[str, Any] | None = {"file_type": file_type} if file_type else {}
    if h._query_prefers_upr_documents(query):
        filters["is_api_import"] = True
        filters["is_system_document"] = False
    if focus_country_id:
        filters["country_id"] = int(focus_country_id)
    if focus_country_name:
        filters["country_name"] = str(focus_country_name)
    if not filters:
        filters = None

    def _search(search_filters):
        return h._run_document_search(
            vector_store,
            search_mode=search_mode,
            query_text=retrieval_query,
            top_k=retrieval_top_k,
            filters=search_filters,
            user_id=user_id,
            user_role=user_role,
        )

    results = _search(filters)
    if (not results) and h._has_country_filter(filters):
        results = _search(h._strip_country_filters(filters))

    if not results:
        return DocumentQAResult(answer="No relevant documents found for this query.", sources=[], empty=True)

    scored_results = h._score_retrieval_results(results, search_mode=search_mode)
    filtered_results = h._apply_min_score(scored_results, min_score=min_score)
    logger.info(
        "AI answer filter: total=%s kept=%s min_score=%s mode=%s",
        len(scored_results),
        len(filtered_results),
        min_score,
        search_mode,
    )

    if not filtered_results:
        if h._has_country_filter(filters):
            results2 = _search(h._strip_country_filters(filters))
            scored_results = h._score_retrieval_results(results2 or [], search_mode=search_mode)
            filtered_results = h._apply_min_score(scored_results, min_score=min_score)

        if not filtered_results:
            return DocumentQAResult(
                answer="No relevant documents found above the minimum score threshold.",
                sources=[],
                empty=True,
            )

    model_name = ai_settings.get_model("qa")

    def _llm_client():
        # Created lazily: deterministic answers below must keep working without an API key.
        try:
            return BilledOpenAIClient(get_openai_client(role="qa"), user_id)
        except OpenAIClientUnavailable as e:
            raise QAConfigurationError("OPENAI_API_KEY not configured") from e

    if use_full_document:
        answer_text, sources = q._answer_with_full_documents(
            client=_llm_client(),
            model_name=model_name,
            query=query,
            filtered_results=filtered_results,
            max_docs=max_docs,
            focus_country_id=focus_country_id,
            focus_country_name=focus_country_name,
            user_id=user_id,
            is_admin=req.is_admin,
            file_type=file_type,
        )
        return DocumentQAResult(
            answer=answer_text,
            answer_html=q._markdown_to_safe_html(answer_text),
            sources=sources,
            model=model_name,
        )

    filtered_results.sort(key=lambda r: (r.get("__rank_score") or 0), reverse=True)
    scoped_doc_id = q._select_doc_scope(retrieval_query, filtered_results)
    if scoped_doc_id:
        filtered_results = [r for r in filtered_results if int(r.get("document_id") or 0) == int(scoped_doc_id)]
    filtered_results = q._dedupe_retrieval_results(filtered_results)

    max_sources_in_prompt = 8
    prompt_results = filtered_results[:max_sources_in_prompt]
    keyword_cache: Dict[str, list[Dict[str, Any]]] = {}

    sources: List[Dict[str, Any]] = []
    for idx, r in enumerate(prompt_results, start=1):
        content = (r.get("content") or "").strip()
        sources.append({
            "id": idx,
            "document_id": r.get("document_id"),
            "title": r.get("document_title"),
            "filename": r.get("document_filename"),
            "page_number": r.get("page_number"),
            "chunk_index": r.get("chunk_index"),
            "score": r.get("__filter_score"),
            "rank_score": r.get("__rank_score"),
            "similarity_score": r.get("similarity_score"),
            "snippet": q._build_contextual_snippet(content, query, max_len=1400),
        })

    def _deterministic_result(answer_text: str, used_sources: List[Dict[str, Any]], model: str) -> DocumentQAResult:
        return DocumentQAResult(
            answer=answer_text,
            answer_html=q._markdown_to_safe_html(answer_text),
            sources=used_sources,
            model=model,
        )

    def _used_source(used: Dict[str, Any]) -> Dict[str, Any]:
        return build_used_source(used, query, snippet_builder=q._build_contextual_snippet)

    def _hit_with_document_fallback(try_fn, term_fn):
        """Try ``try_fn`` on the prompt results; if it misses, retry on a keyword search scoped
        to the top document (``term_fn`` gives the search text). Mirrors the original inline code."""
        hit = _try_hit(try_fn, query, prompt_results)
        if hit or not prompt_results:
            return hit
        doc_id = top_document_id(prompt_results)
        if not doc_id:
            return hit
        try:
            extra = h._keyword_search_cached(
                vector_store,
                cache=keyword_cache,
                query_text=term_fn(),
                top_k=25,
                filters={"document_id": int(doc_id)},
                user_id=user_id,
                user_role=user_role,
            )
            return try_fn(query, extra or [])
        except Exception as e:
            logger.debug("%s (document fallback) failed: %s", getattr(try_fn, "__name__", "answerer"), e)
            return None

    # 1) Table records
    deterministic = _try_hit(q._try_answer_from_table_records, query, prompt_results)
    if deterministic:
        return _deterministic_result(deterministic + " [1].", sources[:1], "table_records")

    # 2) Metric blocks
    metric_intent = q._detect_metric_intent(query)
    if metric_intent:
        metric_hit = _hit_with_document_fallback(
            q._try_answer_from_metric_blocks, lambda: q._metric_query_text(metric_intent)
        )
        if metric_hit:
            metric_answer, used = metric_hit
            return _deterministic_result(metric_answer + " [1].", [_used_source(used)], "metric_blocks")

    # 3) UPR visual / metadata
    upr_hit = _hit_with_document_fallback(
        q._try_answer_from_upr_metadata,
        lambda: (
            "Participating National Societies"
            if q._detect_participating_national_societies_intent(query)
            else "UPR visual block"
        ),
    )
    if upr_hit:
        upr_answer, used = upr_hit
        return _deterministic_result(upr_answer + " [1].", [_used_source(used)], "upr_visual")

    # 4) Participating National Societies
    pns_hit = _hit_with_document_fallback(
        q._try_answer_participating_national_societies, lambda: "Participating National Societies"
    )
    if pns_hit:
        pns_answer, used = pns_hit
        return _deterministic_result(
            pns_answer + " [1].", [_used_source(used)], "participating_national_societies_blocks"
        )

    # 5) People reached / to be reached
    def _people_term() -> str:
        category = q._detect_people_reached_intent(query)
        if category:
            return q._people_reached_query_text(category, to_be=q._is_people_to_be_reached_query(query))
        return "people to be reached" if q._is_people_to_be_reached_query(query) else "people reached"

    people_hit = _hit_with_document_fallback(q._try_answer_people_reached, _people_term)
    if people_hit:
        people_answer, used = people_hit
        return _deterministic_result(
            people_answer + " [1].",
            [_used_source(used)],
            "people_to_be_reached_blocks" if q._is_people_to_be_reached_query(query) else "people_reached_blocks",
        )

    # 6) Single-pass LLM answer over the top sources
    source_blocks = []
    for s in sources:
        page_info = f"Page {s['page_number']}" if s.get("page_number") else "Page N/A"
        source_blocks.append(
            f"[{s['id']}] {s.get('title') or s.get('filename') or 'Document'} "
            f"({s.get('filename') or ''}, {page_info})\n{s.get('snippet')}"
        )

    sources_text = "\n\n".join(source_blocks)
    user_prompt = build_document_qa_user_prompt(query, sources_text)

    response = h._openai_chat_completions_create(
        _llm_client(),
        model_name=model_name,
        messages=[
            {"role": "system", "content": build_document_qa_system_prompt()},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
        max_completion_tokens=800,
    )

    answer_text = response.choices[0].message.content or ""
    logger.info(
        "AI answer response: user_id=%s role=%s mode=%s sources=%s",
        user_id,
        user_role,
        search_mode,
        len(sources),
    )
    return DocumentQAResult(
        answer=answer_text,
        answer_html=q._markdown_to_safe_html(answer_text),
        sources=sources,
        model=model_name,
    )


# Compatibility alias only — the live prompt text lives in prompt_policy.
SINGLE_PASS_SYSTEM_PROMPT = build_document_qa_system_prompt()
