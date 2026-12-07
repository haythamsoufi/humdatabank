"""The inline-JS diff guard must survive a non-ASCII git diff on Windows (F44)."""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "ci" / "check_no_inline_js_in_diff.py"
_spec = importlib.util.spec_from_file_location("check_no_inline_js_in_diff", _PATH)
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def test_git_text_replaces_bytes_that_are_not_utf8(monkeypatch):
    monkeypatch.setattr(guard.subprocess, "check_output", lambda args: b"+\tlabel \xff\n")
    assert guard.git_text(["git", "diff"]) == "+\tlabel \ufffd\n"
