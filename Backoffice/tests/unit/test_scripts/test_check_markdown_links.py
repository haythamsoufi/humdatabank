"""Unit tests for scripts/ci/check_markdown_links.py (pure; filesystem only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "ci"))

import check_markdown_links as checker  # noqa: E402


def _write(root: Path, rel: str, text: str = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _broken(root: Path, rel: str, allowlist=()):
    return checker.check_file(root / rel, root, list(allowlist))


def test_existing_and_missing_relative_links(tmp_path):
    _write(tmp_path, "docs/a.md", "[ok](b.md) [bad](missing.md) ![img](img/p.png)")
    _write(tmp_path, "docs/b.md")
    broken = _broken(tmp_path, "docs/a.md")
    assert {b.target for b in broken} == {"missing.md", "img/p.png"}


def test_external_anchor_and_mailto_are_ignored(tmp_path):
    _write(tmp_path, "a.md", "[x](https://example.org/nope) [y](#section) [z](mailto:a@b.c) [t](tel:+1)")
    assert _broken(tmp_path, "a.md") == []


def test_fragment_and_query_are_stripped(tmp_path):
    _write(tmp_path, "a.md", "[x](b.md#heading) [y](b.md?plain=1)")
    _write(tmp_path, "b.md")
    assert _broken(tmp_path, "a.md") == []


def test_root_relative_links_resolve_from_repo_root(tmp_path):
    _write(tmp_path, "docs/a.md", "[x](/Backoffice/app/x.py) [y](/nope.py)")
    _write(tmp_path, "Backoffice/app/x.py")
    assert [b.target for b in _broken(tmp_path, "docs/a.md")] == ["/nope.py"]


def test_code_fences_and_inline_code_never_produce_false_positives(tmp_path):
    text = "```md\n[fake](nope.md)\n```\n\nUse `[inline](nope2.md)` here.\n\n~~~\n[tilde](nope3.md)\n~~~\n\n[real](nope4.md)\n"
    _write(tmp_path, "a.md", text)
    assert [b.target for b in _broken(tmp_path, "a.md")] == ["nope4.md"]


def test_reference_definitions_and_titles_and_angle_brackets(tmp_path):
    _write(tmp_path, "a.md", '[ref]: gone.md\n[x](<with space.md>)\n[y](ok.md "Title")\n')
    _write(tmp_path, "ok.md")
    _write(tmp_path, "with space.md")
    assert [b.target for b in _broken(tmp_path, "a.md")] == ["gone.md"]


def test_percent_encoded_paths(tmp_path):
    _write(tmp_path, "a.md", "[x](my%20file.md)")
    _write(tmp_path, "my file.md")
    assert _broken(tmp_path, "a.md") == []


def test_allowlist_suppresses_matching_links_only(tmp_path):
    _write(tmp_path, "docs/a.md", "[g](generated.csv) [b](typo.md)")
    allow = [("docs/*.md", "generated.csv")]
    assert [b.target for b in _broken(tmp_path, "docs/a.md", allow)] == ["typo.md"]


def test_load_allowlist_parses_entries_and_rejects_bad_lines(tmp_path):
    good = tmp_path / "allow.txt"
    good.write_text("# comment\n\ndocs/*.md :: gen.csv  # why\n", encoding="utf-8")
    assert checker.load_allowlist(good) == [("docs/*.md", "gen.csv")]
    bad = tmp_path / "bad.txt"
    bad.write_text("no separator here\n", encoding="utf-8")
    try:
        checker.load_allowlist(bad)
    except SystemExit:
        pass
    else:  # pragma: no cover
        raise AssertionError("bad allowlist entry must be rejected")


def test_main_exit_codes_on_a_temp_repo(tmp_path, monkeypatch):
    _write(tmp_path, "good.md", "[x](other.md)")
    _write(tmp_path, "other.md")
    monkeypatch.setattr(checker, "ALLOWLIST_PATH", tmp_path / "none.txt")
    assert checker.main(["--root", str(tmp_path), "--files", "good.md"]) == 0
    _write(tmp_path, "bad.md", "[x](missing.md)")
    assert checker.main(["--root", str(tmp_path), "--files", "bad.md"]) == 1
