"""WS3B regression tests for AI document upload / reprocess routes (DB-free).

BE-5 (status restored on every early exit), BE-6 (atomic claim, no non-atomic fallback, bounded
waits, never clobber another worker's stage), BE-8 (search/answer numeric+type validation),
SEC-14 (duplicate upload does not disclose another user's document id), AI-23 (shared
manage-permission helper).
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy
from flask import Flask

pytestmark = [pytest.mark.unit]


@pytest.fixture()
def flask_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "x"
    with app.app_context():
        yield app


class _Clock:
    """Deterministic stand-in for ``time`` inside the upload module."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += max(float(seconds), 0.001)


def _fake_model(get_result=None, update_side_effect=None):
    """Stand-in for the AIDocument model: real column expressions + a mocked query."""
    from app.models import AIDocument as Real

    query = MagicMock()
    chain = query.filter.return_value.filter.return_value
    chain.update.side_effect = update_side_effect
    query.get.return_value = get_result
    return SimpleNamespace(
        id=Real.id,
        processing_status=Real.processing_status,
        processing_heartbeat_at=Real.processing_heartbeat_at,
        query=query,
    ), chain


@pytest.fixture()
def upload_mod(monkeypatch):
    import app.routes.ai_documents.upload as mod

    clock = _Clock()
    monkeypatch.setattr(mod, "time", clock)
    monkeypatch.setattr(mod, "db", SimpleNamespace(or_=sqlalchemy.or_, session=MagicMock()))
    mod._test_clock = clock
    return mod


# ---------------------------------------------------------------------------
# BE-6: claim / wait / lease
# ---------------------------------------------------------------------------


class TestProcessingLease:
    def test_heartbeat_older_than_lease_is_expired(self):
        from app.routes.ai_documents.upload import _processing_lease_expired

        now = datetime(2026, 1, 1, 12, 0, 0)
        assert _processing_lease_expired(now - timedelta(seconds=901), 900, now=now) is True
        assert _processing_lease_expired(now - timedelta(seconds=10), 900, now=now) is False

    def test_missing_heartbeat_is_never_treated_as_expired(self):
        from app.routes.ai_documents.upload import _processing_lease_expired

        assert _processing_lease_expired(None, 900) is False

    def test_naive_db_datetime_is_compared_as_utc(self):
        from app.routes.ai_documents.upload import _processing_lease_expired
        from app.utils.common.datetime_helpers import utcnow

        naive_recent = utcnow().replace(tzinfo=None) - timedelta(seconds=5)
        assert _processing_lease_expired(naive_recent, 900) is False


