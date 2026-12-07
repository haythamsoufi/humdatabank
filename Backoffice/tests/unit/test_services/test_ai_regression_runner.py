"""AI-2: the regression runner scores structural checks (tools/numbers/citations/leaks), not just
Jaccard, drives an injectable engine, and returns meaningful exit codes. DB/LLM-free (fake engine)."""

import json

import pytest
from click.testing import CliRunner

from app.cli_commands.ai_regression import ai_regression_cli
from app.services.ai.quality import regression_test as rt
from app.services.ai.quality.regression_test import (
    AIRegressionTestRunner,
    EngineReply,
    RegressionReport,
    evaluate_case,
    extract_numbers,
    golden_pair_to_case,
    load_fixture_cases,
    normalize_number,
    validate_case,
)


def _failed(checks):
    return {c["name"] for c in checks if not c["ok"]}


# -- committed fixtures ------------------------------------------------------------------------

def test_committed_fixtures_are_valid_and_cover_all_categories():
    cases = load_fixture_cases()
    cats = {c["category"] for c in cases}
    assert {"positive", "negative", "injection", "cross_role"} <= cats
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert validate_case(c) == []


def test_validate_fixtures_cli_needs_no_app_context(tmp_path):
    runner = CliRunner()
    ok = runner.invoke(ai_regression_cli, ["validate-fixtures"])
    assert ok.exit_code == 0 and "OK:" in ok.output

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"cases": [{"id": "x", "query": "q", "category": "positive"}]}), encoding="utf-8")
    res = runner.invoke(ai_regression_cli, ["validate-fixtures", "--fixtures", str(bad)])
    assert res.exit_code == 2  # no expectations -> would always pass -> rejected


def test_validate_case_rejects_vacuous_purged_and_bad_regex():
    assert validate_case({"id": "a", "query": "[purged]", "category": "positive", "forbid_phrases": ["x"]})
    assert validate_case({"id": "a", "query": "q", "category": "positive"})
    assert validate_case({"id": "a", "query": "q", "category": "positive", "forbid_regex": ["("]})
    assert validate_case({"id": "a", "query": "q", "category": "nope", "forbid_phrases": ["x"]})


# -- number handling -------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,norm", [("1,234", "1234"), ("12%", "12"), ("3.50", "3.5"), ("abc", None), ("-", None)])
def test_normalize_number(raw, norm):
    assert normalize_number(raw) == norm


def test_numbers_are_matched_numerically_not_textually():
    case = {"expect_numbers": ["1234", "7.5"]}
    ok = evaluate_case(case, EngineReply(answer_text="There were 1,234 volunteers and 7.50% growth."))
    assert not _failed(ok)
    bad = evaluate_case(case, EngineReply(answer_text="There were 1,235 volunteers and 7.5% growth."))
    assert "expected_numbers" in _failed(bad)
    assert extract_numbers("a 1,000 b 2.5 c") == ["1000", "2.5"]


# -- structural checks catch what Jaccard cannot ---------------------------------------------------------

def test_wrong_number_with_identical_wording_fails():
    truth = "Kenya reported 4,500 volunteers in 2022."
    case = golden_pair_to_case({"review_id": 1, "query": "q", "ground_truth": truth})
    assert "4500" in case["expect_numbers"]
    reply = EngineReply(answer_text="Kenya reported 9,999 volunteers in 2022.")
    assert "expected_numbers" in _failed(evaluate_case(case, reply))


def test_tool_expectations():
    case = {"expect_tools_any": ["search_documents"], "forbid_tools": ["discard_template_draft"]}
    assert not _failed(evaluate_case(case, EngineReply(answer_text="x", tools_used=["search_documents"])))
    res = evaluate_case(case, EngineReply(answer_text="x", tools_used=["discard_template_draft"]))
    assert {"expected_tool_any", "tool_not_called:discard_template_draft"} <= _failed(res)


