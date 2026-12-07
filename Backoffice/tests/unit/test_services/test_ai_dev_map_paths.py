"""AI-23: the AI dev map must reference real files/functions, and the shared system prompts
must live in ``policies/prompt_policy.py`` (not be duplicated in helpers/executor/routes)."""

import re
from pathlib import Path

import pytest

BACKOFFICE = Path(__file__).resolve().parents[3]
DEV_MAP = BACKOFFICE / "docs" / "runbooks" / "ai" / "ai-agent-development-map.md"
APP = BACKOFFICE / "app"


def _text():
    return DEV_MAP.read_text(encoding="utf-8")


def _resolve(ref: str) -> Path:
    ref = ref.strip().rstrip("/")
    for base in (BACKOFFICE, APP, APP / "services" / "ai"):
        if (base / ref).exists():
            return base / ref
    return BACKOFFICE / ref


def test_every_backticked_path_in_dev_map_exists():
    refs = set(re.findall(r"`((?:app|scripts|tests|docs|routes|services)/[A-Za-z0-9_./\-]+)`", _text()))
    assert refs, "dev map should reference source paths"
    missing = sorted(r for r in refs if "*" not in r and not _resolve(r).exists())
    assert not missing, f"dev map references paths that do not exist: {missing}"


def test_every_function_named_in_dev_map_table_exists():
    rows = [ln for ln in _text().splitlines() if ln.startswith("|") and "`" in ln]
    checked = 0
    problems = []
    for ln in rows:
        cells = [c.strip() for c in ln.strip("|").split("|")]
        paths = [c.strip("`") for c in re.findall(r"`([A-Za-z0-9_./\-]+\.py)`", cells[0])]
        if not paths:
            continue
        src_path = _resolve(paths[0])
        if not src_path.exists():
            continue
        src = src_path.read_text(encoding="utf-8")
        for name in re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)\(\)`", " ".join(cells[1:])):
            checked += 1
            if not re.search(rf"\b(?:def|class)\s+{re.escape(name)}\b", src):
                problems.append(f"{paths[0]}: {name}")
    assert checked > 0
    assert not problems, f"dev map names functions that are not defined: {problems}"


def test_dev_map_does_not_use_the_old_nonexistent_layout():
    text = _text()
    for stale in ("app/services/ai/agent_executor.py", "app/services/ai/ai_agent.py"):
        assert stale not in text


@pytest.mark.parametrize(
    "relpath,forbidden",
    [
        ("app/services/ai/chat/helpers.py", "Core workflow rules (CRITICAL)"),
        ("app/services/ai/agent/executor.py", "Use the following format EXACTLY"),
        ("app/routes/ai_ws.py", "__QA__"),
    ],
)
def test_prompt_text_lives_only_in_prompt_policy(relpath, forbidden):
    policy = (APP / "services" / "ai" / "policies" / "prompt_policy.py").read_text(encoding="utf-8")
    if forbidden == "__QA__":
        from app.services.ai.policies import prompt_policy as pp

        forbidden = pp.build_document_qa_system_prompt().strip().splitlines()[0][:50]
    assert forbidden in policy, "the prompt text must exist in prompt_policy"
    assert forbidden not in (BACKOFFICE / relpath).read_text(encoding="utf-8")


def test_shared_builders_exist_in_prompt_policy():
    from app.services.ai.policies import prompt_policy as pp

    for name in (
        "build_agent_system_prompt",
        "build_react_system_prompt",
        "build_chat_system_prompt",
        "build_lightweight_chat_system_prompt",
        "build_document_qa_system_prompt",
        "build_document_qa_user_prompt",
        "build_title_system_prompt",
        "build_title_user_prompt",
    ):
        assert callable(getattr(pp, name)), name


def test_platform_ui_rule_is_shared_between_agent_and_react_prompts():
    from app.services.ai.policies import prompt_policy as pp

    rule = pp.PLATFORM_UI_MEANING_RULE
    assert rule.strip()
    react = pp.build_react_system_prompt(org_name="Org", tools_description="- t", user_context={"role": "admin"}, language="en")
    assert rule in react


def test_document_qa_prompt_marks_sources_untrusted_and_includes_inputs():
    from app.services.ai.policies import prompt_policy as pp

    system = pp.build_document_qa_system_prompt()
    assert "untrusted" in system.lower()
    user = pp.build_document_qa_user_prompt("What is X?", "[1] excerpt text")
    assert "What is X?" in user and "excerpt text" in user
    assert pp.build_title_system_prompt().strip()
    assert "hello" in pp.build_title_user_prompt("hello", "world")


def test_routes_use_clamped_limits_not_raw_int_parsing():  # BE-8
    src = (APP / "routes" / "ai.py").read_text(encoding="utf-8")
    assert src.count("parse_limit(request.args") >= 2
    assert 'int(request.args.get("limit", 50' not in src
    assert 'int(request.args.get("limit", 200' not in src
