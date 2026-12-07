"""Unit tests for scripts/ci/check_pip_audit.py (pure; no network, no database)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "ci"))

import check_pip_audit as gate  # noqa: E402


def _report(*vulns):
    return {"dependencies": [{"name": "pkg", "version": "1.0", "vulns": list(vulns)}]}


def test_fixable_vulnerability_blocks():
    blocking, _ = gate.evaluate(_report({"id": "PYSEC-1", "aliases": ["CVE-1"], "fix_versions": ["1.1"]}), set())
    assert len(blocking) == 1 and "PYSEC-1" in blocking[0]


def test_unfixable_vulnerability_is_informational():
    blocking, info = gate.evaluate(_report({"id": "PYSEC-2", "aliases": [], "fix_versions": []}), set())
    assert blocking == [] and info and "no-fix" in info[0]


def test_ignore_matches_id_or_alias_case_insensitively():
    vuln = {"id": "PYSEC-3", "aliases": ["cve-3"], "fix_versions": ["2.0"]}
    assert gate.evaluate(_report(vuln), {"CVE-3"})[0] == []
    assert gate.evaluate(_report(vuln), {"PYSEC-3"})[0] == []


def test_ignore_file_parsing(tmp_path):
    ignore = tmp_path / "ignore.txt"
    ignore.write_text("# comment\nCVE-1  # reason\n\nGHSA-x\n", encoding="utf-8")
    assert gate.load_ignored(ignore) == {"CVE-1", "GHSA-X"}
    assert gate.load_ignored(tmp_path / "missing.txt") == set()


def test_main_exit_codes(tmp_path):
    clean = tmp_path / "clean.json"
    clean.write_text(json.dumps(_report()), encoding="utf-8")
    dirty = tmp_path / "dirty.json"
    dirty.write_text(json.dumps(_report({"id": "X", "fix_versions": ["9"]})), encoding="utf-8")
    assert gate.main([str(clean)]) == 0
    assert gate.main([str(dirty)]) == 1
    assert gate.main([str(tmp_path / "nope.json")]) == 2
