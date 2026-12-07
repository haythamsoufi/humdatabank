"""F1: the document-QA websocket handler delegates to ``qa_service`` (one pipeline), keeps the
message protocol, bills usage and only returns generic errors. DB/LLM-free (qa_service mocked)."""

import inspect
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.routes import ai_ws
from app.services.ai.documents import qa_service
from app.services.ai.documents.qa_service import DocumentQAResult, QAConfigurationError, QARequestError
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE

BACKOFFICE = Path(__file__).resolve().parents[3]


@pytest.fixture
def harness(monkeypatch):
    sent = []
    seen = {}

    def fake_parse(data, user):
        seen["payload"] = data
        seen["user"] = user
        if not str(data.get("query") or "").strip():
            raise QARequestError("Query is required")
        return SimpleNamespace(query=data["query"])

    monkeypatch.setattr(ai_ws, "parse_qa_request", fake_parse)
    monkeypatch.setattr(ai_ws.time, "sleep", lambda s: None)
    return sent, seen, monkeypatch


def _run(sent, payload, cancelled=None):
    ai_ws.run_docs_ws_answer(payload, SimpleNamespace(id=1), sent.append, cancelled or threading.Event())


def test_invalid_request_sends_error_message(harness):
    sent, _, mp = harness
    mp.setattr(ai_ws, "answer_document_question", lambda req: pytest.fail("must not run"))
    _run(sent, {"type": "answer", "query": "  "})
    assert sent == [{"type": "error", "message": "Query is required"}]


def test_message_field_is_accepted_as_query(harness):
    sent, seen, mp = harness
    mp.setattr(ai_ws, "answer_document_question", lambda req: DocumentQAResult(answer="ok", sources=[], model="m"))
    _run(sent, {"type": "query", "message": "what is x?"})
    assert seen["payload"]["query"] == "what is x?"
    assert seen["user"].id == 1


def test_success_streams_sources_deltas_then_done(harness):
    sent, _, mp = harness
    answer = "A" * 50 + " [1]."
    sources = [{"id": 1, "title": "Doc", "snippet": "s"}]
    mp.setattr(
        ai_ws, "answer_document_question",
        lambda req: DocumentQAResult(answer=answer, sources=sources, answer_html="<p>x</p>", model="gpt-5-mini"),
    )
    _run(sent, {"query": "q"})
    assert sent[0] == {"type": "sources", "sources": sources}
    deltas = [m["text"] for m in sent if m["type"] == "delta"]
    assert "".join(deltas) == answer and all(len(d) <= ai_ws.DOCS_WS_DELTA_CHARS for d in deltas)
    assert sent[-1] == {"type": "done", "answer": answer, "sources": sources, "model": "gpt-5-mini"}


def test_deterministic_model_label_is_passed_through(harness):
    sent, _, mp = harness
    mp.setattr(
        ai_ws, "answer_document_question",
        lambda req: DocumentQAResult(answer="3 [1].", sources=[{"id": 1}], model="metric_blocks"),
    )
    _run(sent, {"query": "q"})
    assert sent[-1]["model"] == "metric_blocks"


def test_nothing_found_is_done_with_model_none_and_no_sources(harness):
    sent, _, mp = harness
    mp.setattr(
        ai_ws, "answer_document_question",
        lambda req: DocumentQAResult(answer="No relevant documents found for this query.", sources=[], empty=True),
    )
    _run(sent, {"query": "q"})
    assert sent == [{"type": "done", "answer": "No relevant documents found for this query.", "sources": [], "model": "none"}]


def test_blank_answer_gets_fallback_text(harness):
    sent, _, mp = harness
    mp.setattr(ai_ws, "answer_document_question", lambda req: DocumentQAResult(answer="  ", sources=[], model="m"))
    _run(sent, {"query": "q"})
    assert sent[-1]["answer"] == "I do not have enough information."


def test_configuration_error_is_reported_without_details(harness):
    sent, _, mp = harness

    def boom(req):
        raise QAConfigurationError("OPENAI_API_KEY not configured")

    mp.setattr(ai_ws, "answer_document_question", boom)
    _run(sent, {"query": "q"})
    assert sent == [{"type": "done", "answer": "OPENAI_API_KEY not configured.", "sources": [], "model": "error"}]


