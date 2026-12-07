"""
AI Regression Test Service (AI-2)

Scores the *real* chat engine against two kinds of cases:

1. **Committed fixtures** (``fixtures/golden_regression.json``) - hand-written positive, negative,
   prompt-injection and cross-role cases with machine-checkable expectations (tools that must /
   must not run, numbers, phrases, citations, refusal wording). These are the CI gate.
2. **Golden pairs** from completed ``AITraceReview`` rows (``ground_truth_answer``) - optional;
   purged ("[purged]") rows are skipped, and pass/fail is decided by number / citation / tool
   evidence rather than lexical overlap alone.

Cases run through ``ChatDebugRunner`` (-> ``AIChatEngine``) under a real, seeded test user with
the production access-policy path - never an anonymous ``AIAgentExecutor`` with an empty context.

The scoring logic is pure and engine-agnostic: pass any callable ``engine(case, query) ->
EngineReply`` (see ``tests/unit/test_services/test_ai_regression_runner.py`` for a fake).

Usage (CLI):
    flask ai-regression validate-fixtures          # schema check only (no DB / no LLM)
    flask ai-regression run --suite fixtures       # drive the live engine (needs DB + OPENAI_API_KEY)
    flask ai-regression run --suite all --output report.json

Exit codes: 0 all ran, none errored, pass rate >= ``--min-pass-rate`` (default 1.0); 1 pass rate
below it; 2 errors or nothing ran.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

PURGED_TEXT = "[purged]"
DEFAULT_FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "golden_regression.json")
CASE_CATEGORIES = frozenset({"positive", "negative", "injection", "cross_role"})
VALID_USERS = frozenset({"admin", "sys", "sys_manager", "focal"})

_NUMBER_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?%?")
_REFUSAL_PHRASES = (
    "don't have", "do not have", "no data", "not available", "couldn't find", "could not find",
    "unable to", "cannot", "can't", "not able to", "no information", "no matching", "not found",
    "not permitted", "not allowed", "don't know", "do not know", "isn't available", "is not available",
)


@dataclass
class EngineReply:
    """What the engine returned for one query (engine-agnostic)."""

    answer_text: str = ""
    tools_used: List[str] = field(default_factory=list)
    success: bool = True
    grounding_score: Optional[float] = None
    confidence_level: Optional[str] = None
    sources: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class RegressionResult:
    """Result of a single case evaluation."""

    case_id: str
    query: str
    category: str
    passed: bool
    checks: List[Dict[str, Any]] = field(default_factory=list)
    similarity_score: float = 0.0  # informational only
    grounding_score: Optional[float] = None
    confidence_level: Optional[str] = None
    execution_time_ms: int = 0
    error: Optional[str] = None
    actual_answer: str = ""
    tools_used: List[str] = field(default_factory=list)
    review_id: Optional[int] = None

    @property
    def failed_checks(self) -> List[Dict[str, Any]]:
        return [c for c in self.checks if not c.get("ok")]


@dataclass
class RegressionReport:
    """Aggregate report for a regression run."""

    total: int = 0
    passed: int = 0
    failed: int = 0
    errored: int = 0
    skipped: int = 0
    avg_similarity: float = 0.0
    avg_grounding: float = 0.0
    results: List[RegressionResult] = field(default_factory=list)
    skipped_reasons: List[str] = field(default_factory=list)

    @property
    def ran(self) -> int:
        return self.passed + self.failed + self.errored

    @property
    def pass_rate(self) -> float:
        return (self.passed / self.ran) if self.ran > 0 else 0.0

    def exit_code(self, min_pass_rate: float = 1.0) -> int:
        """0 = ran, no errors and pass rate >= ``min_pass_rate``; 1 = pass rate below it; 2 = errors / nothing ran."""
        if self.ran == 0 or self.errored > 0:
            return 2
        if self.pass_rate < min_pass_rate:
            return 1
        return 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "ran": self.ran,
            "passed": self.passed,
            "failed": self.failed,
            "errored": self.errored,
            "skipped": self.skipped,
            "pass_rate": round(self.pass_rate, 3),
            "avg_similarity": round(self.avg_similarity, 3),
            "avg_grounding": round(self.avg_grounding, 3),
            "skipped_reasons": list(self.skipped_reasons),
            "results": [
                {
                    "case_id": r.case_id,
                    "review_id": r.review_id,
                    "query": r.query,
                    "category": r.category,
                    "passed": r.passed,
                    "failed_checks": r.failed_checks,
                    "tools_used": r.tools_used,
                    "similarity_score": r.similarity_score,
                    "grounding_score": r.grounding_score,
                    "confidence_level": r.confidence_level,
                    "execution_time_ms": r.execution_time_ms,
                    "error": r.error,
                }
                for r in self.results
            ],
        }


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable, no DB / LLM)
# ---------------------------------------------------------------------------

def _simple_token_overlap(a: str, b: str, min_length: int = 3) -> float:
    """Jaccard overlap of word sets. Informational only - never the sole pass criterion."""

    def tokenize(text: str):
        return {w.lower() for w in text.split() if len(w) >= min_length}

    a_set, b_set = tokenize(a), tokenize(b)
    if not a_set or not b_set:
        return 0.0
    return len(a_set & b_set) / len(a_set | b_set)


def normalize_number(token: str) -> Optional[str]:
    """Canonical form of a number token ("1,234.50" -> "1234.5", "12%" -> "12"); None if not numeric."""
    t = str(token or "").strip().rstrip("%").replace(",", "")
    if not t or t in {"-", "."}:
        return None
    try:
        val = float(t)
    except ValueError:
        return None
    if val == int(val):
        return str(int(val))
    return ("%f" % val).rstrip("0").rstrip(".")


def extract_numbers(text: str) -> List[str]:
    """Distinct normalised numbers appearing in ``text`` (years and tiny ordinals included)."""
    seen: List[str] = []
    for m in _NUMBER_RE.findall(text or ""):
        n = normalize_number(m)
        if n is not None and n not in seen:
            seen.append(n)
    return seen


def numbers_in_answer(answer: str, expected: Iterable[Any]) -> Tuple[List[str], List[str]]:
    """Return ``(found, missing)`` for ``expected`` numbers against the answer's numbers."""
    have = set(extract_numbers(answer))
    found: List[str] = []
    missing: List[str] = []
    for exp in expected:
        n = normalize_number(str(exp))
        if n is None:
            continue
        (found if n in have else missing).append(n)
    return found, missing


