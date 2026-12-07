"""AI-3 / AI-10: sources and citations derive only from what was retrieved this turn.

DB- and LLM-free (pure parsers + a fake OpenAI client for the verifier).
"""

from types import SimpleNamespace

import pytest
from flask import Flask

from app.utils.ai import ai_citation_parser as cp
from app.utils.ai import ai_sources_parser as sp

CHUNKS = [
    {
        "document_id": 12,
        "document_title": "Syria Emergency Appeal 2024",
        "page_number": 4,
        "content": "Syria reported 14,098 volunteers. Syrian Arab Red Crescent leads the response.",
    },
    {
        "document_id": 13,
        "document_title": "Kenya Country Plan",
        "page_number": 9,
        "content": "Kenya Red Cross runs 47 branches.",
    },
]


# ---------------------------------------------------------------------------
# URL sanitiser
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "url",
    [
        "//evil.example.com/api/ai/documents/12/download",
        "https://evil.example.com/api/ai/documents/12/download",
        "/\\evil.example.com",
        "/api/ai/documents/12/download\n",
        "javascript:alert(1)",
        "/api/ai/documents/99/download",  # real shape, but never retrieved
        "/api/ai/documents/12/download/../../admin",
        "/admin/users",
        None,
        12,
    ],
)
def test_sanitize_source_url_rejects_everything_but_retrieved_download_links(url):
    assert cp.sanitize_source_url(url, {"12", "13"}) is None


def test_sanitize_source_url_accepts_retrieved_document_and_canonicalises():
    assert cp.sanitize_source_url("/api/ai/documents/12/download", {"12"}) == "/api/ai/documents/12/download"
    assert cp.sanitize_source_url("/api/ai/documents/012/download", {"12"}) == "/api/ai/documents/12/download"


def test_is_safe_source_url_is_strict():
    assert cp.is_safe_source_url("/api/ai/documents/5/download")
    for bad in ("//x/api/ai/documents/5/download", "/api/ai/documents/5/download?x=1", "https://a.b/c", "/api/ai/documents/a/download"):
        assert not cp.is_safe_source_url(bad)


# ---------------------------------------------------------------------------
# build_sources_array
# ---------------------------------------------------------------------------

def test_sources_only_from_retrieved_chunks_with_server_built_urls():
    answer = (
        "Syria has 14,098 volunteers [Syria Emergency Appeal 2024, p.4]. "
        "See also [Totally Invented Report, p.2] and [Kenya Country Plan, p.9]."
    )
    out = cp.build_sources_array(answer, CHUNKS)
    titles = {s["title"] for s in out}
    assert titles == {"Syria Emergency Appeal 2024", "Kenya Country Plan"}
    urls = {s["url"] for s in out}
    assert urls == {"/api/ai/documents/12/download", "/api/ai/documents/13/download"}


def test_contradicted_page_is_dropped_but_document_kept():
    out = cp.build_sources_array("Volunteers [Syria Emergency Appeal 2024, p.87].", CHUNKS)
    assert len(out) == 1
    assert out[0]["title"] == "Syria Emergency Appeal 2024"
    assert out[0]["page"] is None


def test_markdown_link_to_unretrieved_document_is_ignored():
    answer = "[Secret - page 3](/api/ai/documents/999/download) and [Kenya Country Plan - page 9](/api/ai/documents/13/download)"
    out = cp.build_sources_array(answer, CHUNKS)
    assert [s["document_id"] for s in out] == [13]


def test_markdown_link_is_not_mistaken_for_inline_citation():
    matched, unmatched = cp.split_inline_citations("[Syria Emergency Appeal 2024](/api/ai/documents/12/download)", CHUNKS)
    assert matched == [] and unmatched == []


# ---------------------------------------------------------------------------
# merge_structured_sources: model-authored URLs never survive
# ---------------------------------------------------------------------------

def _labeled_answer(url):
    return (
        "Answer text.\n\n## Sources\n"
        "- title: Syria Emergency Appeal 2024\n"
        f"  url: {url}\n"
        "  page: 4\n"
    )


@pytest.mark.parametrize(
    "bad_url",
    ["https://evil.example.com/phish", "//evil.example.com/phish", "/api/ai/documents/999/download", "/admin/users"],
)
def test_merge_drops_model_authored_urls(bad_url):
    merged = sp.merge_structured_sources(answer=_labeled_answer(bad_url), retrieved_chunks=CHUNKS)
    assert merged
    assert all(not item.get("url") for item in merged)


def test_merge_keeps_canonical_url_for_retrieved_document():
    merged = sp.merge_structured_sources(
        answer=_labeled_answer("/api/ai/documents/12/download"), retrieved_chunks=CHUNKS
    )
    item = next(i for i in merged if i["title"] == "Syria Emergency Appeal 2024")
    assert item["url"] == "/api/ai/documents/12/download"
    assert item["verified"] is True


def test_merge_document_ids_from_tool_steps_count_as_retrieved():
    steps = [{"action": "search_documents", "observation": {"success": True, "result": [{"document_id": 77}]}}]
    answer = "## Sources\n- title: Some Plan\n  url: /api/ai/documents/77/download\n"
    merged = sp.merge_structured_sources(answer=answer, steps=steps, retrieved_chunks=[])
    assert merged[0]["url"] == "/api/ai/documents/77/download"


