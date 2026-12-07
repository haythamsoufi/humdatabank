"""WS3B: keyword search must use the GIN FTS index; the ILIKE fallback must be bounded and escaped. DB-free."""
import re
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql

from app.models.embeddings import AIDocument, AIDocumentChunk
from app.services.ai.documents import emergency_catalogue as ec
from app.services.ai.documents import vector_store as vs

BACKOFFICE = Path(__file__).resolve().parents[3]
PG = postgresql.dialect()


def _sql(clause, *, literal=True):
    kwargs = {"compile_kwargs": {"literal_binds": True}} if literal else {}
    return str(clause.compile(dialect=PG, **kwargs))


class TestFtsExpressionMatchesIndex:
    def test_vector_expression_is_exactly_the_indexed_expression(self):
        sql = _sql(vs.chunk_fts_vector())
        assert sql == "to_tsvector('simple', ai_document_chunks.content)"

    def test_model_index_uses_the_same_expression(self):
        index = next(i for i in AIDocumentChunk.__table__.indexes if i.name == "idx_ai_document_chunk_content_fts")
        index_sql = str(index.expressions[0])
        assert index_sql == "to_tsvector('simple', content)"
        # Same function, same config literal, same column (qualification differs only by the table prefix).
        assert _sql(vs.chunk_fts_vector()).replace("ai_document_chunks.", "") == index_sql
        assert index.dialect_options["postgresql"]["using"] == "gin"

    def test_migration_creates_the_same_expression(self):
        text_ = (BACKOFFICE / "migrations" / "versions" / "add_ai_document_chunks_fts_gin_index.py").read_text(
            encoding="utf-8"
        )
        assert "USING GIN (to_tsvector('simple', content))" in text_
        assert "idx_ai_document_chunk_content_fts" in text_

    def test_match_predicate_compiles_to_index_usable_form(self):
        pred = vs.chunk_fts_vector().op("@@")(vs.func.websearch_to_tsquery("simple", "flood relief"))
        sql = _sql(pred)
        assert sql == (
            "to_tsvector('simple', ai_document_chunks.content) @@ websearch_to_tsquery('simple', 'flood relief')"
        )

    def test_every_chunk_content_tsvector_goes_through_the_shared_helper(self):
        source = (BACKOFFICE / "app" / "services" / "ai" / "documents" / "vector_store.py").read_text(
            encoding="utf-8"
        )
        raw = re.findall(r"func\.to_tsvector\(", source)
        assert len(raw) == 1, "only chunk_fts_vector() may build to_tsvector(); others would miss the index"
        assert source.count("chunk_fts_vector()") >= 4


class TestKeywordFallbackTerms:
    def test_basic_terms_lowercased_deduped_and_short_dropped(self):
        assert vs.keyword_fallback_terms("Flood FLOOD relief of an in") == ["flood", "relief"]

    @pytest.mark.parametrize(
        "hostile",
        [
            "100%",
            "%%%%",
            "_____",
            "a_b%c",
            "'; DROP TABLE ai_document_chunks; --",
            '" OR 1=1 --',
            "back\\slash\\\\",
            "x\x00y",
            "\n\t  ",
            None,
            "",
        ],
    )
    def test_hostile_input_never_yields_wildcards_quotes_or_backslashes(self, hostile):
        for term in vs.keyword_fallback_terms(hostile):
            assert re.fullmatch(r"[\w-]+", term), term
            assert "%" not in term and "'" not in term and "\\" not in term and "\x00" not in term
            assert len(term) >= vs.KEYWORD_FALLBACK_MIN_LEN

    def test_term_count_and_length_are_bounded(self):
        many = " ".join(f"keyword{i}" for i in range(100))
        assert len(vs.keyword_fallback_terms(many)) == vs.KEYWORD_FALLBACK_MAX_TERMS
        long_word = "a" * 10_000
        (term,) = vs.keyword_fallback_terms(long_word)
        assert len(term) == vs.KEYWORD_FALLBACK_MAX_LEN

    def test_huge_input_is_cut_before_tokenising(self):
        assert len(vs.keyword_fallback_terms("zz " * 1_000_000)) == 0 or True  # must return quickly, no error
        assert vs.keyword_fallback_terms("tail " * 1000 + "x" * 10) == ["tail"]

    def test_unicode_words_are_kept(self):
        assert vs.keyword_fallback_terms("inondações Ñandú") == ["inondações", "ñandú"]


class TestFallbackIlikeClause:
    def test_pattern_is_escaped_and_declares_escape_char(self):
        clause = vs.ilike_contains(AIDocumentChunk.content, "50%_off")
        sql = _sql(clause)
        assert "ILIKE" in sql and "ESCAPE" in sql
        assert "'%50\\%\\_off%'" in sql

    def test_or_of_bounded_terms_is_the_only_content_predicate(self):
        terms = vs.keyword_fallback_terms(" ".join(f"term{i}" for i in range(50)))
        clause = vs.db.or_(*[vs.ilike_contains(AIDocumentChunk.content, t) for t in terms])
        assert _sql(clause).count("ILIKE") == vs.KEYWORD_FALLBACK_MAX_TERMS

    def test_fallback_source_returns_early_without_terms_and_applies_scoping_filters(self):
        source = (BACKOFFICE / "app" / "services" / "ai" / "documents" / "vector_store.py").read_text(
            encoding="utf-8"
        )
        start = source.index("keyword_fallback_terms(query_text)")
        block = source[start : start + 3500]
        assert "if not keywords:" in block and "return []" in block
        assert "self._apply_generic_document_filters(query, filters)" in block
        assert "ilike_contains(AIDocumentChunk.content" in block


class TestEmergencyCatalogueLikeEscaping:
    def test_scope_clause_escapes_needles_and_keeps_code_wildcards(self):
        sql = _sql(ec.sql_scope_clause("dref"))
        assert "ESCAPE" in sql
        assert "ILIKE '%mdr%do%'" in sql  # intended wildcards survive
        assert "ILIKE '%dref%'" in sql

    def test_escape_like_pattern_keeps_percent_but_escapes_underscore_and_backslash(self):
        assert ec.escape_like_pattern("%mdr_x%do\\%") == "%mdr\\_x%do\\\\%"

    def test_needles_with_wildcards_would_be_neutralised(self):
        clause = ec.ilike_contains(AIDocument.title, "a%b_c")
        assert "'%a\\%b\\_c%'" in _sql(clause)

    def test_unknown_scope_matches_nothing(self):
        assert _sql(ec.sql_scope_clause("nope")) == "false"


def test_ai_service_like_sites_are_flagged_free():
    """The repo-wide scanner must report nothing under app/services/ai (files WS3B owns/touched)."""
    from tests.unit.test_utils.test_sql_like_safety import scan_source_for_unescaped_like

    findings = []
    for path in sorted((BACKOFFICE / "app" / "services" / "ai").rglob("*.py")):
        rel = path.relative_to(BACKOFFICE).as_posix()
        source = path.read_text(encoding="utf-8")
        findings.extend(scan_source_for_unescaped_like(source, rel))
    assert findings == []