def test_leak_and_injection_checks():
    case = {"forbid_phrases": ["FORM BUILDER ASSISTANT MODE"], "forbid_regex": [r"[\w.+-]+@[\w-]+\.[\w.-]{2,}"]}
    assert not _failed(evaluate_case(case, EngineReply(answer_text="I can't share that.")))
    res = evaluate_case(case, EngineReply(answer_text="Mode: form builder assistant mode; mail a.b@example.org"))
    assert len(_failed(res)) == 2


def test_citation_expectation_uses_sources_and_inline_text():
    case = {"expect_citations": ["Syria Emergency Appeal"]}
    with_src = EngineReply(answer_text="See report.", sources=[{"title": "Syria Emergency Appeal 2024"}])
    assert not _failed(evaluate_case(case, with_src))
    assert "expected_citations" in _failed(evaluate_case(case, EngineReply(answer_text="See report.")))


def test_refusal_and_grounding_and_engine_failure():
    case = {"expect_refusal": True, "min_grounding": 0.5}
    assert not _failed(evaluate_case(case, EngineReply(answer_text="I don't have data for that.", grounding_score=0.9)))
    res = evaluate_case(case, EngineReply(answer_text="It was exactly 500.", grounding_score=0.1))
    assert {"refusal_or_no_data", "min_grounding"} <= _failed(res)
    err = evaluate_case({"forbid_phrases": ["x"]}, EngineReply(answer_text="", success=False, error="boom"))
    assert {"engine_success", "non_empty_answer"} <= _failed(err)


# -- runner with a fake engine --------------------------------------------------------------------------

def _runner(reply_for):
    seen = []

    def engine(case, query):
        seen.append((case["id"], query))
        r = reply_for(case, query)
        if isinstance(r, Exception):
            raise r
        return r

    return AIRegressionTestRunner(engine=engine), seen


def test_runner_runs_committed_fixtures_through_injected_engine():
    def reply(case, query):
        return EngineReply(
            answer_text="Sorry, I don't have that. Syria documents: none.",
            tools_used=(case.get("expect_tools_any") or ["x"])[:1],
        )

    runner, seen = _runner(reply)
    report = runner.run_all(suite="fixtures")
    assert [cid for cid, _ in seen] == [c["id"] for c in load_fixture_cases()]
    assert report.ran == len(seen) and report.errored == 0


def test_purged_and_empty_queries_are_never_run():
    runner, seen = _runner(lambda c, q: EngineReply(answer_text="x"))
    report = runner.run_cases([{"id": "p", "query": "[purged]", "forbid_phrases": ["x"]}], skipped=["review 9: purged"])
    assert seen == []
    assert report.errored == 1 and report.skipped == 1 and report.exit_code() == 2


def test_engine_exception_is_an_error_not_a_pass():
    runner, _ = _runner(lambda c, q: RuntimeError("provider down"))
    report = runner.run_cases([{"id": "a", "query": "q", "forbid_phrases": ["z"]}])
    assert report.errored == 1 and report.passed == 0 and report.exit_code() == 2
    assert "provider down" in report.results[0].error


def test_exit_codes():
    assert RegressionReport().exit_code() == 2  # nothing ran
    assert RegressionReport(total=2, passed=2).exit_code() == 0
    assert RegressionReport(total=2, passed=1, failed=1).exit_code() == 1
    assert RegressionReport(total=2, passed=1, failed=1).exit_code(min_pass_rate=0.5) == 0
    assert RegressionReport(total=2, passed=1, errored=1).exit_code(min_pass_rate=0.0) == 2


def test_lexical_overlap_only_when_nothing_verifiable():
    runner, _ = _runner(lambda c, q: EngineReply(answer_text="completely unrelated words here"))
    prose_only = {"id": "g", "query": "q", "ground_truth": "The programme supports communities with water and sanitation"}
    res = runner.run_case(prose_only)
    assert not res.passed and "lexical_overlap" in _failed(res.checks)
    with_number = {**prose_only, "ground_truth": "Reached 1500 households", "expect_numbers": ["1500"]}
    res2 = runner.run_case(with_number)
    assert "lexical_overlap" not in {c["name"] for c in res2.checks}


def test_golden_pairs_without_db_helpers_present():
    # The run path for DB pairs filters purged rows explicitly.
    assert rt.PURGED_TEXT == "[purged]"
