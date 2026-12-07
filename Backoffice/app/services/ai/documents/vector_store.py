"""
AI Vector Store Service

Manages storage and retrieval of document embeddings using pgvector.
Provides efficient similarity search and hybrid search capabilities.
"""

import hashlib
import json
import logging
import re
from datetime import date, datetime
from typing import List, Dict, Any, Optional, Tuple
from sqlalchemy import and_, or_, text, func, literal_column, inspect as sa_inspect
from sqlalchemy.orm import joinedload
from sqlalchemy.exc import IntegrityError
from flask import current_app

from app.extensions import db
from app.models import AIDocument, AIDocumentChunk, AIEmbedding, Country
from app.models.embeddings import ai_document_countries
from app.services.ai.documents.embedding import AIEmbeddingService, EmbeddingCache
from app.utils.database.sql_utils import ilike_contains, safe_ilike_pattern

logger = logging.getLogger(__name__)

# Keyword search bounds. The ILIKE fallback is a sequential scan of ai_document_chunks (no trigram
# index exists), so the number and size of the patterns it may OR together is capped.
KEYWORD_FALLBACK_MAX_TERMS = 8
KEYWORD_FALLBACK_MIN_LEN = 3
KEYWORD_FALLBACK_MAX_LEN = 64


def chunk_fts_vector():
    """``to_tsvector('simple', ai_document_chunks.content)``.

    Must stay textually identical to the GIN index ``idx_ai_document_chunk_content_fts``
    (migration ``add_ai_chunks_fts_gin`` / ``AIDocumentChunk.__table_args__``), otherwise PostgreSQL
    cannot use the index and every ``@@`` match scans the whole table. Every full-text predicate on
    chunk content must go through this function (asserted by a DB-free test).

    The text-search config is rendered as a ``'simple'::regconfig`` literal rather than a bound
    parameter, so the planner sees the same constant as in the index definition regardless of the
    driver (psycopg2 inlines parameters client-side; server-side binding, e.g. psycopg3 or a
    generic cached plan, would otherwise hide the constant and skip the index).
    """
    return func.to_tsvector(literal_column("'simple'::regconfig"), AIDocumentChunk.content)


def keyword_fallback_terms(query_text: Optional[str]) -> List[str]:
    """Distinct lower-cased terms (letters/digits/``_``/``-`` runs) for the ILIKE fallback.

    Bounded: terms shorter than ``KEYWORD_FALLBACK_MIN_LEN`` are dropped, longer ones truncated to
    ``KEYWORD_FALLBACK_MAX_LEN``, and at most ``KEYWORD_FALLBACK_MAX_TERMS`` are kept (first seen
    wins). Wildcards and quotes never survive tokenisation, and the patterns built from the terms
    are escaped again with the shared LIKE helper.
    """
    seen: List[str] = []
    for raw in re.findall(r"[\w-]+", (query_text or "")[:2000].lower()):
        term = raw.strip("-_")[:KEYWORD_FALLBACK_MAX_LEN]
        if len(term) < KEYWORD_FALLBACK_MIN_LEN or term in seen:
            continue
        seen.append(term)
        if len(seen) >= KEYWORD_FALLBACK_MAX_TERMS:
            break
    return seen


def _parse_filter_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def document_covers_date_range_clause(date_range):
    """
    Match ``document_date`` or any year in ``extra_metadata.coverage_years``.

    A file filed under several catalog years keeps one embedding. Year filters
    still match every year that file was published under.
    """
    if not date_range:
        return None
    min_raw, max_raw = None, None
    if isinstance(date_range, (list, tuple)) and len(date_range) >= 2:
        min_raw, max_raw = date_range[0], date_range[1]
    elif isinstance(date_range, dict):
        min_raw, max_raw = date_range.get("min"), date_range.get("max")
    else:
        return None
    try:
        min_d = _parse_filter_date(min_raw)
        max_d = _parse_filter_date(max_raw)
    except (TypeError, ValueError):
        return None
    if min_d is None and max_d is None:
        return None

    date_clauses = []
    if min_d is not None:
        date_clauses.append(AIDocument.document_date >= min_d)
    if max_d is not None:
        date_clauses.append(AIDocument.document_date <= max_d)

    overlap = text(
        """
        EXISTS (
          SELECT 1
          FROM jsonb_array_elements_text(
            CASE
              WHEN ai_documents.extra_metadata IS NOT NULL
               AND jsonb_typeof((ai_documents.extra_metadata)::jsonb -> 'coverage_years') = 'array'
              THEN (ai_documents.extra_metadata)::jsonb -> 'coverage_years'
              ELSE '[]'::jsonb
            END
          ) AS cov(yr)
          WHERE cov.yr ~ '^[0-9]{4}$'
            AND (:coverage_year_min IS NULL OR cov.yr::int >= :coverage_year_min)
            AND (:coverage_year_max IS NULL OR cov.yr::int <= :coverage_year_max)
        )
        """
    ).bindparams(
        coverage_year_min=min_d.year if min_d is not None else None,
        coverage_year_max=max_d.year if max_d is not None else None,
    )
    if not date_clauses:
        return overlap
    return or_(and_(*date_clauses), overlap)


def apply_date_range_filter(query, date_range):
    clause = document_covers_date_range_clause(date_range)
    if clause is None:
        return query
    return query.filter(clause)


class VectorStoreError(Exception):
    """Raised when vector store operations fail."""
    pass


# pgvector HNSW: an index scan yields at most ``hnsw.ef_search`` candidates (default 40, hard max
# 1000) *before* WHERE filters and LIMIT are applied, so a filtered ``LIMIT k`` query can silently
# return fewer than k rows (or none) unless ef_search is raised for the transaction.
_HNSW_EF_SEARCH_DEFAULT = 40
_HNSW_EF_SEARCH_MAX = 1000


def compute_ef_search(top_k: int, *, filtered: bool, overfetch: int = 8, base: int = _HNSW_EF_SEARCH_DEFAULT) -> int:
    """``hnsw.ef_search`` for a query wanting ``top_k`` rows (pure; unit-tested).

    Never below ``top_k`` (LIMIT larger than ef_search is truncated by the index) and multiplied
    by ``overfetch`` when WHERE filters will discard candidates after the index scan.
    """
    try:
        k = max(1, int(top_k))
    except (TypeError, ValueError):
        k = 1
    want = k * max(1, int(overfetch)) if filtered else k
    return max(1, min(_HNSW_EF_SEARCH_MAX, max(int(base), want)))