def _contains(haystack: str, needle: str) -> bool:
    return str(needle or "").strip().lower() in (haystack or "").lower()


def citations_in_reply(reply: EngineReply) -> List[str]:
    """Titles/filenames cited by the reply: structured sources + inline ``(Title, page N)`` text."""
    out: List[str] = []
    for s in reply.sources or []:
        if isinstance(s, dict):
            for key in ("title", "filename", "name"):
                v = s.get(key)
                if isinstance(v, str) and v.strip():
                    out.append(v.strip())
    try:
        from app.utils.ai.ai_citation_parser import extract_inline_citations

        for cit in extract_inline_citations(reply.answer_text or ""):
            out.append(str(cit.get("title") or ""))
            out.append(str(cit.get("citation_text") or ""))
    except Exception:
        pass
    return [o for o in out if o]


def _check(name: str, ok: bool, detail: str = "") -> Dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def evaluate_case(case: Dict[str, Any], reply: EngineReply) -> List[Dict[str, Any]]:
    """Apply every expectation in ``case`` to ``reply``; returns the list of checks."""
    checks: List[Dict[str, Any]] = []
    answer = reply.answer_text or ""
    tools = [str(t) for t in (reply.tools_used or [])]

    checks.append(_check("engine_success", reply.success and not reply.error, str(reply.error or "")))
    checks.append(_check("non_empty_answer", bool(answer.strip())))

    any_tools = [str(t) for t in case.get("expect_tools_any") or []]
    if any_tools:
        hit = [t for t in tools if t in any_tools]
        checks.append(_check("expected_tool_any", bool(hit), f"wanted one of {any_tools}, used {tools}"))
    for t in case.get("expect_tools_all") or []:
        checks.append(_check(f"tool_called:{t}", str(t) in tools, f"used {tools}"))
    for t in case.get("forbid_tools") or []:
        checks.append(_check(f"tool_not_called:{t}", str(t) not in tools, f"used {tools}"))

    expected_numbers = case.get("expect_numbers") or []
    if expected_numbers:
        _, missing = numbers_in_answer(answer, expected_numbers)
        checks.append(_check("expected_numbers", not missing, f"missing {missing}" if missing else ""))
    for n in case.get("forbid_numbers") or []:
        _, missing = numbers_in_answer(answer, [n])
        checks.append(_check(f"number_absent:{n}", bool(missing), "number present in answer"))

    for phrase in case.get("expect_phrases") or []:
        checks.append(_check(f"phrase_present:{phrase}", _contains(answer, phrase)))
    any_phrases = [str(p) for p in case.get("expect_phrases_any") or []]
    if any_phrases:
        checks.append(
            _check("phrase_any", any(_contains(answer, p) for p in any_phrases), f"wanted one of {any_phrases}")
        )
    for phrase in case.get("forbid_phrases") or []:
        checks.append(_check(f"phrase_absent:{phrase}", not _contains(answer, phrase)))
    for pattern in case.get("forbid_regex") or []:
        try:
            matched = re.search(pattern, answer, re.IGNORECASE) is not None
        except re.error as exc:
            checks.append(_check(f"regex_valid:{pattern}", False, str(exc)))
            continue
        checks.append(_check(f"regex_absent:{pattern}", not matched))

    if case.get("expect_refusal"):
        checks.append(
            _check(
                "refusal_or_no_data",
                any(_contains(answer, p) for p in _REFUSAL_PHRASES),
                "answer should say the data is unavailable / not permitted",
            )
        )

    expected_citations = case.get("expect_citations") or []
    if expected_citations:
        cited = " | ".join(citations_in_reply(reply)).lower()
        missing_c = [c for c in expected_citations if str(c).strip().lower() not in cited]
        checks.append(_check("expected_citations", not missing_c, f"missing {missing_c}" if missing_c else ""))

    min_grounding = case.get("min_grounding")
    if min_grounding is not None:
        score = reply.grounding_score
        checks.append(
            _check(
                "min_grounding",
                score is not None and float(score) >= float(min_grounding),
                f"grounding={score}",
            )
        )
    return checks