def test_render_sources_html_never_links_unsafe_urls():
    html = sp.render_sources_body_html(
        [
            {"title": "Evil", "url": "//evil.example.com/x", "kind": "document"},
            {"title": "Good", "url": "/api/ai/documents/12/download", "kind": "document"},
        ]
    )
    assert "evil.example.com" not in html
    assert "/api/ai/documents/12/download" in html


# ---------------------------------------------------------------------------
# AI-10: verifier reconciles citations and checks named entities
# ---------------------------------------------------------------------------

from app.services.ai.quality import answer_verifier as av  # noqa: E402


def test_reconcile_citations_strips_unmatched_and_repairs_pages():
    answer = "Volunteers [Syria Emergency Appeal 2024, p.99] and [Fake Source Document, p.3] rose."
    out, stripped, corrected = av.reconcile_citations(answer, CHUNKS)
    assert stripped == ["[Fake Source Document, p.3]"]
    assert corrected == ["[Syria Emergency Appeal 2024, p.99]"]
    assert "Fake Source Document" not in out
    assert "[Syria Emergency Appeal 2024]" in out


def test_extract_entities_and_unsupported_entities():
    answer = "The Republic of Narnia and Kenya Red Cross reported increases. Syria also did."
    ents = av._extract_checkable_entities(answer)
    missing = av._unsupported_entities(ents, CHUNKS)
    assert any("Narnia" in m for m in missing)
    assert not any("Kenya" in m for m in missing)


class _FakeCompletions:
    def __init__(self, content=None, raises=None):
        self.calls = []
        self._content = content
        self._raises = raises

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises:
            raise self._raises
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self._content))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
        )


def _patch_client(monkeypatch, completions):
    import app.services.ai.providers.openai_client as oc

    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(oc, "get_openai_client", lambda **kw: client)


@pytest.fixture
def verifier_app(monkeypatch):
    app = Flask("verifier-test")
    app.config.update(AI_ANSWER_VERIFICATION_ENABLED=True, OPENAI_MODEL="gpt-5-mini")
    # Untraced-spend accounting must not need Redis / a DB in unit tests.
    from app.services.ai.policies import usage_budget

    monkeypatch.setattr(usage_budget, "_shared_redis", lambda: None)
    usage_budget.reset_untraced_spend()
    with app.app_context():
        yield app
    usage_budget.reset_untraced_spend()


def test_verifier_reasoning_model_gets_max_completion_tokens_and_no_temperature(monkeypatch, verifier_app):
    comp = _FakeCompletions(content='{"has_unsupported_claims": false, "unsupported_claims": [], "recommendation": "ok"}')
    _patch_client(monkeypatch, comp)
    answer = "Syria reported 14,098 volunteers according to the plan."
    out, modified, unsupported = av.AIAnswerVerifier().verify(answer, CHUNKS)
    assert (out, modified, unsupported) == (answer, False, [])
    kwargs = comp.calls[0]
    assert "max_tokens" not in kwargs
    assert "temperature" not in kwargs
    assert kwargs["max_completion_tokens"] > 300  # headroom for hidden reasoning


def test_verifier_non_reasoning_model_keeps_temperature(monkeypatch, verifier_app):
    verifier_app.config["AI_VERIFIER_MODEL"] = "gpt-4o-mini"
    comp = _FakeCompletions(content='{"unsupported_claims": [], "recommendation": "ok"}')
    _patch_client(monkeypatch, comp)
    av.AIAnswerVerifier().verify("Syria reported 14,098 volunteers according to the plan.", CHUNKS)
    kwargs = comp.calls[0]
    assert kwargs["temperature"] == 0.0 and kwargs["max_completion_tokens"] == 300


def test_verifier_llm_failure_logs_warning_and_falls_back_to_heuristic(monkeypatch, verifier_app, caplog):
    import logging

    from app.services.ai import ai_settings

    _patch_client(monkeypatch, _FakeCompletions(raises=RuntimeError("boom")))
    before = ai_settings.get_fallback_counts().get("answer_verifier", 0)
    answer = "Syria had 111 branches, 222 staff and 333 volunteers in 2024 across the plan."
    with caplog.at_level(logging.WARNING):
        out, modified, unsupported = av.AIAnswerVerifier().verify(answer, CHUNKS)
    assert modified is True and unsupported  # heuristic caught the unsupported numbers
    assert any("fallback engaged" in r.getMessage() for r in caplog.records)
    assert ai_settings.get_fallback_counts()["answer_verifier"] == before + 1


def test_verifier_strips_fabricated_citation_even_without_llm_claims(monkeypatch, verifier_app):
    _patch_client(monkeypatch, _FakeCompletions(content='{"unsupported_claims": [], "recommendation": "ok"}'))
    answer = "Kenya runs 47 branches [Kenya Country Plan, p.9] and more [Imaginary Annual Report, p.2]."
    out, modified, _ = av.AIAnswerVerifier().verify(answer, CHUNKS)
    assert modified is True
    assert "Imaginary Annual Report" not in out
    assert "[Kenya Country Plan, p.9]" in out


def test_verifier_tolerates_malformed_llm_claims_payload(monkeypatch, verifier_app):
    _patch_client(
        monkeypatch,
        _FakeCompletions(content='{"unsupported_claims": "not-a-list", "recommendation": "delete-everything"}'),
    )
    answer = "Syria reported 14,098 volunteers according to the plan."
    out, modified, unsupported = av.AIAnswerVerifier().verify(answer, CHUNKS)
    assert out == answer and not modified and unsupported == []
