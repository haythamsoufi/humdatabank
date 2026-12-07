"""WS3B regression tests: AI document ingestion pipeline (DB-free, LLM-free).

Covers AI-5/AI-6 (retry classification, single retry layer), AI-7 (current-model predicates),
AI-8 (embedding/chunk alignment), AI-9 (chunk window math), AI-11 (batched purge loop),
AI-12 (page/chunk caps), AI-14b (ANN ordering / ef_search), SEC-2 (fail-closed scan policy)
and AI-23 (QA service request parsing + empty-result short-circuit).
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask
from werkzeug.datastructures import FileStorage

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config.update(
        AI_CHUNK_SIZE=20,
        AI_CHUNK_OVERLAP=5,
        AI_EMBEDDING_PROVIDER="local",
        AI_EMBEDDING_DIMENSIONS=4,
    )
    with app.app_context():
        yield app


# ---------------------------------------------------------------------------
# AI-9: chunk window math
# ---------------------------------------------------------------------------


class TestWindowBounds:
    def test_overlap_is_applied_between_windows(self):
        from app.services.ai.documents.chunking import window_bounds

        assert window_bounds(10, 4, 1) == [(0, 4), (3, 7), (6, 10)]

    def test_empty_and_single_window(self):
        from app.services.ai.documents.chunking import window_bounds

        assert window_bounds(0, 4, 1) == []
        assert window_bounds(3, 10, 2) == [(0, 3)]

    @pytest.mark.parametrize("overlap", [4, 5, 99])
    def test_overlap_not_smaller_than_size_still_terminates(self, overlap):
        from app.services.ai.documents.chunking import window_bounds

        bounds = window_bounds(10, 4, overlap)
        assert bounds[-1][1] == 10
        starts = [s for s, _ in bounds]
        assert starts == sorted(set(starts)), "every window must start after the previous one"
        assert len(bounds) <= 10

    def test_last_window_is_not_repeated(self):
        # The old `start = end - overlap` loop re-emitted the tail forever once end == total.
        from app.services.ai.documents.chunking import window_bounds

        bounds = window_bounds(100, 20, 5)
        assert bounds[-1][1] == 100
        assert len({b for b in bounds}) == len(bounds)


class TestFixedAndSemanticChunking:
    @pytest.fixture()
    def chunker(self, flask_app, monkeypatch):
        from app.services.ai.documents.chunking import AIChunkingService

        def _no_tokenizer(self):
            self.tokenizer = None
            self.has_tokenizer = False

        monkeypatch.setattr(AIChunkingService, "_init_tokenizer", _no_tokenizer)
        return AIChunkingService()

    def test_fixed_strategy_terminates_with_real_overlap(self, chunker):
        text = "abcdefghij" * 40  # 400 chars; char window = 80, overlap = 20
        chunks = chunker.chunk_document(text, strategy="fixed")
        assert len(chunks) >= 2
        assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
        for prev, nxt in zip(chunks, chunks[1:]):
            assert nxt.content[:20] == prev.content[-20:]
        assert chunks[0].overlap_chars == 0
        assert chunks[1].overlap_chars == 20

    def test_overlap_larger_than_chunk_size_cannot_hang(self, flask_app, monkeypatch):
        from app.services.ai.documents.chunking import AIChunkingService

        flask_app.config["AI_CHUNK_OVERLAP"] = 500
        monkeypatch.setattr(
            AIChunkingService, "_init_tokenizer", lambda self: setattr(self, "tokenizer", None) or setattr(self, "has_tokenizer", False)
        )
        chunker = AIChunkingService()
        chunks = chunker.chunk_document("x" * 300, strategy="fixed")
        assert 1 < len(chunks) < 400

    def test_oversized_paragraph_is_split_and_terminates(self, chunker):
        text = "word" * 300  # one 1200-char paragraph, no sentence punctuation
        chunks = chunker.chunk_document(text, strategy="semantic")
        assert len(chunks) > 1
        assert all(c.content.strip() for c in chunks)

    def test_removed_strategies_fall_back_to_semantic(self, chunker):
        text = "First paragraph.\n\nSecond paragraph."
        assert [c.content for c in chunker.chunk_document(text, strategy="recursive")] == [
            c.content for c in chunker.chunk_document(text, strategy="semantic")
        ]


class TestDropEmptyChunks:
    def test_blank_chunks_removed_and_reindexed(self):
        from app.services.ai.documents.chunking import Chunk, drop_empty_chunks

        def mk(text, idx):
            return Chunk(content=text, chunk_index=idx, char_count=len(text), token_count=1)

        kept = drop_empty_chunks([mk("a", 0), mk("   ", 1), mk("", 2), mk("b", 3)])
        assert [c.content for c in kept] == ["a", "b"]
        assert [c.chunk_index for c in kept] == [0, 1]


# ---------------------------------------------------------------------------
# AI-8: embedding alignment
# ---------------------------------------------------------------------------


class _FakeProvider:
    def __init__(self, *, drop_last: bool = False):
        self.batches = []
        self.drop_last = drop_last

    def get_dimensions(self):
        return 4

    def get_model_name(self):
        return "fake-model"

    def generate_embedding(self, text):
        return [float(len(text))] * 4, 0.0

    def generate_embeddings_batch(self, texts):
        self.batches.append(list(texts))
        vectors = [[float(len(t))] * 4 for t in texts]
        if self.drop_last:
            vectors = vectors[:-1]
        return vectors, 0.001 * len(texts)


class TestEmbeddingAlignment:
    def _svc(self, provider):
        from app.services.ai.documents.embedding import AIEmbeddingService

        return AIEmbeddingService(provider=provider)

    def test_blank_text_is_rejected_not_skipped(self, flask_app):
        from app.services.ai.documents.embedding import EmbeddingError

        svc = self._svc(_FakeProvider())
        with pytest.raises(EmbeddingError, match=r"index\(es\) \[1\]"):
            svc.generate_embeddings_batch(["a", "   ", "ccc"])

    def test_allow_blank_returns_aligned_list_with_placeholders(self, flask_app):
        provider = _FakeProvider()
        svc = self._svc(provider)
        out, cost = svc.generate_embeddings_batch(["a", "", "ccc", "  "], allow_blank=True)
        assert len(out) == 4
        assert out[0] == [1.0] * 4 and out[2] == [3.0] * 4
        assert out[1] is None and out[3] is None
        assert provider.batches == [["a", "ccc"]]
        assert cost > 0

    def test_alignment_holds_across_batches(self, flask_app):
        provider = _FakeProvider()
        svc = self._svc(provider)
        texts = ["a", "bb", "ccc", "dddd", "eeeee"]
        out, _ = svc.generate_embeddings_batch(texts, batch_size=2)
        assert [v[0] for v in out] == [1.0, 2.0, 3.0, 4.0, 5.0]
        assert len(provider.batches) == 3

    def test_provider_returning_wrong_count_is_an_error(self, flask_app):
        from app.services.ai.documents.embedding import EmbeddingError

        svc = self._svc(_FakeProvider(drop_last=True))
        with pytest.raises(EmbeddingError, match="returned 1 embeddings for 2 texts"):
            svc.generate_embeddings_batch(["a", "b"])

    def test_local_provider_rejects_blank_instead_of_shifting(self):
        from app.services.ai.providers.local_embedding import LocalEmbeddingProvider

        provider = LocalEmbeddingProvider(dimensions=4)
        with pytest.raises(ValueError, match=r"index\(es\) \[1\]"):
            provider.generate_embeddings_batch(["a", " ", "b"])
        vectors, _ = provider.generate_embeddings_batch(["a", "b"])
        assert len(vectors) == 2


# ---------------------------------------------------------------------------
# AI-5 / AI-6: OpenAI embedding provider retry behaviour
# ---------------------------------------------------------------------------


class _StatusError(Exception):
    def __init__(self, status_code, message="boom"):
        super().__init__(message)
        self.status_code = status_code


class TestOpenAIEmbeddingProvider:
    @pytest.fixture()
    def provider_factory(self, monkeypatch):
        import app.services.ai.providers.openai_embedding as mod

        created = {}

        def fake_get_client(**kwargs):
            created.update(kwargs)
            return created.setdefault("client", MagicMock())

        monkeypatch.setattr(mod, "get_openai_client", fake_get_client)
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)

        def make():
            provider = mod.OpenAIEmbeddingProvider(model="text-embedding-3-small", dimensions=2, api_key="k")
            return provider, created["client"]

        return make, created

    def test_client_is_built_without_sdk_retries(self, provider_factory):
        make, created = provider_factory
        make()
        assert created["max_retries"] == 0, "provider owns the only retry layer"

    def test_retryable_status_retries_three_times_total(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        client.embeddings.create.side_effect = _StatusError(503)
        with pytest.raises(RuntimeError, match="failed after 3 attempt"):
            provider.generate_embeddings_batch(["a"])
        assert client.embeddings.create.call_count == 3

    def test_message_containing_status_text_is_not_retried(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        # Old substring matching treated any message containing "500"/"timeout" as transient.
        client.embeddings.create.side_effect = ValueError("invalid model 500 timeout connection")
        with pytest.raises(RuntimeError, match="failed after 1 attempt"):
            provider.generate_embeddings_batch(["a"])
        assert client.embeddings.create.call_count == 1

    def test_non_transient_status_is_not_retried(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        client.embeddings.create.side_effect = _StatusError(400)
        with pytest.raises(RuntimeError):
            provider.generate_embeddings_batch(["a"])
        assert client.embeddings.create.call_count == 1

    def test_batch_rejects_blank_input(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        with pytest.raises(ValueError, match=r"index\(es\) \[0\]"):
            provider.generate_embeddings_batch(["  ", "b"])
        client.embeddings.create.assert_not_called()

    def test_reordered_response_is_sorted_back_to_input_order(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=1, embedding=[2.0, 2.0]), SimpleNamespace(index=0, embedding=[1.0, 1.0])],
            usage=SimpleNamespace(total_tokens=10),
        )
        vectors, _ = provider.generate_embeddings_batch(["first", "second"])
        assert vectors == [[1.0, 1.0], [2.0, 2.0]]

    def test_short_response_is_an_error_not_a_misalignment(self, provider_factory):
        make, _ = provider_factory
        provider, client = make()
        client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[1.0, 1.0])],
            usage=SimpleNamespace(total_tokens=10),
        )
        with pytest.raises(RuntimeError, match="1 vectors for 2 inputs"):
            provider.generate_embeddings_batch(["a", "b"])


# ---------------------------------------------------------------------------
# AI-12: page / chunk caps
# ---------------------------------------------------------------------------


class TestDocumentCaps:
    def test_page_cap_rejects_with_clear_message(self):
        from app.services.ai.documents.processor import DocumentLimitError, enforce_page_cap

        with pytest.raises(DocumentLimitError, match="2000 pages.*maximum of 1500"):
            enforce_page_cap(2000, cap=1500)

    def test_page_cap_allows_within_limit_and_explicit_truncation(self):
        from app.services.ai.documents.processor import enforce_page_cap

        enforce_page_cap(1500, cap=1500)
        enforce_page_cap(5000, max_pages=100, cap=1500)  # caller deliberately truncates

    def test_zero_disables_caps(self):
        from app.services.ai.documents.processor import enforce_chunk_cap, enforce_page_cap

        enforce_page_cap(10**6, cap=0)
        enforce_chunk_cap(10**6, cap=0)

    def test_chunk_cap(self):
        from app.services.ai.documents.processor import DocumentLimitError, enforce_chunk_cap

        enforce_chunk_cap(10000, cap=10000)
        with pytest.raises(DocumentLimitError, match="10001 text chunks"):
            enforce_chunk_cap(10001, cap=10000)

    def test_caps_read_app_config_with_safe_defaults(self, flask_app):
        from app.services.ai.documents.processor import get_max_chunks_cap, get_max_pages_cap

        assert get_max_pages_cap() == 1500
        assert get_max_chunks_cap() == 10000
        flask_app.config["AI_DOC_MAX_PAGES"] = "7"
        flask_app.config["AI_DOC_MAX_CHUNKS"] = "garbage"
        assert get_max_pages_cap() == 7
        assert get_max_chunks_cap() == 10000

    def test_limit_error_is_a_processing_error_with_user_safe_summary(self):
        from app.routes.ai_documents.helpers import _summarize_processing_error
        from app.services.ai.documents.processor import DocumentLimitError, DocumentProcessingError

        exc = DocumentLimitError("Document has 9 pages, which exceeds the maximum of 5 pages.")
        assert isinstance(exc, DocumentProcessingError)
        assert _summarize_processing_error(exc) == str(exc)


# ---------------------------------------------------------------------------
# AI-11: batched purge loop
# ---------------------------------------------------------------------------


class TestBatchedPurge:
    def test_loops_until_a_short_batch(self):
        from app.services.ai.quality.trace_privacy import run_batched_purge

        remaining = {"n": 1250}

        def batch():
            take = min(500, remaining["n"])
            remaining["n"] -= take
            return take

        result = run_batched_purge(batch, batch_size=500, max_batches=50, max_seconds=60)
        assert result == {"processed": 1250, "batches": 3, "drained": True}
        assert remaining["n"] == 0

    def test_iteration_cap_stops_a_runaway_backlog(self):
        from app.services.ai.quality.trace_privacy import run_batched_purge

        result = run_batched_purge(lambda: 500, batch_size=500, max_batches=4, max_seconds=60)
        assert result["batches"] == 4 and result["processed"] == 2000 and result["drained"] is False

    def test_time_cap_stops_the_loop(self):
        from app.services.ai.quality.trace_privacy import run_batched_purge

        ticks = iter(range(0, 1000, 10))
        result = run_batched_purge(
            lambda: 500, batch_size=500, max_batches=100, max_seconds=25, clock=lambda: next(ticks)
        )
        assert result["drained"] is False
        assert result["batches"] < 100

    def test_exactly_full_last_batch_is_followed_by_an_empty_one(self):
        from app.services.ai.quality.trace_privacy import run_batched_purge

        batches = iter([500, 500, 0])
        result = run_batched_purge(lambda: next(batches), batch_size=500, max_batches=10, max_seconds=60)
        assert result == {"processed": 1000, "batches": 3, "drained": True}


# ---------------------------------------------------------------------------
# AI-7 / AI-14b: vector store query shape
# ---------------------------------------------------------------------------


class TestVectorStoreQueryShape:
    def test_ef_search_scales_with_filters_and_is_bounded(self):
        from app.services.ai.documents.vector_store import compute_ef_search

        assert compute_ef_search(5, filtered=False) == 40
        assert compute_ef_search(100, filtered=False) == 100
        assert compute_ef_search(20, filtered=True, overfetch=8) == 160
        assert compute_ef_search(500, filtered=True, overfetch=8) == 1000  # pgvector max
        assert compute_ef_search("bad", filtered=True) >= 1

    def test_distance_order_is_ascending_cosine_distance(self):
        from sqlalchemy.dialects import postgresql

        from app.services.ai.documents.vector_store import AIVectorStore

        sql = str(AIVectorStore._distance_order([0.1, 0.2]).compile(dialect=postgresql.dialect()))
        assert "<=>" in sql and sql.rstrip().endswith("ASC")

    def test_retrieval_is_restricted_to_current_model_and_dimension(self):
        from sqlalchemy.dialects import postgresql

        from app.services.ai.documents.vector_store import AIVectorStore

        store = AIVectorStore.__new__(AIVectorStore)
        store.embedding_service = SimpleNamespace(model="text-embedding-3-large", configured_dimensions=1536)
        clauses = store._current_embedding_clauses()
        compiled = [c.compile(dialect=postgresql.dialect()) for c in clauses]
        assert any("text-embedding-3-large" in c.params.values() for c in compiled)
        assert any(1536 in c.params.values() for c in compiled)
        assert "model" in str(compiled[0]) and "dimensions" in str(compiled[1])


# ---------------------------------------------------------------------------
# SEC-2: upload scanning policy
# ---------------------------------------------------------------------------


def _upload(name="a.pdf", data=b"%PDF-1.4 test"):
    return FileStorage(stream=io.BytesIO(data), filename=name)


class TestScannerConfigMapping:
    """SEC-2: environment variables must reach ``Config`` (they were read from nowhere before)."""

    def _load(self, **env):
        import json
        import os
        import subprocess
        import sys
        from pathlib import Path

        backoffice = Path(__file__).resolve().parents[3]
        full_env = {k: v for k, v in os.environ.items() if not k.startswith(("FILE_SCANNER_", "AI_DOC_MAX_"))}
        full_env.update({"SECRET_KEY": "test-secret-key-not-for-prod", "FLASK_CONFIG": "development",
                         "DATABASE_URL": "postgresql://nobody:nobody@127.0.0.1:1/unreachable_test"})
        full_env.update(env)
        code = (
            "import json;from config.config import Config as C;"
            "print(json.dumps([C.FILE_SCANNER_TYPE,C.FILE_SCANNER_FAIL_OPEN,C.AI_DOC_MAX_PAGES,C.AI_DOC_MAX_CHUNKS]))"
        )
        out = subprocess.run([sys.executable, "-c", code], cwd=backoffice, env=full_env,
                             capture_output=True, text=True, timeout=120, check=True)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_defaults_leave_fail_open_unset_so_production_fails_closed(self):
        assert self._load() == ["none", None, 1500, 10000]

    def test_environment_overrides_are_mapped(self):
        assert self._load(FILE_SCANNER_TYPE="ClamAV", FILE_SCANNER_FAIL_OPEN="true",
                          AI_DOC_MAX_PAGES="12", AI_DOC_MAX_CHUNKS="0") == ["clamav", True, 12, 0]

    def test_explicit_false_is_false_not_unset(self):
        assert self._load(FILE_SCANNER_FAIL_OPEN="false")[1] is False

    def test_invalid_caps_fall_back_to_defaults(self):
        assert self._load(AI_DOC_MAX_PAGES="lots")[2] == 1500


class TestUploadScanPolicy:
    def _check(self, **config):
        from app.utils.files.file_scanning import check_upload_safe

        app = Flask(__name__)
        app.config.update(config)
        with app.app_context():
            return check_upload_safe(_upload())

    def test_scanner_disabled_fails_closed_by_default(self):
        msg = self._check(FILE_SCANNER_TYPE="none", DEBUG=False)
        assert msg and "rejected" in msg

    def test_scanner_disabled_fails_open_in_debug(self):
        assert self._check(FILE_SCANNER_TYPE="none", DEBUG=True) is None

    def test_explicit_fail_open_is_honoured(self):
        assert self._check(FILE_SCANNER_TYPE="none", DEBUG=False, FILE_SCANNER_FAIL_OPEN=True) is None

    def test_explicit_fail_closed_wins_over_debug(self):
        assert self._check(FILE_SCANNER_TYPE="none", DEBUG=True, FILE_SCANNER_FAIL_OPEN=False)

    def test_infected_file_is_rejected(self, monkeypatch):
        from app.utils.files import file_scanning

        monkeypatch.setattr(
            file_scanning,
            "scan_file_for_viruses",
            lambda f: {"clean": False, "infected": True, "threats": ["EICAR"], "scanner": "x", "error": None},
        )
        assert "malware" in file_scanning.check_upload_safe(_upload())

    def test_indeterminate_result_is_rejected(self, monkeypatch):
        from app.utils.files import file_scanning

        monkeypatch.setattr(
            file_scanning,
            "scan_file_for_viruses",
            lambda f: {"clean": False, "infected": False, "threats": [], "scanner": "x", "error": None},
        )
        assert file_scanning.check_upload_safe(_upload())

    def test_clean_file_passes(self, monkeypatch):
        from app.utils.files import file_scanning

        monkeypatch.setattr(
            file_scanning,
            "scan_file_for_viruses",
            lambda f: {"clean": True, "infected": False, "threats": [], "scanner": "clamav", "error": None},
        )
        assert file_scanning.check_upload_safe(_upload()) is None

    def test_scanner_exception_never_lets_the_upload_through(self, monkeypatch):
        from app.utils.files import file_scanning

        def boom(f):
            raise RuntimeError("scanner exploded")

        monkeypatch.setattr(file_scanning, "scan_file_for_viruses", boom)
        assert file_scanning.check_upload_safe(_upload())

    def test_guidance_document_upload_is_scanned_before_storage(self, monkeypatch):
        from app.services.documents import guidance_document_service as svc

        monkeypatch.setattr(svc, "validate_upload_extension_and_mime", lambda f, exts: (True, None, ".pdf"))
        monkeypatch.setattr(svc, "_file_size", lambda f: 10)
        monkeypatch.setattr("app.utils.files.file_scanning.check_upload_safe", lambda f, label=None: "rejected by scan")
        upload_spy = MagicMock()
        monkeypatch.setattr(svc.storage, "upload", upload_spy)
        with pytest.raises(svc.GuidanceDocumentError, match="rejected by scan"):
            svc.save_guidance_document(_upload(), owner_key="upr", uploaded_by_user_id=1)
        upload_spy.assert_not_called()


# ---------------------------------------------------------------------------
# AI-23 / BE-8: QA service
# ---------------------------------------------------------------------------


class TestQaService:
    @pytest.fixture()
    def user(self, monkeypatch):
        from app.services.organization.authorization_service import AuthorizationService

        monkeypatch.setattr(AuthorizationService, "is_system_manager", staticmethod(lambda u: False))
        monkeypatch.setattr(AuthorizationService, "is_admin", staticmethod(lambda u: False))
        monkeypatch.setattr(AuthorizationService, "has_role", staticmethod(lambda u, r: True))
        return SimpleNamespace(id=7)

    def test_non_string_query_is_a_400_not_a_500(self, user):
        from app.services.ai.documents.qa_service import QARequestError, parse_qa_request

        for bad in ({"query": ["x"]}, {"query": 12}, {"query": None}, {"query": "   "}, None, []):
            with pytest.raises(QARequestError):
                parse_qa_request(bad, user)

    def test_numeric_inputs_are_clamped_not_crashing(self, user):
        from app.services.ai.documents.qa_service import parse_qa_request

        req = parse_qa_request(
            {"query": "q", "top_k": "abc", "max_docs": -4, "min_score": "nan", "search_mode": ["x"], "file_type": 3},
            user,
        )
        assert (req.top_k, req.max_docs, req.min_score, req.search_mode, req.file_type) == (5, 1, 0.35, "hybrid", None)
        big = parse_qa_request({"query": "q", "top_k": 10**9, "max_docs": 10**9}, user)
        assert (big.top_k, big.max_docs) == (20, 5)
        assert big.user_role == "focal_point"

    def test_overlong_query_is_truncated(self, user):
        from app.services.ai.documents.qa_service import MAX_QUERY_CHARS, parse_qa_request

        assert len(parse_qa_request({"query": "x" * (MAX_QUERY_CHARS + 500)}, user).query) == MAX_QUERY_CHARS

    def test_pipeline_returns_empty_result_when_search_finds_nothing(self, flask_app, monkeypatch):
        import app.services.ai.documents.vector_store as vs
        from app.routes.ai_documents import helpers as h
        from app.services.ai.documents.qa_service import DocumentQARequest, answer_document_question

        monkeypatch.setattr(vs, "AIVectorStore", lambda: object())
        monkeypatch.setattr(h, "_plan_query_with_llm", lambda **kw: {"retrieval_query": kw["query"]})
        monkeypatch.setattr(h, "_resolve_country_from_text", lambda t: (None, None))
        monkeypatch.setattr(h, "_run_document_search", lambda *a, **kw: [])

        result = answer_document_question(
            DocumentQARequest(query="what is x", user_id=1, user_role="admin", is_admin=True)
        )
        assert result.empty is True
        assert result.to_payload() == {"answer": "No relevant documents found for this query.", "sources": []}

    def test_deterministic_answer_does_not_need_an_llm_key(self, flask_app, monkeypatch):
        import app.services.ai.documents.vector_store as vs
        from app.routes.ai_documents import helpers as h
        from app.routes.ai_documents import qa as q
        from app.services.ai.documents.qa_service import DocumentQARequest, answer_document_question

        chunk = {
            "document_id": 3, "document_title": "T", "document_filename": "t.pdf", "page_number": 1,
            "chunk_index": 0, "content": "table", "__rank_score": 1.0, "__filter_score": 0.9,
        }
        monkeypatch.setattr(vs, "AIVectorStore", lambda: object())
        monkeypatch.setattr(h, "_plan_query_with_llm", lambda **kw: {"retrieval_query": kw["query"]})
        monkeypatch.setattr(h, "_resolve_country_from_text", lambda t: (None, None))
        monkeypatch.setattr(h, "_run_document_search", lambda *a, **kw: [dict(chunk)])
        monkeypatch.setattr(h, "_score_retrieval_results", lambda results, search_mode: results)
        monkeypatch.setattr(h, "_apply_min_score", lambda results, min_score: results)
        monkeypatch.setattr(q, "_select_doc_scope", lambda query, results: None)
        monkeypatch.setattr(q, "_try_answer_from_table_records", lambda query, results: "Table says 42")
        # No OPENAI_API_KEY in config -> the factory raises; deterministic answers must not touch it.
        flask_app.config["OPENAI_API_KEY"] = ""

        result = answer_document_question(
            DocumentQARequest(query="what is x", user_id=1, user_role="admin", is_admin=True, use_full_document=False)
        )
        assert result.model == "table_records"
        assert result.answer == "Table says 42 [1]."
        assert len(result.sources) == 1 and result.sources[0]["document_id"] == 3

    def test_missing_api_key_is_a_configuration_error_for_llm_answers(self, flask_app, monkeypatch):
        import app.services.ai.documents.vector_store as vs
        from app.routes.ai_documents import helpers as h
        from app.routes.ai_documents import qa as q
        from app.services.ai.documents.qa_service import (
            DocumentQARequest,
            QAConfigurationError,
            answer_document_question,
        )

        chunk = {"document_id": 3, "content": "text", "__rank_score": 1.0}
        monkeypatch.setattr(vs, "AIVectorStore", lambda: object())
        monkeypatch.setattr(h, "_plan_query_with_llm", lambda **kw: {"retrieval_query": kw["query"]})
        monkeypatch.setattr(h, "_resolve_country_from_text", lambda t: (None, None))
        monkeypatch.setattr(h, "_run_document_search", lambda *a, **kw: [dict(chunk)])
        monkeypatch.setattr(h, "_score_retrieval_results", lambda results, search_mode: results)
        monkeypatch.setattr(h, "_apply_min_score", lambda results, min_score: results)
        flask_app.config["OPENAI_API_KEY"] = ""

        with pytest.raises(QAConfigurationError):
            answer_document_question(
                DocumentQARequest(query="q", user_id=1, user_role="admin", is_admin=True, use_full_document=True)
            )