class TestClaim:
    def test_successful_claim_returns_one(self, upload_mod, flask_app, monkeypatch):
        model, chain = _fake_model(update_side_effect=None)
        chain.update.return_value = 1
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        assert upload_mod._claim_document_for_processing(5) == 1
        upload_mod.db.session.commit.assert_called_once()

    def test_lost_race_returns_zero(self, upload_mod, flask_app, monkeypatch):
        model, chain = _fake_model()
        chain.update.return_value = 0
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        assert upload_mod._claim_document_for_processing(5) == 0

    def test_database_errors_abort_after_bounded_retries_without_fallback(self, upload_mod, flask_app, monkeypatch):
        doc = SimpleNamespace(processing_status="pending", processing_error="old")
        model, chain = _fake_model(get_result=doc, update_side_effect=RuntimeError("db down"))
        monkeypatch.setattr(upload_mod, "AIDocument", model)

        with pytest.raises(upload_mod.DocumentClaimError):
            upload_mod._claim_document_for_processing(5)

        assert chain.update.call_count == upload_mod._CLAIM_ATTEMPTS
        assert upload_mod.db.session.rollback.call_count == upload_mod._CLAIM_ATTEMPTS
        # The old code fell back to `doc.processing_status = 'processing'; commit()` (non-atomic).
        assert doc.processing_status == "pending" and doc.processing_error == "old"
        upload_mod.db.session.commit.assert_not_called()

    def test_claim_transient_error_then_success(self, upload_mod, flask_app, monkeypatch):
        calls = {"n": 0}

        def flaky(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("blip")
            return 1

        model, chain = _fake_model(update_side_effect=flaky)
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        assert upload_mod._claim_document_for_processing(5) == 1


class TestBoundedWait:
    def _doc(self, status="processing", heartbeat=None):
        return SimpleNamespace(processing_status=status, processing_heartbeat_at=heartbeat)

    def test_wait_gives_up_at_the_deadline(self, upload_mod, flask_app, monkeypatch):
        from app.utils.common.datetime_helpers import utcnow

        fresh = utcnow().replace(tzinfo=None)
        model, _ = _fake_model(get_result=self._doc("processing", fresh))
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        monkeypatch.setattr(upload_mod, "_duplicate_wait_seconds", lambda: 10)
        upload_mod._wait_for_other_processor(1, poll_seconds=2.0)
        clock = upload_mod._test_clock
        assert 4 <= len(clock.sleeps) <= 6, "bounded by the deadline, not unlimited"

    def test_wait_stops_when_the_other_worker_finishes(self, upload_mod, flask_app, monkeypatch):
        model, _ = _fake_model(get_result=self._doc("completed"))
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        upload_mod._wait_for_other_processor(1)
        assert upload_mod._test_clock.sleeps == []

    def test_wait_stops_when_the_other_workers_lease_expired(self, upload_mod, flask_app, monkeypatch):
        from app.utils.common.datetime_helpers import utcnow

        stale = utcnow().replace(tzinfo=None) - timedelta(hours=3)
        model, _ = _fake_model(get_result=self._doc("processing", stale))
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        upload_mod._wait_for_other_processor(1)
        assert upload_mod._test_clock.sleeps == []

    def test_wait_stops_when_the_document_is_gone(self, upload_mod, flask_app, monkeypatch):
        model, _ = _fake_model(get_result=None)
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        upload_mod._wait_for_other_processor(1)
        assert upload_mod._test_clock.sleeps == []

    def test_wait_seconds_are_clamped(self, flask_app, upload_mod):
        flask_app.config["AI_DOCS_DUPLICATE_WAIT_SECONDS"] = 10**9
        assert upload_mod._duplicate_wait_seconds() == upload_mod._DUPLICATE_WAIT_MAX_SECONDS
        flask_app.config["AI_DOCS_DUPLICATE_WAIT_SECONDS"] = 1
        assert upload_mod._duplicate_wait_seconds() == 5
        flask_app.config["AI_DOCS_DUPLICATE_WAIT_SECONDS"] = "junk"
        assert upload_mod._duplicate_wait_seconds() == 600


class TestProcessDocumentSyncOwnership:
    @pytest.fixture()
    def harness(self, upload_mod, flask_app, monkeypatch):
        doc = SimpleNamespace(id=9, processing_status="processing", processing_error=None)
        model, _ = _fake_model(get_result=doc)
        monkeypatch.setattr(upload_mod, "AIDocument", model)
        spies = SimpleNamespace(
            clear_stage=MagicMock(), release=MagicMock(), pop_stage=MagicMock(), doc=doc
        )
        monkeypatch.setattr(upload_mod, "_clear_processing_stage", spies.clear_stage)
        monkeypatch.setattr(upload_mod, "_release_inflight_document", spies.release)
        monkeypatch.setattr(upload_mod, "_try_claim_inflight_document", lambda doc_id: True)
        return spies

    def test_lost_claim_does_not_clear_other_workers_stage(self, upload_mod, harness, monkeypatch):
        monkeypatch.setattr(upload_mod, "_claim_document_for_processing", lambda doc_id: 0)
        waited = MagicMock()
        monkeypatch.setattr(upload_mod, "_wait_for_other_processor", waited)

        upload_mod._process_document_sync(9, "/tmp/x.pdf", "x.pdf")

        waited.assert_called_once()
        harness.clear_stage.assert_not_called()  # would erase the other worker's persisted stage
        harness.release.assert_called_once_with(9)
        assert harness.doc.processing_status == "processing"

    def test_claim_error_aborts_without_marking_the_document_failed(self, upload_mod, harness, monkeypatch):
        def boom(doc_id):
            raise upload_mod.DocumentClaimError("db down")

        monkeypatch.setattr(upload_mod, "_claim_document_for_processing", boom)

        with pytest.raises(upload_mod.DocumentClaimError):
            upload_mod._process_document_sync(9, "/tmp/x.pdf", "x.pdf")

        harness.clear_stage.assert_not_called()
        harness.release.assert_called_once_with(9)
        assert harness.doc.processing_status == "processing", "must not touch a row we do not own"
        upload_mod.db.session.commit.assert_not_called()

    def test_in_process_duplicate_waits_then_returns(self, upload_mod, harness, monkeypatch):
        monkeypatch.setattr(upload_mod, "_try_claim_inflight_document", lambda doc_id: False)
        waited = MagicMock()
        monkeypatch.setattr(upload_mod, "_wait_for_other_processor", waited)
        claim = MagicMock()
        monkeypatch.setattr(upload_mod, "_claim_document_for_processing", claim)

        upload_mod._process_document_sync(9, "/tmp/x.pdf", "x.pdf")

        waited.assert_called_once()
        claim.assert_not_called()


# ---------------------------------------------------------------------------
# SEC-14: duplicate upload response
# ---------------------------------------------------------------------------


class TestDuplicateUploadDisclosure:
    def test_unreadable_duplicate_does_not_reveal_document_id(self):
        from app.routes.ai_documents.upload import _duplicate_payload

        payload = _duplicate_payload(1234, caller_may_read=False)
        assert "document_id" not in payload
        assert payload == {"message": "Document already exists", "duplicate": True}

    def test_readable_duplicate_keeps_document_id(self):
        from app.routes.ai_documents.upload import _duplicate_payload

        assert _duplicate_payload(1234, caller_may_read=True)["document_id"] == 1234

    def test_visibility_decision_uses_manage_permission_or_read_access(self, monkeypatch):
        import app.routes.ai_documents.upload as mod
        import app.services.ai.documents.access as access

        existing = SimpleNamespace(id=77)
        monkeypatch.setattr(mod, "current_user", SimpleNamespace(id=1))

        monkeypatch.setattr(mod, "_can_manage_ai_documents", lambda user=None: False)
        monkeypatch.setattr(access, "can_read_ai_document", lambda user, doc: False)
        assert "document_id" not in mod._duplicate_upload_payload(existing)

        monkeypatch.setattr(access, "can_read_ai_document", lambda user, doc: True)
        assert mod._duplicate_upload_payload(existing)["document_id"] == 77

        monkeypatch.setattr(access, "can_read_ai_document", lambda user, doc: False)
        monkeypatch.setattr(mod, "_can_manage_ai_documents", lambda user=None: True)
        assert mod._duplicate_upload_payload(existing)["document_id"] == 77

    def test_failed_visibility_check_fails_closed(self, monkeypatch):
        import app.routes.ai_documents.upload as mod

        def boom(user=None):
            raise RuntimeError("authz backend down")

        monkeypatch.setattr(mod, "_can_manage_ai_documents", boom)
        monkeypatch.setattr(mod, "current_user", SimpleNamespace(id=1))
        assert "document_id" not in mod._duplicate_upload_payload(SimpleNamespace(id=5))


class TestSharedManagePermission:
    def test_management_and_upload_use_the_same_helper(self):
        import app.routes.ai_documents.helpers as helpers
        import app.routes.ai_documents.management as management
        import app.routes.ai_documents.upload as upload

        assert management._can_manage_ai_documents is helpers._can_manage_ai_documents
        assert upload._can_manage_ai_documents is helpers._can_manage_ai_documents

    def test_helper_accepts_admin_or_rbac_permission(self, monkeypatch):
        import app.routes.ai_documents.helpers as helpers
        from app.services.organization.authorization_service import AuthorizationService

        monkeypatch.setattr(AuthorizationService, "is_admin", staticmethod(lambda u: False))
        monkeypatch.setattr(
            AuthorizationService,
            "has_rbac_permission",
            staticmethod(lambda u, perm: perm == "admin.documents.manage"),
        )
        assert helpers._can_manage_ai_documents(SimpleNamespace(id=1)) is True
        monkeypatch.setattr(AuthorizationService, "has_rbac_permission", staticmethod(lambda u, perm: False))
        assert helpers._can_manage_ai_documents(SimpleNamespace(id=1)) is False


# ---------------------------------------------------------------------------
# BE-5: reprocess status restoration
# ---------------------------------------------------------------------------


class TestRestorePendingStatus:
    @pytest.fixture()
    def mgmt(self, monkeypatch):
        import app.routes.admin.ai_management as mod

        monkeypatch.setattr(mod, "db", SimpleNamespace(session=MagicMock()))
        return mod

    def _patch_doc(self, monkeypatch, doc):
        import app.models as models

        fake = SimpleNamespace(query=SimpleNamespace(get=lambda i: doc))
        monkeypatch.setattr(models, "AIDocument", fake)

    def test_status_to_restore(self, mgmt):
        assert mgmt._status_to_restore("completed") == "completed"
        assert mgmt._status_to_restore("failed") == "failed"
        for stuck in ("pending", "processing", None):
            assert mgmt._status_to_restore(stuck) == "failed"

    def test_pending_row_is_restored(self, mgmt, monkeypatch):
        doc = SimpleNamespace(processing_status="pending", processing_error=None)
        self._patch_doc(monkeypatch, doc)
        mgmt._restore_pending_document_status(1, "completed", None)
        assert doc.processing_status == "completed"
        mgmt.db.session.commit.assert_called_once()

    def test_unknown_previous_state_becomes_failed_with_message(self, mgmt, monkeypatch):
        doc = SimpleNamespace(processing_status="pending", processing_error=None)
        self._patch_doc(monkeypatch, doc)
        mgmt._restore_pending_document_status(1, None, None)
        assert doc.processing_status == "failed"
        assert "did not start" in doc.processing_error

    def test_row_moved_on_by_another_worker_is_left_alone(self, mgmt, monkeypatch):
        doc = SimpleNamespace(processing_status="processing", processing_error=None)
        self._patch_doc(monkeypatch, doc)
        mgmt._restore_pending_document_status(1, "completed", None)
        assert doc.processing_status == "processing"
        mgmt.db.session.commit.assert_not_called()

    def test_restore_never_raises(self, mgmt, monkeypatch):
        import app.models as models

        class Boom:
            @property
            def query(self):
                raise RuntimeError("db gone")

        monkeypatch.setattr(models, "AIDocument", Boom())
        mgmt._restore_pending_document_status(1, "completed", None)  # must not raise

    def test_bulk_item_cancelled_after_pending_flip_restores_the_document(self, mgmt, monkeypatch):
        import app.models as models
        import app.routes.ai_documents.upload as upload

        doc = SimpleNamespace(
            id=11, filename="a.pdf", processing_status="completed", processing_error=None,
            total_chunks=3, total_embeddings=3,
        )
        item = SimpleNamespace(id=1, entity_type="ai_document", entity_id=11, status="queued", error=None)
        monkeypatch.setattr(models, "AIDocument", SimpleNamespace(query=SimpleNamespace(get=lambda i: doc)))
        monkeypatch.setattr(models, "AIJobItem", SimpleNamespace(query=SimpleNamespace(get=lambda i: item)))
        monkeypatch.setattr(models, "AIDocumentChunk", SimpleNamespace(query=MagicMock()))
        monkeypatch.setattr(models, "AIEmbedding", SimpleNamespace(query=MagicMock()))
        process = MagicMock()
        monkeypatch.setattr(upload, "_process_document_sync", process)
        monkeypatch.setattr(mgmt, "_resolve_ai_doc_file_for_processing", lambda d: ("/tmp/a.pdf", None, "a.pdf", False))
        cancel_answers = iter([False, True])  # not cancelled at pick-up, cancelled after the pending flip
        monkeypatch.setattr(mgmt, "job_cancel_requested", lambda job_id: next(cancel_answers))

        mgmt._process_reprocess_job_item_sync(Flask(__name__), job_id="j", item_id=1)

        process.assert_not_called()
        assert item.status == "cancelled"
        assert doc.processing_status == "completed", "document must not stay 'pending' after a cancel"


# ---------------------------------------------------------------------------
# BE-8: search route input validation
# ---------------------------------------------------------------------------


class TestSearchRouteValidation:
    @pytest.fixture()
    def search(self, monkeypatch):
        import app.routes.ai_documents.search as mod
        from app.services.organization.authorization_service import AuthorizationService

        store = MagicMock()
        store.hybrid_search.return_value = []
        store.search_similar.return_value = []
        monkeypatch.setattr(mod, "AIVectorStore", lambda: store)
        monkeypatch.setattr(mod, "current_user", SimpleNamespace(id=3))
        monkeypatch.setattr(AuthorizationService, "is_system_manager", staticmethod(lambda u: False))
        monkeypatch.setattr(AuthorizationService, "is_admin", staticmethod(lambda u: False))
        monkeypatch.setattr(AuthorizationService, "has_role", staticmethod(lambda u, r: False))
        return SimpleNamespace(view=inspect.unwrap(mod.search_documents), store=store)

    def _call(self, search, payload):
        app = Flask(__name__)
        with app.test_request_context("/search", method="POST", json=payload):
            rv = search.view()
        resp = rv[0] if isinstance(rv, tuple) else rv
        status = rv[1] if isinstance(rv, tuple) else resp.status_code
        return status

    @pytest.mark.parametrize("top_k,expected", [("abc", 5), (None, 5), (-3, 1), (0, 1), (999, 20), ("7", 7), (True, 5)])
    def test_top_k_is_clamped(self, search, top_k, expected):
        assert self._call(search, {"query": "q", "top_k": top_k, "search_mode": "vector"}) == 200
        assert search.store.search_similar.call_args.kwargs["top_k"] == expected

    @pytest.mark.parametrize("payload", [{"query": ["x"]}, {"query": 5}, {"query": None}, {"query": "  "}, {}])
    def test_non_string_query_is_400(self, search, payload):
        assert self._call(search, payload) == 400

    def test_non_string_file_type_and_mode_do_not_crash(self, search):
        assert self._call(search, {"query": "q", "file_type": 7, "search_mode": {"a": 1}}) == 200
        assert search.store.hybrid_search.called


# ---------------------------------------------------------------------------
# AI-5: planner uses the shared factory / sampling rules
# ---------------------------------------------------------------------------


class TestPlannerUsesSharedSettings:
    def test_reasoning_model_gets_no_temperature_and_token_headroom(self, flask_app, monkeypatch):
        from app.routes.ai_documents import helpers
        import app.services.ai.providers.openai_client as factory

        flask_app.config["OPENAI_QUERY_PLANNER_MODEL"] = "gpt-5-mini"
        create = MagicMock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"retrieval_query": "rq", "focus_country": null}'))]
            )
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        seen = {}

        def fake_factory(**kwargs):
            seen.update(kwargs)
            return client

        monkeypatch.setattr(factory, "get_openai_client", fake_factory)
        plan = helpers._plan_query_with_llm(query="how many people reached")

        assert plan["retrieval_query"] == "rq"
        assert seen["role"] == "rewrite"
        kwargs = create.call_args.kwargs
        assert "temperature" not in kwargs
        assert kwargs["max_completion_tokens"] > 300

    def test_missing_key_returns_plan_unchanged(self, flask_app, monkeypatch):
        from app.routes.ai_documents import helpers

        flask_app.config["OPENAI_API_KEY"] = ""
        plan = helpers._plan_query_with_llm(query="hello")
        assert plan["retrieval_query"] == "hello"

    def test_completion_wrapper_adds_headroom_only_for_reasoning_models(self):
        from app.routes.ai_documents.helpers import _openai_chat_completions_create

        create = MagicMock()
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        _openai_chat_completions_create(client, model_name="gpt-5-mini", messages=[], temperature=0.2, max_completion_tokens=100)
        assert "temperature" not in create.call_args.kwargs
        assert create.call_args.kwargs["max_completion_tokens"] > 100

        _openai_chat_completions_create(client, model_name="gpt-4o-mini", messages=[], temperature=0.2, max_completion_tokens=100)
        assert create.call_args.kwargs["temperature"] == 0.2
        assert create.call_args.kwargs["max_completion_tokens"] == 100


