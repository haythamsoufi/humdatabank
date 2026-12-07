"""
AI Answer Verifier (Self-Correction)

After the agent produces a final answer, this service:
1. Checks whether all major claims in the answer are supported by retrieved evidence.
2. Optionally uses the LLM to identify unsupported claims.
3. Returns the original or corrected answer along with a list of caveats.

Gated by AI_ANSWER_VERIFICATION_ENABLED (default True).
Falls back gracefully if LLM is unavailable.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Simple fact indicators — numbers and proper nouns that could be unsupported
_NUMERIC_CLAIM_RE = re.compile(r"\b\d[\d,./\s%]+\b")
_CAVEAT_MARKER = "\n\n> **Note:** Some details in this response could not be verified against the available sources. Please consult the original documents for confirmation."


_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL_RE = re.compile(r"(?:https?://|/)[^\s)\]]+")
_LIST_PREFIX_RE = re.compile(r"(?m)^\s*\d+[.)]\s+")
_PAGE_REF_RE = re.compile(r"(?i)\b(?:pages?|pp?\.)\s*\d+(?:\s*[-–]\s*\d+)?")
_DOC_CODE_RE = re.compile(r"\b[A-Z]{2,}[-_][A-Z0-9_-]*\d[A-Z0-9_-]*\b")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_DIGIT_RUN_RE = re.compile(r"\d[\d,]*(?:\.\d+)?%?")


def _extract_checkable_numbers(answer: str) -> List[str]:
    """Numbers worth verifying against sources.

    Excludes things that are not factual claims: URL/path fragments (e.g. ``/api/ai/documents/711/``),
    list numbering, page references, document codes (``UPL-2024-MAASY002``) and calendar years.
    Keeps quantities such as ``14,098`` or ``75%``.
    """
    text = _MD_LINK_RE.sub(r"\1", answer or "")
    text = _URL_RE.sub(" ", text)
    text = _LIST_PREFIX_RE.sub("", text)
    text = _PAGE_REF_RE.sub(" ", text)
    text = _DOC_CODE_RE.sub(" ", text)
    text = _YEAR_RE.sub(" ", text)
    out: List[str] = []
    for tok in _DIGIT_RUN_RE.findall(text):
        digits = re.sub(r"\D", "", tok)
        # Ignore tiny integers (counts of list items, ranks) unless they are percentages.
        if len(digits) < 3 and not tok.endswith("%"):
            continue
        out.append(tok.strip())
    return out


_ENTITY_STOPWORDS = frozenset({
    "sources", "source", "note", "notes", "the", "this", "that", "these", "those", "there", "here",
    "according", "however", "based", "total", "summary", "overview", "january", "february", "march",
    "april", "may", "june", "july", "august", "september", "october", "november", "december",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "page", "pages",
    "table", "figure", "yes", "no", "also", "please", "answer", "data", "databank", "document",
    "documents", "ifrc", "red", "cross", "crescent", "federation", "national", "society", "societies",
})
_ENTITY_RE = re.compile(r"\b[A-Z][\w'’\-]{3,}(?:\s+[A-Z][\w'’\-]{3,}){0,3}\b")
_SENTENCE_START_RE = re.compile(r"(?:^|[.!?:]\s+|\n\s*(?:[-*#>\d.)]+\s*)?)$")


def _extract_checkable_entities(answer: str, max_entities: int = 12) -> List[str]:
    """Capitalised names (countries, organisations, places) that could be fabricated.

    Cheap, regex-only. Skips markdown links/URLs, document codes, sentence-initial single words and
    common headings so ordinary prose does not look like a list of claims.
    """
    text = _MD_LINK_RE.sub(r"\1", answer or "")
    text = _URL_RE.sub(" ", text)
    text = _DOC_CODE_RE.sub(" ", text)
    out: List[str] = []
    seen: set = set()
    for m in _ENTITY_RE.finditer(text):
        phrase = m.group(0).strip()
        words = phrase.split()
        if len(words) == 1 and _SENTENCE_START_RE.search(text[: m.start()]):
            continue
        key = phrase.lower()
        if key in seen or all(w.lower() in _ENTITY_STOPWORDS for w in words):
            continue
        seen.add(key)
        out.append(phrase)
        if len(out) >= max_entities:
            break
    return out


def _unsupported_entities(entities: List[str], chunks: List[Dict[str, Any]]) -> List[str]:
    """Entities none of whose significant words occur in the retrieved evidence."""
    evidence = " ".join(
        f"{c.get('document_title') or ''} {c.get('content') or ''}" for c in chunks if isinstance(c, dict)
    ).lower()
    missing: List[str] = []
    for ent in entities:
        words = [w.lower() for w in ent.split() if len(w) >= 4 and w.lower() not in _ENTITY_STOPWORDS]
        if words and not any(w in evidence for w in words):
            missing.append(ent)
    return missing


def reconcile_citations(
    answer: str, retrieved_chunks: List[Dict[str, Any]]
) -> Tuple[str, List[str], List[str]]:
    """Intersect inline ``[Title, p.N]`` citations with the chunks retrieved this turn (AI-10).

    * a citation whose document was not retrieved is stripped from the answer;
    * a citation whose page contradicts the retrieved chunk pages loses the page.

    Returns ``(answer, stripped_citations, page_corrected_citations)``. Pure; never raises.
    """
    try:
        from app.utils.ai.ai_citation_parser import split_inline_citations, strip_unmatched_citations

        matched, unmatched = split_inline_citations(answer, retrieved_chunks)
        out = strip_unmatched_citations(answer, unmatched) if unmatched else answer
        corrected: List[str] = []
        for cit in matched:
            if not cit.get("page_ok"):
                out = out.replace(cit["citation_text"], f"[{cit['title']}]")
                corrected.append(cit["citation_text"])
        return out, [c["citation_text"] for c in unmatched], corrected
    except Exception as exc:
        logger.warning("reconcile_citations skipped: %s", type(exc).__name__)
        return answer, [], []


def _remove_unsupported_claims(answer: str, unsupported_claims: List[str]) -> str:
    """
    Remove sentences containing unsupported claims from the answer.
    Falls back to the original answer if removal would leave it empty.
    """
    _SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
    sentences = _SENTENCE_SPLIT_RE.split(answer)
    claims_lower = [c.lower().strip() for c in unsupported_claims if c and c.strip()]
    if not claims_lower:
        return answer

    kept: List[str] = []
    for sentence in sentences:
        sentence_lower = sentence.lower()
        has_unsupported = any(claim in sentence_lower for claim in claims_lower)
        if not has_unsupported:
            kept.append(sentence)

    return " ".join(kept)


def _build_verification_prompt(answer: str, chunks: List[Dict[str, Any]], max_chunk_chars: int = 3000) -> str:
    """Build the LLM verification prompt."""
    chunk_texts = "\n\n---\n\n".join(
        f"[Source: {c.get('document_title', 'Unknown')}]\n{c.get('content', '')[:500]}"
        for c in chunks[:8]
    )
    if len(chunk_texts) > max_chunk_chars:
        chunk_texts = chunk_texts[:max_chunk_chars] + "\n...[truncated]"

    return (
        "You are an evidence verifier. Given an AI-generated answer and source excerpts, "
        "identify any factual claims in the answer that are NOT supported by the provided sources. "
        "Check numbers, dates, AND named entities (countries, organisations, places, people).\n\n"
        "Respond with a JSON object:\n"
        "{\n"
        '  "has_unsupported_claims": true/false,\n'
        '  "unsupported_claims": ["..."],  // list of exact phrases, empty if none\n'
        '  "recommendation": "ok" | "add_caveat" | "remove_claim"\n'
        "}\n\n"
        f"ANSWER:\n{answer[:1500]}\n\n"
        f"SOURCES:\n{chunk_texts}"
    )


class AIAnswerVerifier:
    """
    Verifies an agent answer against retrieved source evidence.
    Adds caveats or removes unsupported claims when needed.
    """

    def verify(
        self,
        answer: str,
        retrieved_chunks: List[Dict[str, Any]],
        *,
        trace_steps: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[str, bool, List[str]]:
        """
        Verify the answer against evidence and optionally self-correct.

        Returns:
            (final_answer, was_modified, unsupported_claims)
        """
        try:
            from flask import current_app
            enabled = current_app.config.get("AI_ANSWER_VERIFICATION_ENABLED", True)
            if not enabled:
                return answer, False, []
        except Exception:
            return answer, False, []

        if not answer or not retrieved_chunks:
            return answer, False, []

        # AI-10: citations must point at chunks retrieved this turn - strip/repair the rest first.
        answer, _stripped_cites, _page_fixed_cites = reconcile_citations(answer, retrieved_chunks)
        cites_modified = bool(_stripped_cites or _page_fixed_cites)
        if cites_modified:
            logger.warning(
                "Answer verifier: stripped %d unmatched citation(s), corrected %d page(s)",
                len(_stripped_cites), len(_page_fixed_cites),
            )
            if trace_steps is not None:
                trace_steps.append({
                    "step": len(trace_steps) + 1,
                    "type": "verification",
                    "thought": "Citation check: removed citations that match no retrieved source.",
                    "action": "verify_answer",
                    "observation": {
                        "stripped_citations": _stripped_cites[:5],
                        "page_corrected_citations": _page_fixed_cites[:5],
                    },
                })

        if trace_steps:
            try:
                from app.services.ai.planning.query_intent_helpers import bulk_databank_tool_satisfied
                if bulk_databank_tool_satisfied(trace_steps):
                    return answer, cites_modified, []
                # Do not verify databank numeric claims against document chunks when
                # this turn already has structured databank tool results.
                if any(
                    (s or {}).get("action") in {
                        "get_form_field_values_for_all_countries",
                        "get_form_field_value",
                        "get_indicator_values_for_all_countries",
                        "get_indicator_value",
                        "get_assignment_indicator_values",
                    }
                    for s in trace_steps
                ):
                    return answer, cites_modified, []
            except Exception as exc:
                logger.debug("Answer verifier: bulk databank check skipped: %s", exc)

        # Fast path: if answer has no numeric/entity claims and is short, skip LLM check
        has_numeric = bool(_extract_checkable_numbers(answer))
        entities = _extract_checkable_entities(answer)
        if not has_numeric and not entities and len(answer) < 200:
            return answer, cites_modified, []

        unsupported: List[str] = []
        recommendation = "ok"

        try:
            from app.services.ai import ai_settings
            from app.services.ai.providers.openai_client import get_openai_client

            model = ai_settings.get_model("verifier")
            client = get_openai_client(role="verifier")

            prompt = _build_verification_prompt(answer, retrieved_chunks)
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                # Reasoning models reject max_tokens/temperature and need headroom for hidden reasoning.
                **ai_settings.completion_token_kwargs(model, 300),
                **ai_settings.sampling_kwargs(model, temperature=0.0),
            )
            try:
                from app.services.ai.policies.usage_budget import record_untraced_usage

                record_untraced_usage(getattr(resp, "usage", None), model)
            except Exception:  # accounting must never break verification
                pass
            import json
            result = json.loads(resp.choices[0].message.content or "{}")
            claims = result.get("unsupported_claims", [])
            unsupported = [str(c) for c in claims if c] if isinstance(claims, list) else []
            recommendation = result.get("recommendation", "ok")
            if recommendation not in {"ok", "add_caveat", "remove_claim"}:
                recommendation = "add_caveat" if unsupported else "ok"

        except Exception as exc:
            try:
                from app.services.ai import ai_settings as _ai_settings

                _ai_settings.log_fallback("answer_verifier", exc, detail="using heuristic check")
            except Exception:  # pragma: no cover
                logger.warning("Answer verification LLM call failed: %s", type(exc).__name__)
            # Heuristic fallback: numeric claims and named entities absent from the sources
            chunk_combined = " ".join(
                (c.get("content") or "")[:500] for c in retrieved_chunks[:5]
            ).lower()
            answer_nums = _extract_checkable_numbers(answer)
            unverified = [n for n in answer_nums if n.replace(",", "") not in chunk_combined]
            unverified_entities = _unsupported_entities(entities, retrieved_chunks)
            if len(unverified) > 2 or len(unverified_entities) >= 3:
                recommendation = "add_caveat"
                unsupported = (unverified[:5] + unverified_entities[:5])[:8]

        final_answer = answer
        modified = cites_modified

        if recommendation == "remove_claim" and unsupported:
            cleaned = _remove_unsupported_claims(answer, unsupported)
            if cleaned and cleaned.strip() and len(cleaned.strip()) > 30:
                final_answer = cleaned.rstrip() + _CAVEAT_MARKER
                modified = True
                logger.info(
                    "Answer verifier: removed %d unsupported claim(s) and added caveat: %s",
                    len(unsupported), unsupported[:3],
                )
            else:
                final_answer = answer + _CAVEAT_MARKER
                modified = True
                logger.info(
                    "Answer verifier: remove_claim would leave answer too short; added caveat only for %d claim(s): %s",
                    len(unsupported), unsupported[:3],
                )
        elif recommendation == "add_caveat" and unsupported:
            final_answer = answer + _CAVEAT_MARKER
            modified = True
            logger.info(
                "Answer verifier: added caveat for %d unsupported claim(s): %s",
                len(unsupported), unsupported[:3],
            )

        # Log the verification step into trace_steps if provided
        if trace_steps is not None:
            trace_steps.append({
                "step": len(trace_steps) + 1,
                "type": "verification",
                "thought": f"Verification: {len(unsupported)} unsupported claim(s) found. Recommendation: {recommendation}.",
                "action": "verify_answer",
                "observation": {
                    "recommendation": recommendation,
                    "unsupported_claims": unsupported[:5],
                    "modified": modified,
                },
            })

        return final_answer, modified, unsupported


def verify_answer(
    answer: str,
    retrieved_chunks: List[Dict[str, Any]],
    trace_steps: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, bool, List[str]]:
    """Convenience wrapper. Safe to call; never raises."""
    try:
        return AIAnswerVerifier().verify(answer, retrieved_chunks, trace_steps=trace_steps)
    except Exception as exc:
        logger.warning("verify_answer: unexpected error: %s", exc)
        return answer, False, []
