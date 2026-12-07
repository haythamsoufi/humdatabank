"""SEC-9 / API-6: ``enforce_csrf_json()`` returns an error response - it never raises.

A route that calls it and drops the result performs no CSRF check at all. This static scan
walks every module under ``app/routes`` (which includes all ``api_bp`` route modules) and fails
when the call's result is discarded or assigned to a name that is never read.
"""
import ast
from pathlib import Path

import pytest

ROUTES_DIR = Path(__file__).resolve().parents[3] / "app" / "routes"
TARGET = "enforce_csrf_json"


def _is_target_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == TARGET) or (
        isinstance(func, ast.Attribute) and func.attr == TARGET
    )


def find_unchecked_calls(source: str, filename: str = "<src>") -> list:
    """Return ``"file:line: reason"`` for each call whose result is not used."""
    tree = ast.parse(source, filename=filename)
    problems = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        loads = {n.id for n in ast.walk(func) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        for node in ast.walk(func):
            if isinstance(node, ast.Expr) and _is_target_call(node.value):
                problems.append(f"{filename}:{node.lineno}: result of {TARGET}() discarded")
            elif isinstance(node, ast.Assign) and _is_target_call(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in loads:
                        problems.append(f"{filename}:{node.lineno}: '{target.id}' assigned from {TARGET}() but never read")
    return problems


def _route_modules():
    return sorted(p for p in ROUTES_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def test_routes_directory_found():
    assert ROUTES_DIR.is_dir() and _route_modules()


def test_no_route_discards_enforce_csrf_json_result():
    problems = []
    for path in _route_modules():
        text = path.read_text(encoding="utf-8")
        if TARGET not in text:
            continue
        problems.extend(find_unchecked_calls(text, str(path.relative_to(ROUTES_DIR))))
    assert not problems, "enforce_csrf_json() result ignored (no CSRF protection):\n" + "\n".join(problems)


def test_answer_validation_question_returns_csrf_error():
    path = ROUTES_DIR / "api" / "validation_questions.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    func = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "answer_validation_question"
    )
    assert any(_is_target_call(n) for n in ast.walk(func)), "route must call enforce_csrf_json()"
    returns_it = any(
        isinstance(n, ast.Return) and isinstance(n.value, ast.Name) for n in ast.walk(func)
    ) and not find_unchecked_calls(ast.unparse(func))
    assert returns_it


# ---- the scanner itself must catch the bug it guards against --------------------------

BAD_BARE = """
def view():
    enforce_csrf_json()
    return 1
"""
BAD_ATTR = """
def view():
    mod.enforce_csrf_json()
    return 1
"""
BAD_UNREAD = """
def view():
    err = enforce_csrf_json()
    return 1
"""
GOOD = """
def view():
    err = enforce_csrf_json()
    if err:
        return err
    return 1
"""
GOOD_INLINE = """
def view():
    if (err := enforce_csrf_json()):
        return err
"""


@pytest.mark.parametrize("src", [BAD_BARE, BAD_ATTR, BAD_UNREAD])
def test_scanner_flags_ignored_result(src):
    assert find_unchecked_calls(src)


@pytest.mark.parametrize("src", [GOOD, GOOD_INLINE])
def test_scanner_accepts_checked_result(src):
    assert find_unchecked_calls(src) == []