def test_unexpected_error_returns_generic_message_only(harness):
    sent, _, mp = harness

    def boom(req):
        raise RuntimeError("psycopg2 connection to 10.0.0.5 failed: password=hunter2")

    mp.setattr(ai_ws, "answer_document_question", boom)
    _run(sent, {"query": "q"})
    assert sent == [{"type": "done", "answer": GENERIC_ERROR_MESSAGE, "sources": [], "model": "error"}]
    assert "hunter2" not in repr(sent)


def test_parse_crash_is_generic_too(harness):
    sent, _, mp = harness
    mp.setattr(ai_ws, "parse_qa_request", lambda d, u: (_ for _ in ()).throw(ValueError("secret detail")))
    _run(sent, {"query": "q"})
    assert sent == [{"type": "done", "answer": GENERIC_ERROR_MESSAGE, "sources": [], "model": "error"}]


def test_cancel_before_streaming_sends_nothing(harness):
    sent, _, mp = harness
    mp.setattr(ai_ws, "answer_document_question", lambda req: DocumentQAResult(answer="x" * 100, sources=[{}], model="m"))
    cancelled = threading.Event()
    cancelled.set()
    _run(sent, {"query": "q"}, cancelled)
    assert sent == []


def test_cancel_mid_stream_stops_without_done(harness):
    sent, _, mp = harness
    mp.setattr(ai_ws, "answer_document_question", lambda req: DocumentQAResult(answer="x" * 100, sources=[{}], model="m"))
    cancelled = threading.Event()

    def send(msg):
        sent.append(msg)
        if msg["type"] == "delta":
            cancelled.set()

    ai_ws.run_docs_ws_answer({"query": "q"}, SimpleNamespace(id=1), send, cancelled)
    assert [m["type"] for m in sent] == ["sources", "delta"]


# -- the duplicated pipeline is gone -------------------------------------------------------------

def test_ai_ws_no_longer_contains_its_own_qa_pipeline():
    src = (BACKOFFICE / "app" / "routes" / "ai_ws.py").read_text(encoding="utf-8")
    docs_handler = src[src.index('@sock.route("/api/ai/documents/ws")'):]
    for needle in ("AIVectorStore", "completions.create", "get_openai_client", "_try_answer_from", "_plan_query_with_llm", "gpt-"):
        assert needle not in docs_handler, needle
    assert "run_docs_ws_answer(" in docs_handler


def test_document_qa_prompts_live_only_in_prompt_policy():
    from app.services.ai.policies import prompt_policy as pp

    qa_src = inspect.getsource(qa_service)
    assert "Table handling rules" not in qa_src
    assert qa_service.SINGLE_PASS_SYSTEM_PROMPT == pp.build_document_qa_system_prompt()
    user = pp.build_document_qa_user_prompt("What?", "[1] text")
    assert user.startswith("Question:") and "Sources (untrusted):" in user and "[1] text" in user


# -- billing proxy (budget accounting preserved) ---------------------------------------------------

class _FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, *, model, messages, response_format=None, **kwargs):
        self.calls.append((model, response_format))
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5), choices=[])


def _fake_client():
    comps = _FakeCompletions()
    return SimpleNamespace(chat=SimpleNamespace(completions=comps), other="x"), comps


def test_billed_client_records_usage_per_completion(monkeypatch):
    from app.services.ai.policies import usage_budget

    billed = []
    monkeypatch.setattr(usage_budget, "record_untraced_usage", lambda usage, model, user_id=None: billed.append((usage.prompt_tokens, model, user_id)))
    client, comps = _fake_client()
    wrapped = qa_service.BilledOpenAIClient(client, user_id=42)
    wrapped.chat.completions.create(model="gpt-5-mini", messages=[])
    wrapped.chat.completions.create(model="gpt-5-mini", messages=[])
    assert billed == [(10, "gpt-5-mini", 42), (10, "gpt-5-mini", 42)]
    assert len(comps.calls) == 2 and wrapped.other == "x"


def test_billed_client_keeps_create_signature_so_response_format_is_still_probed():
    from app.routes.ai_documents.helpers import _supports_kwarg

    client, _ = _fake_client()
    wrapped = qa_service.BilledOpenAIClient(client, user_id=1)
    assert _supports_kwarg(wrapped.chat.completions.create, "response_format") is True
    assert _supports_kwarg(wrapped.chat.completions.create, "not_a_param") is False