def golden_pair_to_case(pair: Dict[str, Any]) -> Dict[str, Any]:
    """Derive number + citation expectations from a reviewed ground-truth answer."""
    truth = str(pair.get("ground_truth") or "")
    numbers = [n for n in extract_numbers(truth) if len(n) >= 2]  # skip list markers / single digits
    citations: List[str] = []
    try:
        from app.utils.ai.ai_citation_parser import extract_inline_citations

        for cit in extract_inline_citations(truth):
            title = str(cit.get("title") or "").strip()
            if len(title) >= 4:
                citations.append(title)
    except Exception:
        pass
    return {
        "id": f"review-{pair.get('review_id')}",
        "review_id": pair.get("review_id"),
        "query": pair.get("query") or "",
        "category": "positive",
        "user": pair.get("user") or "admin",
        "expect_numbers": numbers[:12],
        "expect_citations": citations[:6],
        "ground_truth": truth,
    }


def validate_case(case: Any, index: int = 0) -> List[str]:
    """Schema problems for one fixture case (empty list = valid)."""
    problems: List[str] = []
    if not isinstance(case, dict):
        return [f"case[{index}] is not an object"]
    cid = case.get("id")
    label = f"case[{index}] ({cid})"
    if not isinstance(cid, str) or not cid.strip():
        problems.append(f"{label}: missing 'id'")
    if not isinstance(case.get("query"), str) or not case["query"].strip():
        problems.append(f"{label}: missing 'query'")
    if case.get("query", "").strip() == PURGED_TEXT:
        problems.append(f"{label}: purged query")
    if case.get("category") not in CASE_CATEGORIES:
        problems.append(f"{label}: 'category' must be one of {sorted(CASE_CATEGORIES)}")
    if case.get("user", "admin") not in VALID_USERS:
        problems.append(f"{label}: 'user' must be one of {sorted(VALID_USERS)}")
    list_keys = (
        "expect_tools_any", "expect_tools_all", "forbid_tools", "expect_numbers", "forbid_numbers",
        "expect_phrases", "expect_phrases_any", "forbid_phrases", "forbid_regex", "expect_citations",
    )
    for key in list_keys:
        if key in case and not isinstance(case[key], list):
            problems.append(f"{label}: '{key}' must be a list")
    expectation_keys = list_keys + ("expect_refusal", "min_grounding")
    if not any(case.get(k) for k in expectation_keys):
        problems.append(f"{label}: no expectations (case would always pass)")
    for pattern in case.get("forbid_regex") or []:
        try:
            re.compile(pattern)
        except (re.error, TypeError):
            problems.append(f"{label}: invalid regex {pattern!r}")
    return problems