class TestMultistepDecomposeSettings:
    def test_reasoning_model_call_shape_and_fenced_json(self, flask_app, monkeypatch):
        import app.services.ai.documents.multistep_retrieval as ms
        import app.services.ai.providers.openai_client as factory

        flask_app.config["OPENAI_MODEL"] = "gpt-5-mini"
        create = MagicMock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='```json\n["part one is long", "part two is long"]\n```'))]
            )
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(factory, "get_openai_client", lambda **kw: client)

        out = ms.llm_decompose_query("compare a and b in detail", {})

        assert out == ["part one is long", "part two is long"]
        kwargs = create.call_args.kwargs
        assert "max_tokens" not in kwargs and "temperature" not in kwargs
        assert kwargs["max_completion_tokens"] > 200

    def test_llm_failure_falls_back_visibly(self, flask_app, monkeypatch, caplog):
        import app.services.ai.documents.multistep_retrieval as ms
        import app.services.ai.providers.openai_client as factory

        flask_app.config["OPENAI_MODEL"] = "gpt-5-mini"
        create = MagicMock(side_effect=RuntimeError("llm down"))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(factory, "get_openai_client", lambda **kw: client)

        with caplog.at_level("WARNING"):
            out = ms.llm_decompose_query("What is the funding for Syria? And what is the funding for Turkey?", {})

        assert out == ms.decompose_query("What is the funding for Syria? And what is the funding for Turkey?")
        assert any("multistep_decompose" in r.getMessage() for r in caplog.records)