class AIVectorStore:
    """
    Service for managing document embeddings in pgvector.

    Features:
    - Store and retrieve embeddings
    - Cosine similarity search
    - Hybrid search (vector + keyword)
    - Filtered search by metadata
    - Permission-aware search
    """

    def __init__(self):
        """Initialize the vector store."""
        self.embedding_service = AIEmbeddingService()
        # Per-instance cache: avoids redundant embedding API calls for repeated queries within a session.
        self._query_cache = EmbeddingCache(max_size=500)

    def _get_cached_embedding(self, text: str) -> Tuple[List[float], float]:
        """Return embedding for text, using the per-instance cache to avoid redundant API calls."""
        cache_key = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
        cached = self._query_cache.get(cache_key)
        if cached is not None:
            logger.debug("Embedding cache hit for query (key=%s)", cache_key[:12])
            return cached
        embedding, cost = self.embedding_service.generate_embedding(text)
        self._query_cache.set(cache_key, embedding, cost)
        return embedding, cost

    def clear_embedding_cache(self) -> None:
        """Clear the per-instance embedding cache (e.g. after model change or admin action)."""
        self._query_cache.clear()
        logger.info("AIVectorStore: embedding cache cleared")

    def _current_embedding_clauses(self):
        """Predicates restricting a query to embeddings made by the *current* model/dimension.

        Vectors from another model live in a different space; ranking them against the current
        query embedding is meaningless, so stale rows are excluded until re-embedded (AI-7).
        """
        return (
            AIEmbedding.model == self.embedding_service.model,
            AIEmbedding.dimensions == int(self.embedding_service.configured_dimensions),
        )

    def _tune_ann_search(self, top_k: int, *, filtered: bool) -> None:
        """Best-effort ``hnsw.ef_search`` for this transaction (see :func:`compute_ef_search`).

        Runs in a savepoint so a pgvector build without the parameter (older versions, ivfflat)
        cannot poison the surrounding transaction.
        """
        try:
            overfetch = int(current_app.config.get("AI_VECTOR_FILTER_OVERFETCH", 8))
            base = int(current_app.config.get("AI_VECTOR_EF_SEARCH", _HNSW_EF_SEARCH_DEFAULT))
        except Exception:
            overfetch, base = 8, _HNSW_EF_SEARCH_DEFAULT
        ef = compute_ef_search(top_k, filtered=filtered, overfetch=overfetch, base=base)
        try:
            with db.session.begin_nested():
                db.session.execute(
                    text("SELECT set_config('hnsw.ef_search', :v, true)"), {"v": str(ef)}
                )
        except Exception as e:
            logger.debug("hnsw.ef_search not applied (%s): %s", ef, e)

    def _base_similarity_query(self, query_embedding: List[float], *, system_only: bool = False):
        """Chunk/embedding/document join for vector search.

        Selects ``AIEmbedding.model`` (not the entity, so the vector is not loaded) and the cosine
        similarity. Callers order by :meth:`_distance_order` — ``ORDER BY <=> ASC`` is the only
        ordering a pgvector ANN index can serve; ``ORDER BY similarity DESC`` (``1 - distance``)
        forces a sequential scan + sort.
        """
        query = (
            db.session.query(
                AIEmbedding.model,
                AIDocumentChunk,
                AIDocument,
                (1 - AIEmbedding.embedding.cosine_distance(query_embedding)).label('similarity'),
            )
            .join(AIDocumentChunk, AIEmbedding.chunk_id == AIDocumentChunk.id)
            .join(AIDocument, AIEmbedding.document_id == AIDocument.id)
            .filter(
                AIDocument.searchable == True,
                AIDocument.processing_status == 'completed',
                *self._current_embedding_clauses(),
            )
        )
        if system_only:
            query = query.filter(AIDocument.submitted_document_id.isnot(None))
        return query

    @staticmethod
    def _distance_order(query_embedding: List[float]):
        return AIEmbedding.embedding.cosine_distance(query_embedding).asc()

    # Temporal signals that indicate the user wants the most recent information
    _TEMPORAL_SIGNALS_RE = re.compile(
        r"\b(latest|recent|current|newest|new|now|today|this year|last year|"
        r"most recent|up to date|updated|2024|2025|2026)\b",
        re.IGNORECASE,
    )

    @staticmethod
    def _has_temporal_signal(query: str) -> bool:
        """Return True if the query contains recency signals."""
        return bool(AIVectorStore._TEMPORAL_SIGNALS_RE.search(query or ""))

    @staticmethod
    def _apply_temporal_boost(
        results: List[Dict[str, Any]],
        boost_factor: float = 0.05,
    ) -> List[Dict[str, Any]]:
        """
        Boost combined_score for results from more recent documents.
        Documents with a known document_date get a small recency bonus;
        documents without a date are not penalised.
        """
        today = date.today()
        for r in results:
            doc_date_raw = r.get("document_date")
            if not doc_date_raw:
                continue
            try:
                if isinstance(doc_date_raw, str):
                    doc_date = date.fromisoformat(doc_date_raw[:10])
                else:
                    doc_date = doc_date_raw
                # Days since the doc was published (0 = today, larger = older)
                age_days = max(0, (today - doc_date).days)
                # Recency bonus decays over ~5 years (1825 days)
                recency_bonus = boost_factor * max(0.0, 1.0 - age_days / 1825.0)
                r["combined_score"] = r.get("combined_score", 0.0) + recency_bonus
            except Exception as e:
                logger.debug("Temporal boost: could not parse date for result: %s", e)
        return results

    @staticmethod
    def _country_id_filter(country_id: int):
        """
        Build a filter condition that matches documents related to a country_id.

        Matches documents where:
        - Legacy country_id matches, OR
        - Country is in the M2M ai_document_countries table, OR
        - Document has geographic_scope = 'global' (applies to all countries)
        """
        return db.or_(
            AIDocument.country_id == country_id,
            AIDocument.id.in_(
                db.select(ai_document_countries.c.ai_document_id).where(
                    ai_document_countries.c.country_id == country_id
                )
            ),
            AIDocument.geographic_scope == 'global',
        )

    @staticmethod
    def _chunk_has_boostable_content(result: Dict[str, Any]) -> bool:
        """Return True when the chunk is long enough to earn non-relevance ranking boosts."""
        try:
            min_tokens = int(current_app.config.get("AI_MIN_TOKENS_FOR_KEYWORD_BOOST", 22))
        except Exception:
            min_tokens = 22
        token_count = result.get("token_count")
        if token_count is None:
            content = (result.get("content") or "").strip()
            token_count = max(1, len(content) // 4) if content else 0
        try:
            return int(token_count) >= max(1, min_tokens)
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _apply_require_phrase_filter(query, phrase: str | None):
        """Hard AND filter: chunk content must contain the literal phrase (FTS phraseto_tsquery)."""
        raw = (phrase or "").strip()
        if not raw:
            return query
        phrase_ts = func.phraseto_tsquery("simple", raw)
        ts_vector = chunk_fts_vector()
        return query.filter(ts_vector.op("@@")(phrase_ts))

    @staticmethod
    def _document_ids_filter(document_ids):
        """Match only these documents. An empty list matches nothing."""
        cleaned = []
        for item in document_ids or []:
            try:
                cleaned.append(int(item))
            except (TypeError, ValueError):
                continue
        unique = sorted(set(cleaned))
        if not unique:
            return AIDocument.id == -1
        return AIDocument.id.in_(unique)

    @staticmethod
    def _country_ids_filter(country_ids: List[int]):
        """Match documents related to any of the given country IDs (OR)."""
        unique_ids = sorted({int(cid) for cid in country_ids if cid is not None})
        if not unique_ids:
            return AIDocument.id == -1
        if len(unique_ids) == 1:
            return AIVectorStore._country_id_filter(unique_ids[0])
        return db.or_(*[AIVectorStore._country_id_filter(cid) for cid in unique_ids])

    @staticmethod
    def _country_name_filter(country_name: str):
        """
        Build a filter condition that matches documents by country name.

        Matches via legacy fields, M2M relationship, or global scope.
        Uses safe_ilike_pattern to prevent SQL injection via user-supplied filters.
        """
        cn = (country_name or "").strip()
        if not cn:
            return AIDocument.geographic_scope == 'global'
        exact_pat = safe_ilike_pattern(cn, prefix=False, suffix=False)
        contains_pat = safe_ilike_pattern(cn)
        return db.or_(
            AIDocument.country_name.ilike(exact_pat),
            AIDocument.country_name.ilike(contains_pat),
            AIDocument.country.has(Country.name.ilike(exact_pat)),
            AIDocument.country.has(Country.name.ilike(contains_pat)),
            AIDocument.countries.any(Country.name.ilike(exact_pat)),
            AIDocument.countries.any(Country.name.ilike(contains_pat)),
            AIDocument.geographic_scope == 'global',
        )

    @staticmethod
    def _document_storage_ready(document: AIDocument) -> bool:
        from app.routes.ai_documents.helpers import _ai_doc_source_ready

        return bool(getattr(document, "storage_path", None) and _ai_doc_source_ready(document))

    @staticmethod
    def _format_chunk_result(
        chunk: AIDocumentChunk,
        document: AIDocument,
        *,
        similarity_score: Optional[float] = None,
        keyword_score: Optional[float] = None,
        embedding_model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build a single result dict from chunk + document. Reduces duplication across search methods.

        ``embedding_model`` is just the model name: search queries select ``AIEmbedding.model``
        instead of the whole ``AIEmbedding`` row so the 1536-float vector is never loaded or carried
        into result objects (AI-14b).
        """
        try:
            doc_country_name = (
                (document.country.name if getattr(document, "country", None) else None)
                or getattr(document, "country_name", None)
            )
        except Exception as e:
            logger.debug("_format_chunk_result: doc_country_name failed: %s", e)
            doc_country_name = getattr(document, "country_name", None)
        try:
            doc_country_iso3 = getattr(getattr(document, "country", None), "iso3", None)
        except Exception as e:
            logger.debug("_format_chunk_result: doc_country_iso3 failed: %s", e)
            doc_country_iso3 = None

        # Build multi-country list (include region so callers can filter by platform's country map)
        try:
            doc_countries = [
                {
                    "id": c.id,
                    "name": c.name,
                    "iso3": getattr(c, "iso3", None),
                    "region": getattr(c, "region", None),
                }
                for c in (document.countries or [])
            ]
        except Exception as e:
            logger.debug("_format_chunk_result: doc_countries failed: %s", e)
            doc_countries = []

        # Serialize document_date safely
        raw_doc_date = getattr(document, "document_date", None)
        doc_date_str = raw_doc_date.isoformat() if raw_doc_date else None

        out: Dict[str, Any] = {
            "chunk_id": chunk.id,
            "chunk_public_id": str(chunk.public_id) if getattr(chunk, "public_id", None) else None,
            "document_id": document.id,
            "document_public_id": (
                str(document.public_id) if getattr(document, "public_id", None) else None
            ),
            "document_title": document.title,
            "document_filename": document.filename,
            "document_type": document.file_type,
            "document_country_id": getattr(document, "country_id", None),
            "document_country_name": doc_country_name,
            "document_country_iso3": doc_country_iso3,
            "document_geographic_scope": getattr(document, "geographic_scope", None),
            "document_countries": doc_countries,
            "is_system_document": getattr(document, "submitted_document_id", None) is not None,
            "is_api_import": getattr(document, "source_url", None) is not None,
            "chunk_index": chunk.chunk_index,
            "page_number": chunk.page_number,
            "section_title": chunk.section_title,
            "content": chunk.content,
            "token_count": chunk.token_count,
            # Enriched provenance metadata
            "document_date": doc_date_str,
            "document_language": getattr(document, "document_language", None),
            "document_category": getattr(document, "document_category", None),
            "source_organization": getattr(document, "source_organization", None),
            "source_url": (getattr(document, "source_url", None) or "").strip() or None,
            "has_local_file": bool(
                getattr(document, "storage_path", None)
                and AIVectorStore._document_storage_ready(document)
            ),
            "quality_score": getattr(document, "quality_score", None),
            # Chunk semantic metadata
            "semantic_type": getattr(chunk, "semantic_type", None),
            "heading_hierarchy": getattr(chunk, "heading_hierarchy", None),
        }
        if similarity_score is not None:
            out["similarity_score"] = float(similarity_score)
        if keyword_score is not None:
            out["keyword_score"] = float(keyword_score)
        if embedding_model is not None:
            out["metadata"] = {
                **(chunk.extra_metadata or {}),
                "embedding_model": embedding_model,
            }
        return out

    @staticmethod
    def _apply_document_permission_filters(query, user_id: Optional[int], user_role: Optional[str], principal=None):
        """
        Restrict a query that joins AIDocument to documents the caller may read.

        Delegates to ``app.services.ai.documents.access`` (the single ACL authority). ``user_role`` is only
        honoured as the internal ``system_manager`` marker when no ``user_id`` is given; otherwise the
        principal is recomputed from the database.
        """
        from app.services.ai.documents.access import (
            apply_document_read_filter,
            principal_for_legacy_args,
        )

        return apply_document_read_filter(query, principal or principal_for_legacy_args(user_id, user_role))

    def store_document_embeddings(
        self,
        document_id: int,
        chunks_with_embeddings: List[Tuple[AIDocumentChunk, List[float], float]],
        *,
        replace: bool = False,
    ) -> int:
        """
        Store embeddings for document chunks.

        Args:
            document_id: ID of the parent document
            chunks_with_embeddings: List of (chunk, embedding_vector, cost) tuples
            replace: delete the document's existing embeddings in the *same transaction* as the
                inserts (single commit at the end), so a failure rolls back to the old vectors
                instead of leaving the document without any (used by :meth:`reindex_document`).

        Returns:
            Number of embeddings stored

        Raises:
            VectorStoreError: If storage fails
        """
        try:
            stored_count = 0
            total_cost = 0.0

            if replace:
                AIEmbedding.query.filter_by(document_id=document_id).delete(synchronize_session=False)

            # IMPORTANT: chunks may be committed/expired or even concurrently deleted/recreated
            # (e.g. duplicate import workers). Never rely on attribute refresh of ORM instances
            # here; extract identity safely and verify rows still exist for this document.
            chunk_id_to_payload: Dict[int, Tuple[List[float], float]] = {}
            for c, vec, cost in chunks_with_embeddings:
                cid: Optional[int] = None
                try:
                    ident = sa_inspect(c).identity
                    if ident and len(ident) > 0 and ident[0] is not None:
                        cid = int(ident[0])
                except Exception as e:
                    logger.debug("store_embeddings: chunk identity inspect failed: %s", e)
                    cid = None
                if cid is None:
                    # Fallback (best-effort); avoid crashing on ObjectDeletedError
                    try:
                        raw = getattr(c, "id", None)
                        cid = int(raw) if raw is not None else None
                    except Exception as e:
                        logger.debug("store_embeddings: chunk id fallback failed: %s", e)
                        cid = None
                if cid is None:
                    continue
                chunk_id_to_payload[cid] = (vec, cost)

            chunk_ids = list(chunk_id_to_payload.keys())
            existing_by_chunk_id: Dict[int, AIEmbedding] = {}
            if chunk_ids:
                for e in AIEmbedding.query.filter(AIEmbedding.chunk_id.in_(chunk_ids)).all():
                    existing_by_chunk_id[int(e.chunk_id)] = e

            # Only store embeddings for chunks that still exist (and belong to this document).
            # This prevents FK errors and makes concurrent processing degrade safely.
            existing_chunk_ids: set[int] = set()
            if chunk_ids:
                rows = (
                    db.session.query(AIDocumentChunk.id)
                    .filter(AIDocumentChunk.document_id == document_id)
                    .filter(AIDocumentChunk.id.in_(chunk_ids))
                    .all()
                )
                existing_chunk_ids = {int(r[0]) for r in rows if r and r[0] is not None}

            for chunk_id, (embedding_vector, cost) in chunk_id_to_payload.items():
                if chunk_id not in existing_chunk_ids:
                    logger.warning(
                        "Skipping embedding storage for missing chunk_id=%s document_id=%s (likely concurrent reprocess/delete)",
                        chunk_id,
                        document_id,
                    )
                    continue
                # Safety: ensure vectors match configured dimensions (prevents DB corruption)
                self.embedding_service._validate_dimensions(embedding_vector)  # type: ignore[attr-defined]

                existing = existing_by_chunk_id.get(int(chunk_id))

                if existing:
                    existing.embedding = embedding_vector
                    existing.model = self.embedding_service.model
                    existing.dimensions = len(embedding_vector)
                    existing.generation_cost_usd = cost
                else:
                    # Handle race where another worker inserts the same chunk_id embedding.
                    try:
                        with db.session.begin_nested():
                            emb = AIEmbedding(
                                document_id=document_id,
                                chunk_id=chunk_id,
                                embedding=embedding_vector,
                                model=self.embedding_service.model,
                                dimensions=len(embedding_vector),
                                generation_cost_usd=cost,
                            )
                            db.session.add(emb)
                            db.session.flush()
                            existing_by_chunk_id[int(chunk_id)] = emb
                    except IntegrityError:
                        # Could be a unique-race (another worker inserted) OR a FK race
                        # (chunk deleted after our existence check). Distinguish by re-checking chunk.
                        still_exists = (
                            db.session.query(AIDocumentChunk.id)
                            .filter(AIDocumentChunk.document_id == document_id)
                            .filter(AIDocumentChunk.id == chunk_id)
                            .scalar()
                        )
                        if not still_exists:
                            logger.warning(
                                "Skipping embedding insert for chunk_id=%s document_id=%s (chunk disappeared during insert)",
                                chunk_id,
                                document_id,
                            )
                            continue

                        # Another worker likely inserted; fetch and update.
                        emb = AIEmbedding.query.filter_by(chunk_id=chunk_id).one_or_none()
                        if emb:
                            emb.embedding = embedding_vector
                            emb.model = self.embedding_service.model
                            emb.dimensions = len(embedding_vector)
                            emb.generation_cost_usd = cost
                            existing_by_chunk_id[int(chunk_id)] = emb
                        else:
                            # If it still doesn't exist, re-raise to surface unexpected constraints.
                            raise

                stored_count += 1
                total_cost += cost

            db.session.commit()

            # Keep document total_embeddings in sync for stats and Knowledge Base
            doc = db.session.get(AIDocument, document_id)
            if doc is not None:
                actual_count = (
                    db.session.query(func.count(AIEmbedding.id))
                    .filter(AIEmbedding.document_id == document_id)
                    .scalar()
                )
                doc.total_embeddings = int(actual_count or 0)
                db.session.commit()

            logger.info(f"Stored {stored_count} embeddings for document {document_id}, cost: ${total_cost:.4f}")
            return stored_count

        except Exception as e:
            db.session.rollback()
            logger.error(f"Failed to store embeddings: {e}", exc_info=True)
            raise VectorStoreError(f"Failed to store embeddings: {e}")

    def search_similar(
        self,
        query_text: str,
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Search for similar document chunks using vector similarity.

        Args:
            query_text: Text to search for
            top_k: Number of results to return
            filters: Optional filters (document_id, file_type, etc.)
            user_id: User ID for permission filtering
            user_role: User role for permission filtering

        Returns:
            List of matching chunks with similarity scores and metadata

        Raises:
            VectorStoreError: If search fails
        """
        try:
            query_embedding, _ = self._get_cached_embedding(query_text)
            return self._search_similar_with_embedding(
                query_embedding=query_embedding,
                query_text=query_text,
                top_k=top_k,
                filters=filters,
                user_id=user_id,
                user_role=user_role,
            )

        except Exception as e:
            logger.error(f"Vector search failed: {e}", exc_info=True)
            try:
                db.session.rollback()
            except Exception as rb_err:
                logger.debug("Vector search: rollback after error failed: %s", rb_err)
            raise VectorStoreError(f"Vector search failed: {e}")

    def _search_similar_with_embedding(
        self,
        query_embedding: List[float],
        query_text: str,
        top_k: int = 5,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Vector search using a pre-computed embedding (avoids redundant API calls).
        Same logic as search_similar but skips embedding generation.
        """
        try:
            query_preview = (query_text[:200] + '...') if len(query_text) > 200 else query_text
            logger.info(
                "Vector search start: top_k=%s filters=%s user_id=%s role=%s query=%s",
                top_k,
                filters,
                user_id,
                user_role,
                query_preview
            )

            # Build base query with similarity search (using provided embedding)
            similarity_query = self._base_similarity_query(query_embedding)
            try:
                similarity_query = similarity_query.options(joinedload(AIDocument.country))
            except Exception as e:
                logger.debug("_search_similar_with_embedding: joinedload country failed: %s", e)

            similarity_query = self._apply_document_permission_filters(
                similarity_query, user_id, user_role
            )

            # Apply custom filters
            if filters:
                if filters.get("country_ids"):
                    similarity_query = similarity_query.filter(
                        self._country_ids_filter(list(filters["country_ids"]))
                    )
                elif "country_id" in filters and filters.get("country_id"):
                    similarity_query = similarity_query.filter(self._country_id_filter(int(filters["country_id"])))
                if filters.get("document_ids") is not None:
                    similarity_query = similarity_query.filter(self._document_ids_filter(filters.get("document_ids")))
                if "document_id" in filters:
                    similarity_query = similarity_query.filter(AIDocument.id == filters["document_id"])
                if "file_type" in filters:
                    similarity_query = similarity_query.filter(AIDocument.file_type == filters["file_type"])
                if "user_id" in filters:
                    similarity_query = similarity_query.filter(AIDocument.user_id == filters["user_id"])
                # Source filters (optional):
                # - is_api_import: True => documents imported from external API (AIDocument.source_url IS NOT NULL)
                # - is_system_document: True => documents uploaded via the system (AIDocument.submitted_document_id IS NOT NULL)
                if "is_api_import" in filters:
                    if filters.get("is_api_import") is True:
                        similarity_query = similarity_query.filter(AIDocument.source_url.isnot(None))
                    elif filters.get("is_api_import") is False:
                        similarity_query = similarity_query.filter(AIDocument.source_url.is_(None))
                if "is_system_document" in filters:
                    if filters.get("is_system_document") is True:
                        similarity_query = similarity_query.filter(AIDocument.submitted_document_id.isnot(None))
                    elif filters.get("is_system_document") is False:
                        similarity_query = similarity_query.filter(AIDocument.submitted_document_id.is_(None))
                if "workflow_role" in filters and (filters.get("workflow_role") or "").strip():
                    role_val = str(filters["workflow_role"]).strip()
                    role_json = json.dumps([role_val])
                    similarity_query = similarity_query.filter(
                        text("(ai_documents.extra_metadata->'roles')::jsonb @> CAST(:workflow_role_json AS jsonb)").bindparams(workflow_role_json=role_json)
                    )
                if "country_name" in filters and (filters.get("country_name") or "").strip():
                    similarity_query = similarity_query.filter(self._country_name_filter(filters["country_name"]))
                # Optional date_range filter: {"min": date, "max": date} or (min_date, max_date)
                if filters.get("date_range"):
                    similarity_query = apply_date_range_filter(similarity_query, filters.get("date_range"))
                if filters.get("require_phrase"):
                    similarity_query = self._apply_require_phrase_filter(
                        similarity_query, filters["require_phrase"]
                    )

            # Order by distance ASC (index-usable) and limit. The ACL predicate is always a post-index
            # filter, so treat every query as filtered when sizing ef_search.
            self._tune_ann_search(top_k, filtered=True)
            results = similarity_query.order_by(self._distance_order(query_embedding)).limit(top_k).all()

            # Format results
            formatted_results = [
                self._format_chunk_result(chunk, document, similarity_score=float(similarity), embedding_model=emb_model)
                for emb_model, chunk, document, similarity in results
            ]

            logger.info("Vector search results: count=%s", len(formatted_results))
            if formatted_results:
                sample = [
                    {
                        "document_id": r["document_id"],
                        "title": r["document_title"],
                        "filename": r["document_filename"],
                        "page_number": r["page_number"],
                        "score": r["similarity_score"],
                    }
                    for r in formatted_results[:5]
                ]
                logger.debug("Vector search sample: %s", sample)
            return formatted_results

        except Exception as e:
            logger.error(f"Vector search with embedding failed: {e}", exc_info=True)
            try:
                db.session.rollback()
            except Exception as rb_err:
                logger.debug("Vector search with embedding: rollback failed: %s", rb_err)
            raise VectorStoreError(f"Vector search with embedding failed: {e}")

    def _get_system_document_results_with_embedding(
        self,
        query_embedding: List[float],
        top_k: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Fast system document search using pre-computed embedding.
        Only searches documents uploaded via forms/document management.
        """
        try:
            # Respect caller intent: if they explicitly request API-imported docs or explicitly exclude
            # system docs, do not return system documents.
            if filters:
                if filters.get("is_api_import") is True:
                    return []
                if filters.get("is_system_document") is False:
                    return []

            # Build query specifically for system documents
            similarity_query = self._base_similarity_query(query_embedding, system_only=True)  # ONLY system documents

            similarity_query = self._apply_document_permission_filters(
                similarity_query, user_id, user_role
            )

            # Apply country filter if provided
            if filters and filters.get("country_id"):
                similarity_query = similarity_query.filter(self._country_id_filter(int(filters["country_id"])))
            if filters and filters.get("document_ids") is not None:
                similarity_query = similarity_query.filter(self._document_ids_filter(filters.get("document_ids")))
            if filters and filters.get("date_range"):
                similarity_query = apply_date_range_filter(similarity_query, filters.get("date_range"))

            self._tune_ann_search(top_k, filtered=True)
            results = similarity_query.order_by(self._distance_order(query_embedding)).limit(top_k).all()

            if not results:
                return []

            # Format results
            formatted_results = [
                self._format_chunk_result(chunk, document, similarity_score=float(similarity), embedding_model=emb_model)
                for emb_model, chunk, document, similarity in results
            ]
            for r in formatted_results:
                r["is_system_document"] = True
                r["is_api_import"] = False

            if formatted_results:
                logger.info("System document search: found %d chunks", len(formatted_results))

            return formatted_results

        except Exception as e:
            logger.error("System document search failed: %s", e, exc_info=True)
            try:
                db.session.rollback()
            except Exception as rb_err:
                logger.debug("System document search: rollback failed: %s", rb_err)
            raise VectorStoreError(f"System document search failed: {e}")

    def hybrid_search(
        self,
        query_text: str,
        top_k: int = 5,
        keyword_weight: float = 0.3,
        vector_weight: float = 0.7,
        vector_query_text: Optional[str] = None,
        keyword_query_text: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Hybrid search combining vector similarity and keyword matching.

        Args:
            query_text: Original user query text (used for logging/backwards compatibility).
            top_k: Number of results to return
            keyword_weight: Weight for keyword score (0-1)
            vector_weight: Weight for vector similarity score (0-1)
            vector_query_text: Optional. If provided, use this text for embedding-based retrieval (semantic search).
                Useful when the original query contains boolean syntax, excessive quoting, or other patterns that
                degrade embedding quality.
            keyword_query_text: Optional. If provided, use this text for keyword/FTS retrieval.
                Useful when you want to preserve boolean / quoted phrase syntax for lexical matching.
            filters: Optional filters
            user_id: User ID for permission filtering
            user_role: User role for permission filtering

        Returns:
            List of matching chunks with combined scores
        """
        # Backwards-compatible defaults: if specialized query strings are not provided,
        # use the original query_text for both semantic and keyword retrieval.
        vq = (vector_query_text or "").strip() or (query_text or "").strip()
        kq = (keyword_query_text or "").strip() or (query_text or "").strip()

        # Generate embedding once (cache-aware) and reuse for all vector searches in this call.
        query_embedding, _ = self._get_cached_embedding(vq)

        # Get vector search results (using pre-computed embedding)
        vector_results = self._search_similar_with_embedding(
            query_embedding=query_embedding,
            query_text=vq,
            top_k=top_k * 2,  # Reduced from 3x to 2x for speed
            filters=filters,
            user_id=user_id,
            user_role=user_role
        )

        # Get keyword search results (no embedding needed)
        keyword_results = self._keyword_search(
            query_text=kq,
            top_k=top_k * 2,  # Reduced from 3x to 2x for speed
            filters=filters,
            user_id=user_id,
            user_role=user_role
        )

        # PRIORITY: Ensure system documents (uploaded via forms) are always included
        # Uses same embedding - no extra API call needed
        system_doc_results = self._get_system_document_results_with_embedding(
            query_embedding=query_embedding,
            top_k=top_k,
            filters=filters,
            user_id=user_id,
            user_role=user_role,
        )

        # Merge system document results into vector results (they'll get priority boost in combine)
        existing_chunk_ids = {r['chunk_id'] for r in vector_results}
        for sdr in system_doc_results:
            if sdr['chunk_id'] not in existing_chunk_ids:
                vector_results.append(sdr)
                existing_chunk_ids.add(sdr['chunk_id'])

        # Combine and re-rank results
        combined_results = self._combine_search_results(
            vector_results=vector_results,
            keyword_results=keyword_results,
            vector_weight=vector_weight,
            keyword_weight=keyword_weight
        )

        # Diversity: cap chunks per document so results span more documents (important for 200+ docs).
        max_per_doc = int(current_app.config.get('AI_DOCUMENT_DIVERSITY_MAX_CHUNKS_PER_DOC', 0))
        if max_per_doc > 0:
            combined_results = self._apply_diversity_cap(combined_results, max_per_doc=max_per_doc)

        # Temporal boost: when query signals recency preference, boost results from recent documents.
        if self._has_temporal_signal(query_text):
            boost = float(current_app.config.get('AI_TEMPORAL_BOOST_FACTOR', 0.05))
            combined_results = self._apply_temporal_boost(combined_results, boost_factor=boost)
            # Re-sort after boosting
            combined_results.sort(key=lambda r: r.get("combined_score", 0.0), reverse=True)

        # Optional reranking (cross-encoder or API) for higher precision.
        if current_app.config.get('AI_RERANK_ENABLED'):
            # Prefer the semantic query for reranking so boolean-heavy syntax does not confuse the reranker.
            combined_results = self._rerank_results(vq, combined_results, top_k)

        # Return top_k results
        return combined_results[:top_k]

    @staticmethod
    def _apply_generic_document_filters(query, filters: Optional[Dict[str, Any]]):
        """
        Apply document-level filters shared by the batched per-document search queries.

        Mirrors the filter handling in :meth:`_search_similar_with_embedding` /
        :meth:`_keyword_search`, factored out so batched queries (which scope by
        ``AIDocument.id.in_(...)`` instead of a single ``document_id``) apply identical
        semantics. Kept separate from the single-document methods to avoid touching their
        already-verified code paths.
        """
        if not filters:
            return query
        country_ids = filters.get("country_ids")
        if country_ids:
            query = query.filter(AIVectorStore._country_ids_filter(list(country_ids)))
        elif filters.get("country_id"):
            query = query.filter(AIVectorStore._country_id_filter(int(filters["country_id"])))
        if filters.get("document_ids") is not None:
            query = query.filter(AIVectorStore._document_ids_filter(filters.get("document_ids")))
        if filters.get("country_name"):
            query = query.filter(AIVectorStore._country_name_filter(filters["country_name"]))
        if filters.get("file_type"):
            query = query.filter(AIDocument.file_type == filters["file_type"])
        if filters.get("user_id"):
            query = query.filter(AIDocument.user_id == filters["user_id"])
        if "is_api_import" in filters:
            if filters.get("is_api_import") is True:
                query = query.filter(AIDocument.source_url.isnot(None))
            elif filters.get("is_api_import") is False:
                query = query.filter(AIDocument.source_url.is_(None))
        if "is_system_document" in filters:
            if filters.get("is_system_document") is True:
                query = query.filter(AIDocument.submitted_document_id.isnot(None))
            elif filters.get("is_system_document") is False:
                query = query.filter(AIDocument.submitted_document_id.is_(None))
        if filters.get("workflow_role"):
            role_val = str(filters["workflow_role"]).strip()
            role_json = json.dumps([role_val])
            query = query.filter(
                text(
                    "(ai_documents.extra_metadata->'roles')::jsonb @> CAST(:workflow_role_json AS jsonb)"
                ).bindparams(workflow_role_json=role_json)
            )
        if filters.get("date_range"):
            query = apply_date_range_filter(query, filters.get("date_range"))
        if filters.get("require_phrase"):
            query = AIVectorStore._apply_require_phrase_filter(query, filters["require_phrase"])
        return query

    def _search_similar_per_document_with_embedding(
        self,
        query_embedding: List[float],
        document_ids: List[int],
        chunks_per_doc: int,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Top-``chunks_per_doc`` similar chunks for EACH document, in a single query.

        Uses a ``ROW_NUMBER() OVER (PARTITION BY document_id ORDER BY similarity DESC)``
        window function instead of issuing one query per document_id (see
        :meth:`hybrid_search_per_document`).
        """
        similarity_expr = 1 - AIEmbedding.embedding.cosine_distance(query_embedding)
        rn = func.row_number().over(
            partition_by=AIDocument.id,
            order_by=similarity_expr.desc(),
        ).label("rn")

        ranked = (
            db.session.query(
                AIEmbedding.id.label("embedding_id"),
                AIDocumentChunk.id.label("chunk_id"),
                AIDocument.id.label("doc_id"),
                similarity_expr.label("similarity"),
                rn,
            )
            .join(AIDocumentChunk, AIEmbedding.chunk_id == AIDocumentChunk.id)
            .join(AIDocument, AIEmbedding.document_id == AIDocument.id)
            .filter(
                AIDocument.id.in_(document_ids),
                AIDocument.searchable == True,
                AIDocument.processing_status == 'completed',
                *self._current_embedding_clauses(),
            )
        )
        ranked = self._apply_document_permission_filters(ranked, user_id, user_role)
        ranked = self._apply_generic_document_filters(ranked, filters)
        ranked_subq = ranked.subquery()

        rows = (
            db.session.query(AIEmbedding.model, AIDocumentChunk, AIDocument, ranked_subq.c.similarity)
            .join(ranked_subq, AIEmbedding.id == ranked_subq.c.embedding_id)
            .join(AIDocumentChunk, AIDocumentChunk.id == ranked_subq.c.chunk_id)
            .join(AIDocument, AIDocument.id == ranked_subq.c.doc_id)
            .options(joinedload(AIDocument.country))
            .filter(ranked_subq.c.rn <= max(1, int(chunks_per_doc)))
            .all()
        )

        return [
            self._format_chunk_result(chunk, document, similarity_score=float(similarity), embedding_model=emb_model)
            for emb_model, chunk, document, similarity in rows
        ]

    def _keyword_search_per_document(
        self,
        query_text: str,
        document_ids: List[int],
        chunks_per_doc: int,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Top-``chunks_per_doc`` keyword matches for EACH document, in a single query.

        Same window-function approach as :meth:`_search_similar_per_document_with_embedding`.
        Keyword score is normalized per-document (against that document's own max rank in the
        result set) rather than globally, matching the intent of the single-document
        ``_keyword_search`` normalization applied per call.
        """
        ts_query = func.websearch_to_tsquery('simple', query_text)
        ts_vector = chunk_fts_vector()
        rank_expr = func.ts_rank_cd(ts_vector, ts_query)
        rn = func.row_number().over(
            partition_by=AIDocument.id,
            order_by=rank_expr.desc(),
        ).label("rn")

        ranked = (
            db.session.query(
                AIDocumentChunk.id.label("chunk_id"),
                AIDocument.id.label("doc_id"),
                rank_expr.label("rank"),
                rn,
            )
            .join(AIDocument, AIDocumentChunk.document_id == AIDocument.id)
            .filter(
                AIDocument.id.in_(document_ids),
                AIDocument.searchable == True,
                AIDocument.processing_status == 'completed',
                ts_vector.op('@@')(ts_query),
            )
        )
        ranked = self._apply_document_permission_filters(ranked, user_id, user_role)
        ranked = self._apply_generic_document_filters(ranked, filters)
        ranked_subq = ranked.subquery()

        rows = (
            db.session.query(AIDocumentChunk, AIDocument, ranked_subq.c.rank)
            .join(ranked_subq, AIDocumentChunk.id == ranked_subq.c.chunk_id)
            .join(AIDocument, AIDocument.id == ranked_subq.c.doc_id)
            .options(joinedload(AIDocument.country))
            .filter(ranked_subq.c.rn <= max(1, int(chunks_per_doc)))
            .all()
        )

        max_rank_by_doc: Dict[int, float] = {}
        for _chunk, document, rnk in rows:
            try:
                r = float(rnk or 0.0)
            except (TypeError, ValueError):
                r = 0.0
            doc_id = int(document.id)
            if r > max_rank_by_doc.get(doc_id, 0.0):
                max_rank_by_doc[doc_id] = r

        formatted_results = []
        for chunk, document, rnk in rows:
            doc_id = int(document.id)
            max_rank = max_rank_by_doc.get(doc_id, 0.0)
            try:
                keyword_score = float(rnk or 0.0) / max_rank if max_rank > 0 else 0.0
            except (TypeError, ValueError):
                keyword_score = 0.0
            formatted_results.append(
                self._format_chunk_result(chunk, document, keyword_score=keyword_score)
            )
        return formatted_results

    def _hybrid_search_per_document_looped(
        self,
        vq: str,
        document_ids: List[int],
        *,
        chunks_per_doc: int,
        keyword_weight: float,
        vector_weight: float,
        filters: Optional[Dict[str, Any]],
        user_id: Optional[int],
        user_role: Optional[str],
        query_embedding: List[float],
    ) -> List[Dict[str, Any]]:
        """One-query-per-document fallback, used only if the batched window-function
        queries fail (e.g. Postgres feature unavailable). Kept as a safety net; prefer the
        batched path in :meth:`hybrid_search_per_document`."""
        all_results: List[Dict[str, Any]] = []
        for doc_id in document_ids:
            doc_filters = dict(filters or {})
            doc_filters["document_id"] = int(doc_id)

            vector_results = self._search_similar_with_embedding(
                query_embedding=query_embedding,
                query_text=vq,
                top_k=chunks_per_doc,
                filters=doc_filters,
                user_id=user_id,
                user_role=user_role,
            )
            keyword_results = self._keyword_search(
                query_text=vq,
                top_k=chunks_per_doc,
                filters=doc_filters,
                user_id=user_id,
                user_role=user_role,
            )
            combined = self._combine_search_results(
                vector_results=vector_results,
                keyword_results=keyword_results,
                vector_weight=vector_weight,
                keyword_weight=keyword_weight,
            )
            all_results.extend(combined[:chunks_per_doc])
        return all_results

    def search_similar_per_document(
        self,
        query_text: str,
        document_ids: List[int],
        *,
        chunks_per_doc: int = 20,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Vector-only counterpart to :meth:`hybrid_search_per_document`: top
        ``chunks_per_doc`` similar chunks for EACH document, via a single batched
        window-function query instead of one ``search_similar`` call per document_id.

        Public wrapper around :meth:`_search_similar_per_document_with_embedding` so
        callers needing ``search_mode="vector"`` semantics (no keyword blend) can avoid
        the same N+1 pattern that :meth:`hybrid_search_per_document` was built to fix.
        """
        if not document_ids:
            return []

        vq = (query_text or "").strip()
        if not vq:
            return []

        query_embedding, _ = self._get_cached_embedding(vq)
        unique_doc_ids = sorted({int(d) for d in document_ids})

        return self._search_similar_per_document_with_embedding(
            query_embedding=query_embedding,
            document_ids=unique_doc_ids,
            chunks_per_doc=max(1, int(chunks_per_doc)),
            filters=filters,
            user_id=user_id,
            user_role=user_role,
        )

    def hybrid_search_per_document(
        self,
        query_text: str,
        document_ids: List[int],
        *,
        chunks_per_doc: int = 20,
        keyword_weight: float = 0.3,
        vector_weight: float = 0.7,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return all top matching chunks for each document_id (up to chunks_per_doc each).

        Computes the query embedding once, then runs a single batched vector query and a
        single batched keyword query (each using a per-document ranking window function)
        instead of 2 queries per document — avoids an N+1 that made full_coverage document
        search take one DB round-trip pair per document in scope (up to
        PUBLIC_DOC_FULL_COVERAGE_MAX_DOCS = 250, i.e. up to 500 sequential queries).
        Falls back to the previous per-document loop if the batched queries raise.
        """
        if not document_ids:
            return []

        vq = (query_text or "").strip()
        if not vq:
            return []

        per_doc = max(1, int(chunks_per_doc))
        query_embedding, _ = self._get_cached_embedding(vq)
        unique_doc_ids = sorted({int(d) for d in document_ids})

        try:
            vector_results = self._search_similar_per_document_with_embedding(
                query_embedding=query_embedding,
                document_ids=unique_doc_ids,
                chunks_per_doc=per_doc,
                filters=filters,
                user_id=user_id,
                user_role=user_role,
            )
            keyword_results = self._keyword_search_per_document(
                query_text=vq,
                document_ids=unique_doc_ids,
                chunks_per_doc=per_doc,
                filters=filters,
                user_id=user_id,
                user_role=user_role,
            )
        except Exception as e:
            logger.warning(
                "Batched hybrid_search_per_document failed, falling back to per-document loop: %s",
                e,
                exc_info=True,
            )
            try:
                db.session.rollback()
            except Exception as rb_err:
                logger.debug("hybrid_search_per_document: rollback after fallback failed: %s", rb_err)
            return self._hybrid_search_per_document_looped(
                vq,
                unique_doc_ids,
                chunks_per_doc=per_doc,
                keyword_weight=keyword_weight,
                vector_weight=vector_weight,
                filters=filters,
                user_id=user_id,
                user_role=user_role,
                query_embedding=query_embedding,
            )

        vector_by_doc: Dict[int, List[Dict[str, Any]]] = {}
        for row in vector_results:
            vector_by_doc.setdefault(int(row["document_id"]), []).append(row)
        keyword_by_doc: Dict[int, List[Dict[str, Any]]] = {}
        for row in keyword_results:
            keyword_by_doc.setdefault(int(row["document_id"]), []).append(row)

        all_results: List[Dict[str, Any]] = []
        for doc_id in unique_doc_ids:
            combined = self._combine_search_results(
                vector_results=vector_by_doc.get(doc_id, []),
                keyword_results=keyword_by_doc.get(doc_id, []),
                vector_weight=vector_weight,
                keyword_weight=keyword_weight,
            )
            all_results.extend(combined[:per_doc])

        return all_results

    def hybrid_search_best_per_document(
        self,
        query_text: str,
        document_ids: List[int],
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """Back-compat shim: one best chunk per document."""
        rows = self.hybrid_search_per_document(query_text, document_ids, chunks_per_doc=1, **kwargs)
        best_by_doc: Dict[int, Dict[str, Any]] = {}
        for row in rows:
            doc_id = row.get("document_id")
            if doc_id is None:
                continue
            doc_id = int(doc_id)
            if doc_id not in best_by_doc:
                best_by_doc[doc_id] = row
        return list(best_by_doc.values())

    def keyword_search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Public wrapper for keyword-based search.
        Kept as a thin shim around the internal implementation to avoid external callers
        reaching into private methods.
        """
        return self._keyword_search(
            query_text=query_text,
            top_k=top_k,
            filters=filters,
            user_id=user_id,
            user_role=user_role,
        )

    def _keyword_search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Perform keyword-based search using PostgreSQL full-text search."""
        try:
            keywords = query_text.lower().split()

            # Prefer Postgres full-text search (no schema changes required).
            # Uses the GIN index idx_ai_document_chunk_content_fts (see chunk_fts_vector()).
            ts_query = func.websearch_to_tsquery('simple', query_text)
            ts_vector = chunk_fts_vector()
            rank = func.ts_rank_cd(ts_vector, ts_query)

            query = (
                db.session.query(AIDocumentChunk, AIDocument, rank.label("rank"))
                .join(AIDocument, AIDocumentChunk.document_id == AIDocument.id)
                .filter(
                    AIDocument.searchable == True,
                    AIDocument.processing_status == 'completed',
                    ts_vector.op('@@')(ts_query),
                )
            )
            try:
                query = query.options(joinedload(AIDocument.country))
            except Exception as e:
                logger.debug("keyword search: joinedload country failed: %s", e)

            query = self._apply_document_permission_filters(query, user_id, user_role)

            # Apply additional filters
            if filters:
                if 'document_id' in filters:
                    query = query.filter(AIDocument.id == filters['document_id'])
                if filters.get("document_ids") is not None:
                    query = query.filter(self._document_ids_filter(filters.get("document_ids")))
                if 'file_type' in filters:
                    query = query.filter(AIDocument.file_type == filters['file_type'])
                if filters.get("country_ids"):
                    query = query.filter(self._country_ids_filter(list(filters["country_ids"])))
                elif 'country_id' in filters and filters.get('country_id'):
                    query = query.filter(self._country_id_filter(int(filters['country_id'])))
                # Source filters (optional):
                # - is_api_import: True => documents imported from external API (AIDocument.source_url IS NOT NULL)
                # - is_system_document: True => documents uploaded via the system (AIDocument.submitted_document_id IS NOT NULL)
                if "is_api_import" in filters:
                    if filters.get("is_api_import") is True:
                        query = query.filter(AIDocument.source_url.isnot(None))
                    elif filters.get("is_api_import") is False:
                        query = query.filter(AIDocument.source_url.is_(None))
                if "is_system_document" in filters:
                    if filters.get("is_system_document") is True:
                        query = query.filter(AIDocument.submitted_document_id.isnot(None))
                    elif filters.get("is_system_document") is False:
                        query = query.filter(AIDocument.submitted_document_id.is_(None))
                if 'country_name' in filters and (filters.get('country_name') or '').strip():
                    query = query.filter(self._country_name_filter(filters['country_name']))
                if filters.get("date_range"):
                    query = apply_date_range_filter(query, filters.get("date_range"))
                if filters.get("require_phrase"):
                    query = self._apply_require_phrase_filter(query, filters["require_phrase"])

            results = query.order_by(text("rank DESC")).limit(top_k).all()

            # Normalize rank to ~[0..1] for combination with vector similarity
            max_rank = 0.0
            for _, _, rnk in results:
                try:
                    max_rank = max(max_rank, float(rnk or 0.0))
                except Exception as e:
                    logger.debug("keyword search: max_rank normalization failed: %s", e)
                    continue

            formatted_results = []
            for chunk, document, rnk in results:
                try:
                    keyword_score = float(rnk or 0.0) / max_rank if max_rank > 0 else 0.0
                except Exception as e:
                    logger.debug("keyword search: keyword_score failed: %s", e)
                    keyword_score = 0.0
                formatted_results.append(
                    self._format_chunk_result(chunk, document, keyword_score=keyword_score)
                )

            return formatted_results

        except Exception as e:
            # Fallback to conservative ILIKE matching if FTS isn't available (older Postgres/config).
            logger.warning(f"Keyword search failed, falling back to ILIKE: {e}")
            try:
                # Bounded, sanitised terms: no terms => nothing to match (the old code returned an
                # arbitrary, unrelated page of chunks with score 0).
                keywords = keyword_fallback_terms(query_text)
                if not keywords:
                    return []
                query = (
                    db.session.query(AIDocumentChunk, AIDocument)
                    .join(AIDocument, AIDocumentChunk.document_id == AIDocument.id)
                    .filter(AIDocument.searchable == True, AIDocument.processing_status == 'completed')
                )
                try:
                    query = query.options(joinedload(AIDocument.country))
                except Exception as e:
                    logger.debug("keyword search ILIKE fallback: joinedload failed: %s", e)

                query = self._apply_document_permission_filters(query, user_id, user_role)

                if filters:
                    if 'document_id' in filters:
                        query = query.filter(AIDocument.id == filters['document_id'])
                    if filters.get("document_ids") is not None:
                        query = query.filter(self._document_ids_filter(filters.get("document_ids")))
                    if 'file_type' in filters:
                        query = query.filter(AIDocument.file_type == filters['file_type'])
                    if 'country_id' in filters and filters.get('country_id'):
                        query = query.filter(self._country_id_filter(int(filters['country_id'])))
                    if 'country_name' in filters and (filters.get('country_name') or '').strip():
                        query = query.filter(self._country_name_filter(filters['country_name']))

                # Same document-level scoping as the FTS path (country_ids, date_range, source flags,
                # require_phrase, ...) so the sequential scan covers as few documents as possible.
                query = self._apply_generic_document_filters(query, filters)

                query = query.filter(
                    db.or_(*[ilike_contains(AIDocumentChunk.content, keyword) for keyword in keywords])
                )

                results = query.limit(top_k).all()
                formatted_results = []
                for chunk, document in results:
                    content_lower = chunk.content.lower()
                    keyword_score = (
                        sum(1 for kw in keywords if kw in content_lower) / len(keywords)
                        if keywords
                        else 0.0
                    )
                    formatted_results.append(
                        self._format_chunk_result(chunk, document, keyword_score=float(keyword_score))
                    )
                return formatted_results
            except Exception as fallback_err:
                logger.warning("Keyword search ILIKE fallback also failed: %s", fallback_err)
                return []

    def _get_system_document_results(
        self,
        query_text: str,
        top_k: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        user_role: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve chunks specifically from system-uploaded documents (via forms/document management).

        This ensures documents uploaded by countries through the system are always considered,
        even if cross-lingual search (e.g., English query vs Portuguese content) ranks them lower.
        """
        try:
            # Respect caller intent: if they explicitly request API-imported docs or explicitly exclude
            # system docs, do not return system documents.
            if filters:
                if filters.get("is_api_import") is True:
                    return []
                if filters.get("is_system_document") is False:
                    return []

            # Generate embedding for query (cache-aware)
            query_embedding, _ = self._get_cached_embedding(query_text)

            # Build query specifically for system documents (submitted_document_id IS NOT NULL)
            similarity_query = self._base_similarity_query(query_embedding, system_only=True)  # ONLY system documents

            similarity_query = self._apply_document_permission_filters(
                similarity_query, user_id, user_role
            )

            # Apply country filter if provided (multi-country aware)
            if filters and filters.get("country_id"):
                similarity_query = similarity_query.filter(self._country_id_filter(int(filters["country_id"])))

            # Order by distance ASC (index-usable) and limit
            self._tune_ann_search(top_k * 2, filtered=True)
            results = similarity_query.order_by(self._distance_order(query_embedding)).limit(top_k * 2).all()

            if not results:
                return []

            # Format results
            formatted_results = [
                self._format_chunk_result(chunk, document, similarity_score=float(similarity), embedding_model=emb_model)
                for emb_model, chunk, document, similarity in results
            ]
            for r in formatted_results:
                r["is_system_document"] = True
                r["is_api_import"] = False

            if formatted_results:
                logger.info(
                    "System document search: found %d chunks from system-uploaded documents",
                    len(formatted_results)
                )

            return formatted_results

        except Exception as e:
            logger.error("System document search failed: %s", e, exc_info=True)
            try:
                db.session.rollback()
            except Exception as rb_err:
                logger.debug("System document search: rollback failed: %s", rb_err)
            raise VectorStoreError(f"System document search failed: {e}")

    def _combine_search_results(
        self,
        vector_results: List[Dict[str, Any]],
        keyword_results: List[Dict[str, Any]],
        vector_weight: float,
        keyword_weight: float,
        system_document_boost: float = 0.25,  # Boost for system-uploaded documents (high to overcome cross-lingual penalty)
    ) -> List[Dict[str, Any]]:
        """
        Combine vector and keyword results with weighted scoring.

        System-uploaded documents (via forms/document management) get a boost
        over API-imported documents (IFRC API/UPR) to prioritize country-submitted data.
        """
        # Create a map of chunk_id to results
        combined = {}

        # Add vector results
        for result in vector_results:
            chunk_id = result['chunk_id']
            combined[chunk_id] = result.copy()
            combined[chunk_id]['vector_score'] = result.get('similarity_score', 0.0)
            combined[chunk_id]['keyword_score'] = 0.0

        # Add/update with keyword results
        for result in keyword_results:
            chunk_id = result['chunk_id']
            if chunk_id in combined:
                combined[chunk_id]['keyword_score'] = result.get('keyword_score', 0.0)
                # Preserve source tracking from keyword results if not already set
                if 'is_system_document' not in combined[chunk_id]:
                    combined[chunk_id]['is_system_document'] = result.get('is_system_document', False)
                    combined[chunk_id]['is_api_import'] = result.get('is_api_import', False)
            else:
                combined[chunk_id] = result.copy()
                combined[chunk_id]['vector_score'] = 0.0
                combined[chunk_id]['keyword_score'] = result.get('keyword_score', 0.0)

        # Calculate combined scores with source priority boost
        for chunk_id, result in combined.items():
            vector_score = result.get('vector_score', 0.0)
            keyword_score = result.get('keyword_score', 0.0)
            base_score = (vector_score * vector_weight) + (keyword_score * keyword_weight)

            # Apply source priority boost (skipped for tiny boilerplate/contact chunks).
            source_boost = 0.0
            if self._chunk_has_boostable_content(result):
                if result.get('is_system_document', False):
                    source_boost = system_document_boost
                elif result.get('is_api_import', False):
                    source_boost = 0.0  # No boost for API imports

            # Strong keyword match boost for substantive chunks only — ts_rank_cd normalization
            # favors short term-dense text (headers, postal addresses) which can hit 0.9+ spuriously.
            keyword_match_boost = 0.0
            if keyword_score >= 0.9 and self._chunk_has_boostable_content(result):
                keyword_match_boost = 0.2

            result['combined_score'] = base_score + source_boost + keyword_match_boost
            result['source_boost'] = source_boost

        # Sort by combined score
        sorted_results = sorted(combined.values(), key=lambda x: x['combined_score'], reverse=True)

        return sorted_results

    @staticmethod
    def _apply_diversity_cap(
        results: List[Dict[str, Any]],
        max_per_doc: int,
    ) -> List[Dict[str, Any]]:
        """
        Limit the number of chunks per document so results span more documents.
        Preserves order (by combined_score); keeps the top max_per_doc chunks per document_id.
        """
        if max_per_doc <= 0 or not results:
            return results
        doc_count: Dict[int, int] = {}
        out: List[Dict[str, Any]] = []
        for r in results:
            doc_id = r.get('document_id')
            if doc_id is None:
                out.append(r)
                continue
            try:
                doc_id = int(doc_id)
            except (TypeError, ValueError):
                out.append(r)
                continue
            n = doc_count.get(doc_id, 0)
            if n < max_per_doc:
                doc_count[doc_id] = n + 1
                out.append(r)
        return out

    def _rerank_results(
        self,
        query_text: str,
        results: List[Dict[str, Any]],
        top_k: int,
    ) -> List[Dict[str, Any]]:
        """Optionally rerank results via cross-encoder or API. Returns reordered list (length unchanged)."""
        try:
            from app.services.ai.documents.rerank import rerank_chunks
            return rerank_chunks(
                query_text=query_text,
                chunks=results,
                top_k=top_k,
            )
        except Exception as e:
            logger.warning("Rerank failed, using original order: %s", e)
            return results

    def delete_document_embeddings(self, document_id: int) -> int:
        """
        Delete all embeddings for a document.

        Args:
            document_id: ID of the document

        Returns:
            Number of embeddings deleted
        """
        try:
            count = AIEmbedding.query.filter_by(document_id=document_id).delete()
            doc = db.session.get(AIDocument, document_id)
            if doc is not None:
                doc.total_embeddings = 0
            db.session.commit()
            logger.info(f"Deleted {count} embeddings for document {document_id}")
            return count
        except Exception as e:
            db.session.rollback()
            logger.error(f"Failed to delete embeddings: {e}")
            raise VectorStoreError(f"Failed to delete embeddings: {e}")

    def get_document_statistics(self, document_id: int) -> Dict[str, Any]:
        """Get statistics about a document's embeddings."""
        try:
            doc = AIDocument.query.get(document_id)
            if not doc:
                return {}

            embedding_count = AIEmbedding.query.filter_by(document_id=document_id).count()

            return {
                'document_id': document_id,
                'title': doc.title,
                'total_chunks': doc.total_chunks,
                'total_embeddings': embedding_count,
                'embedding_model': doc.embedding_model,
                'embedding_dimensions': doc.embedding_dimensions,
            }
        except Exception as e:
            logger.error(f"Failed to get document statistics: {e}")
            return {}

    def get_stale_index_report(self, *, sample_limit: int = 50) -> Dict[str, Any]:
        """Admin report: which documents are not searchable under the *current* embedding model.

        Retrieval only ranks embeddings produced by the current model/dimension (AI-7), so after a
        model change, documents whose vectors come from another model silently vanish from search
        until reindexed. This reports them (counts + a bounded sample) without loading any vector.
        """
        model = str(self.embedding_service.model)
        dims = int(self.embedding_service.configured_dimensions)
        sample_limit = max(1, min(int(sample_limit), 500))

        per_model_rows = (
            db.session.query(AIEmbedding.model, AIEmbedding.dimensions, func.count(AIEmbedding.id))
            .group_by(AIEmbedding.model, AIEmbedding.dimensions)
            .all()
        )
        embeddings_by_model = [
            {
                'model': m,
                'dimensions': int(d),
                'count': int(c),
                'current': (m == model and int(d) == dims),
            }
            for m, d, c in per_model_rows
        ]

        current_doc_ids = (
            db.session.query(AIEmbedding.document_id)
            .filter(*self._current_embedding_clauses())
            .distinct()
            .subquery()
        )
        stale_query = (
            db.session.query(AIDocument.id, AIDocument.title, AIDocument.embedding_model)
            .filter(AIDocument.searchable.is_(True))
            .filter(AIDocument.processing_status == 'completed')
            .filter(~AIDocument.id.in_(db.session.query(current_doc_ids.c.document_id)))
        )
        stale_count = stale_query.count()
        sample = stale_query.order_by(AIDocument.id).limit(sample_limit).all()

        return {
            'current_model': model,
            'current_dimensions': dims,
            'embeddings_by_model': embeddings_by_model,
            'stale_document_count': int(stale_count),
            'stale_documents': [
                {'id': int(i), 'title': t, 'embedding_model': em}
                for i, t, em in sample
            ],
            'sample_truncated': stale_count > len(sample),
        }

    def reindex_document(self, document_id: int) -> bool:
        """
        Reindex a document (regenerate all embeddings).

        Useful when changing embedding models or fixing issues.
        """
        try:
            chunks = (
                AIDocumentChunk.query.filter_by(document_id=document_id)
                .order_by(AIDocumentChunk.chunk_index)
                .all()
            )

            if not chunks:
                logger.warning(f"No chunks found for document {document_id}")
                return False

            # Embed FIRST (network, can fail); only then swap vectors, all in one transaction, so a
            # provider outage or timeout leaves the existing embeddings untouched (AI-7).
            embeddable = [c for c in chunks if (c.content or "").strip()]
            if not embeddable:
                logger.warning("Document %s has no non-empty chunks to embed", document_id)
                return False
            texts = [chunk.content for chunk in embeddable]
            embeddings, total_cost = self.embedding_service.generate_embeddings_batch(texts)
            if len(embeddings) != len(embeddable):
                raise VectorStoreError(
                    f"Embedding count mismatch: {len(embeddings)} vectors for {len(embeddable)} chunks"
                )

            per_chunk_cost = total_cost / len(embeddings)
            chunks_with_embeddings = [(embeddable[i], embeddings[i], per_chunk_cost) for i in range(len(embeddable))]
            self.store_document_embeddings(document_id, chunks_with_embeddings, replace=True)

            logger.info(f"Reindexed document {document_id} with {len(embeddings)} embeddings")
            return True

        except Exception as e:
            logger.error(f"Failed to reindex document: {e}")
            return False