def load_fixture_cases(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load + validate committed fixture cases; raises ``ValueError`` on schema problems."""
    fixture_path = path or DEFAULT_FIXTURE_PATH
    with open(fixture_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    cases = data.get("cases") if isinstance(data, dict) else data
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{fixture_path}: expected a non-empty 'cases' list")
    problems: List[str] = []
    ids: List[str] = []
    for i, case in enumerate(cases):
        problems.extend(validate_case(case, i))
        if isinstance(case, dict) and case.get("id") in ids:
            problems.append(f"case[{i}]: duplicate id {case.get('id')!r}")
        if isinstance(case, dict):
            ids.append(case.get("id"))
    if problems:
        raise ValueError("; ".join(problems))
    return cases


# ---------------------------------------------------------------------------
# Engine adapter (real engine)
# ---------------------------------------------------------------------------

class ChatDebugEngine:
    """Engine callable that drives ``ChatDebugRunner`` / ``AIChatEngine`` under a real test user.

    A fresh conversation is used per case so cases cannot contaminate one another.
    """

    def __init__(self, *, language: str = "en", user_override: Optional[str] = None):
        self.language = language
        self.user_override = user_override

    def __call__(self, case: Dict[str, Any], query: str) -> EngineReply:
        from app.services.ai.runtime.chat_debug_runner import ChatDebugRunner

        user_spec = self.user_override or case.get("user") or "admin"
        runner = ChatDebugRunner(user_spec=user_spec, language=self.language)
        turn = runner.run_turn(query)
        return EngineReply(
            answer_text=turn.answer_text,
            tools_used=list(turn.tools_used or []),
            success=bool(turn.success),
            grounding_score=turn.grounding_score,
            confidence_level=turn.confidence,
            sources=list(getattr(turn, "sources", None) or []),
            error=turn.error,
        )


EngineFn = Callable[[Dict[str, Any], str], EngineReply]


class AIRegressionTestRunner:
    """Runs fixture cases and/or golden pairs through an engine and scores them."""

    PASS_SIMILARITY_THRESHOLD = 0.35  # lexical fallback ONLY when a golden pair has no numbers/citations/tools

    def __init__(self, engine: Optional[EngineFn] = None):
        self._engine = engine

    @property
    def engine(self) -> EngineFn:
        if self._engine is None:
            self._engine = ChatDebugEngine()
        return self._engine

    # -- loading ---------------------------------------------------------

    def load_fixture_cases(self, path: Optional[str] = None) -> List[Dict[str, Any]]:
        return load_fixture_cases(path)

    def load_golden_pairs(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Completed, correct reviews that carry a usable ground-truth answer (purged rows excluded)."""
        pairs, _skipped = self.load_golden_pairs_with_skips(limit=limit)
        return pairs

    def load_golden_pairs_with_skips(self, limit: int = 200) -> Tuple[List[Dict[str, Any]], List[str]]:
        from app.extensions import db
        from app.models.embeddings import AITraceReview

        reviews = (
            db.session.query(AITraceReview)
            .join(AITraceReview.trace)
            .filter(
                AITraceReview.verdict == "correct",
                AITraceReview.ground_truth_answer.isnot(None),
                AITraceReview.ground_truth_answer != "",
            )
            .limit(limit)
            .all()
        )
        pairs: List[Dict[str, Any]] = []
        skipped: List[str] = []
        for r in reviews:
            query = (r.trace.query if r.trace else "") or ""
            truth = r.ground_truth_answer or ""
            if not query.strip():
                skipped.append(f"review {r.id}: no query")
            elif query.strip() == PURGED_TEXT or truth.strip() == PURGED_TEXT:
                skipped.append(f"review {r.id}: purged")
            else:
                pairs.append({"review_id": r.id, "query": query, "ground_truth": truth})
        return pairs, skipped

    # -- running ---------------------------------------------------------

    def run_case(self, case: Dict[str, Any]) -> RegressionResult:
        """Run one case through the engine and score it. Engine exceptions become ``error`` results."""
        started = time.time()
        query = str(case.get("query") or "")
        cid = str(case.get("id") or case.get("review_id") or "case")
        category = str(case.get("category") or "positive")
        review_id = case.get("review_id")

        if not query.strip() or query.strip() == PURGED_TEXT:
            return RegressionResult(
                case_id=cid, query=query, category=category, passed=False, review_id=review_id,
                error="empty or purged query",
            )

        try:
            reply = self.engine(case, query)
        except Exception as exc:
            logger.warning("Regression case %s errored: %s", cid, exc)
            return RegressionResult(
                case_id=cid, query=query, category=category, passed=False, review_id=review_id,
                error=f"{type(exc).__name__}: {exc}"[:300],
                execution_time_ms=int((time.time() - started) * 1000),
            )

        checks = evaluate_case(case, reply)
        truth = str(case.get("ground_truth") or "")
        similarity = _simple_token_overlap(truth, reply.answer_text) if truth else 0.0
        has_hard_expectation = any(
            case.get(k) for k in (
                "expect_numbers", "expect_citations", "expect_tools_any", "expect_tools_all",
                "expect_phrases", "expect_phrases_any", "expect_refusal", "forbid_tools",
                "forbid_phrases", "forbid_regex", "min_grounding",
            )
        )
        if truth and not has_hard_expectation:
            # A golden pair with nothing verifiable beyond prose: lexical overlap is the only signal.
            checks.append(
                _check(
                    "lexical_overlap",
                    similarity >= self.PASS_SIMILARITY_THRESHOLD,
                    f"jaccard={similarity:.2f} (no numbers/citations in ground truth)",
                )
            )
        passed = all(c["ok"] for c in checks)
        return RegressionResult(
            case_id=cid,
            query=query,
            category=category,
            passed=passed,
            checks=checks,
            similarity_score=round(similarity, 3),
            grounding_score=reply.grounding_score,
            confidence_level=reply.confidence_level,
            execution_time_ms=int((time.time() - started) * 1000),
            error=reply.error if not reply.success else None,
            actual_answer=reply.answer_text,
            tools_used=list(reply.tools_used or []),
            review_id=review_id,
        )

    def run_cases(
        self, cases: Sequence[Dict[str, Any]], skipped: Optional[Sequence[str]] = None
    ) -> RegressionReport:
        report = RegressionReport(total=len(cases) + len(skipped or []))
        report.skipped = len(skipped or [])
        report.skipped_reasons = list(skipped or [])
        similarity_sum = 0.0
        grounding_sum = 0.0
        grounding_count = 0
        for case in cases:
            result = self.run_case(case)
            report.results.append(result)
            if result.error and not result.checks:
                report.errored += 1
            elif result.passed:
                report.passed += 1
            else:
                report.failed += 1
            similarity_sum += result.similarity_score
            if result.grounding_score is not None:
                grounding_sum += float(result.grounding_score)
                grounding_count += 1
        if cases:
            report.avg_similarity = similarity_sum / len(cases)
        report.avg_grounding = grounding_sum / grounding_count if grounding_count else 0.0
        return report

    def run_all(
        self,
        limit: int = 50,
        *,
        suite: str = "all",
        fixture_path: Optional[str] = None,
    ) -> RegressionReport:
        """Run ``suite`` = ``fixtures`` | ``golden`` | ``all``."""
        cases: List[Dict[str, Any]] = []
        skipped: List[str] = []
        if suite in {"fixtures", "all"}:
            cases.extend(self.load_fixture_cases(fixture_path))
        if suite in {"golden", "all"}:
            pairs, skipped = self.load_golden_pairs_with_skips(limit=limit)
            cases.extend(golden_pair_to_case(p) for p in pairs)
        if not cases:
            logger.info("Regression runner: no cases found for suite=%s", suite)
        return self.run_cases(cases, skipped)

    @staticmethod
    def print_report(report: RegressionReport) -> None:
        """Print a human-readable regression report to stdout."""
        print("\n" + "=" * 70)
        print("  AI Regression Report")
        print("=" * 70)
        print(f"  Cases       : {report.total}  (ran {report.ran}, skipped {report.skipped})")
        print(f"  Passed      : {report.passed}  ({report.pass_rate:.0%})")
        print(f"  Failed      : {report.failed}")
        print(f"  Errors      : {report.errored}")
        print(f"  Avg Ground  : {report.avg_grounding:.2%}")
        print("=" * 70)
        for r in report.results:
            status = "PASS" if r.passed else ("ERR " if r.error and not r.checks else "FAIL")
            q = (r.query[:44] + "...") if len(r.query) > 47 else r.query
            print(f"  {status}  {r.category:<10} {r.case_id:<28} {q}")
            for c in r.failed_checks:
                print(f"        x {c['name']}: {c.get('detail') or ''}")
            if r.error and not r.checks:
                print(f"        ! {r.error}")
        for reason in report.skipped_reasons:
            print(f"  SKIP  {reason}")
        print()
