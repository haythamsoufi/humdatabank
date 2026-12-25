"""Unit tests for scripts/i18n/translation_coverage.py and the content gate in
scripts/ci/check_translations_current.py (pure polib objects; no database, no pybabel, no network)."""

import sys
from pathlib import Path

import polib
import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS / "ci"))
sys.path.insert(0, str(SCRIPTS / "i18n"))

import check_translations_current as gate  # noqa: E402
import translation_coverage as cov  # noqa: E402


def entry(msgid, msgstr="", flags=None, plural=None, plural_forms=None, obsolete=False, msgctxt=None):
    e = polib.POEntry(msgid=msgid, msgstr=msgstr, flags=list(flags or []), obsolete=obsolete, msgctxt=msgctxt)
    if plural is not None:
        e.msgid_plural = plural
        e.msgstr_plural = dict(plural_forms or {})
    return e


def pofile(*entries):
    po = polib.POFile()
    for e in entries:
        po.append(e)
    return po


# ----------------------------------------------------------------- coverage
def test_entry_is_translated_rules():
    assert cov.entry_is_translated(entry("a", "b"))
    assert not cov.entry_is_translated(entry("a", ""))
    assert not cov.entry_is_translated(entry("a", "  "))
    assert not cov.entry_is_translated(entry("a", "b", flags=["fuzzy"]))
    assert cov.entry_is_translated(entry("a", plural="as", plural_forms={0: "x", 1: "y"}))
    assert not cov.entry_is_translated(entry("a", plural="as", plural_forms={0: "x", 1: ""}))


def test_po_stats_counts_exclude_obsolete_and_fuzzy():
    po = pofile(
        entry("one", "uno"),
        entry("two", ""),
        entry("three", "tres", flags=["fuzzy"]),
        entry("old", "viejo", obsolete=True),
    )
    stats = cov.po_stats(po)
    assert stats["total"] == 3
    assert stats["translated"] == 1
    assert stats["fuzzy"] == 1
    assert stats["untranslated"] == 1
    assert stats["obsolete"] == 1
    assert stats["percent"] == pytest.approx(33.3, abs=0.1)


def test_collect_reads_locale_dirs_and_marks_source(tmp_path):
    for locale, text in (("en", "hello"), ("fr", "bonjour"), ("xx", "")):
        d = tmp_path / locale / "LC_MESSAGES"
        d.mkdir(parents=True)
        pofile(entry("hello", text)).save(str(d / "messages.po"))
    (tmp_path / "messages.pot").write_text("", encoding="utf-8")
    report = cov.collect(tmp_path)
    assert set(report) == {"en", "fr", "xx"}
    assert report["en"]["source"] is True and report["fr"]["source"] is False
    assert report["fr"]["percent"] == 100.0 and report["xx"]["percent"] == 0.0
    assert cov.below_threshold(report, 60) == ["xx"], "the source locale is never reported as low coverage"
    assert "xx" in cov.format_table(report) and cov.format_table(report, markdown=True).startswith("| locale")


# ----------------------------------------------------------------- placeholders
def test_placeholders_ignore_escaped_percent_and_plain_percent():
    assert gate.placeholders("50%% done") == {}
    assert gate.placeholders("100% sure") == {}
    assert gate.placeholders("%(n)s items, %s, %d") == {"%(n)s": 1, "%s": 1, "%d": 1}
    assert gate.placeholders("{name} and {} but not json", brace=True) == {"{name}": 1, "{}": 1}


def test_placeholder_mismatch_detected():
    ok = entry("Hello %(name)s", "Bonjour %(name)s", flags=["python-format"])
    assert gate.validate_entry(ok) == []
    renamed = entry("Hello %(name)s", "Bonjour %(nom)s", flags=["python-format"])
    assert "placeholder mismatch" in gate.validate_entry(renamed)[0]
    dropped = entry("Hello %(name)s", "Bonjour", flags=["python-format"])
    assert "placeholder mismatch" in gate.validate_entry(dropped)[0]
    untranslated = entry("Hello %(name)s", "", flags=["python-format"])
    assert gate.validate_entry(untranslated) == []


def test_brace_placeholders_only_checked_for_brace_format_flag():
    bad = entry("Page {page}", "Pagina {pagina}", flags=["python-brace-format"])
    assert "placeholder mismatch" in gate.validate_entry(bad)[0]
    not_flagged = entry("Use {braces} like this", "Utilisez {accolades}")
    assert gate.validate_entry(not_flagged) == []


def test_plural_forms_may_drop_but_not_invent_placeholders():
    drop_ok = entry(
        "%(num)d item", plural="%(num)d items", flags=["python-format"],
        plural_forms={0: "один элемент", 1: "%(num)d элемента"},
    )
    assert gate.validate_entry(drop_ok) == []
    invented = entry(
        "%(num)d item", plural="%(num)d items", flags=["python-format"],
        plural_forms={0: "%(num)d x", 1: "%(count)d x"},
    )
    assert gate.validate_entry(invented)


# ----------------------------------------------------------------- markup
def test_markup_must_be_preserved_and_not_extended():
    ok = entry("Click <strong>here</strong>", "Cliquez <strong>ici</strong>")
    assert gate.validate_entry(ok) == []
    missing = entry("Click <strong>here</strong>", "Cliquez ici")
    assert "markup mismatch" in gate.validate_entry(missing)[0]
    extra = entry("Click here", "Cliquez <b>ici</b>")
    assert "markup mismatch" in gate.validate_entry(extra)[0]


@pytest.mark.parametrize(
    "msgstr",
    [
        "Hi <script>alert(1)</script>",
        "Hi <a href=\"javascript:alert(1)\">x</a>",
        "Hi <img src=x onerror=alert(1)>",
        "Hi <iframe src=x></iframe>",
    ],
)
def test_unsafe_markup_in_msgstr_fails(msgstr):
    problems = gate.validate_entry(entry("Hi", msgstr))
    assert problems and any("unsafe" in p or "markup mismatch" in p for p in problems)
    assert gate.unsafe_markup(msgstr)


def test_onclick_text_outside_a_tag_is_not_flagged_and_msgid_literal_is_allowed():
    assert gate.unsafe_markup("Set onsite=yes in the file") is None
    descriptive = entry("javascript: or vbscript: URL pattern", "JavaScript : ou VBSCRIPT : motif d'URL")
    assert gate.validate_entry(descriptive) == []


# ----------------------------------------------------------------- baseline + coverage gate
def test_validate_po_respects_baseline_and_caps_output():
    bad = [entry(f"Hello %(n{i})s", "Bonjour", flags=["python-format"]) for i in range(12)]
    po = pofile(*bad, entry("fine", "bien"))
    assert len(gate.find_problems(po, "fr")) == 12
    capped = gate.validate_po(po, "fr")
    assert len(capped) == gate.MAX_REPORTED_PER_LOCALE + 1 and "more entries" in capped[-1]
    baseline = {gate.entry_key("fr", e) for e in bad}
    assert gate.validate_po(po, "fr", baseline) == []
    assert gate.validate_po(po, "es", baseline), "baseline keys are per locale"


def test_load_baseline_ignores_comments(tmp_path):
    path = tmp_path / "baseline.txt"
    path.write_text("# comment\n\nfr:abc123abc123  # placeholder mismatch: 'x'\n", encoding="utf-8")
    assert gate.load_baseline(path) == {"fr:abc123abc123"}
    assert gate.load_baseline(tmp_path / "missing.txt") == set()


def test_coverage_messages_skip_source_locale_and_honour_threshold():
    report = {
        "en": {"source": True, "percent": 100.0, "translated": 10, "total": 10},
        "hi": {"source": False, "percent": 14.0, "translated": 14, "total": 100},
        "ar": {"source": False, "percent": 70.0, "translated": 70, "total": 100},
    }
    lines = gate.coverage_messages(report, 60)
    assert len(lines) == 1 and lines[0].startswith("hi:")
    assert gate.coverage_messages(report, 10) == []


def test_coverage_is_warning_only_unless_enforced(monkeypatch):
    monkeypatch.setattr(gate, "errors", [])
    monkeypatch.setenv("TRANSLATION_MIN_COVERAGE", "101")
    monkeypatch.delenv("TRANSLATION_COVERAGE_ENFORCE", raising=False)
    warnings = gate.check_coverage()
    assert warnings and gate.errors == []
    monkeypatch.setenv("TRANSLATION_COVERAGE_ENFORCE", "1")
    gate.check_coverage()
    assert gate.errors and gate.errors[0].startswith("coverage:")


def test_committed_catalogs_pass_the_content_gate():
    """The real .po files: no content problem beyond the tracked baseline."""
    baseline = gate.load_baseline()
    for po_file in sorted(gate.TRANSLATIONS_DIR.rglob("messages.po")):
        locale = po_file.parent.parent.name
        po = polib.pofile(str(po_file))
        assert gate.validate_po(po, locale, baseline) == [], locale


def test_extract_keywords_include_email_gettext_alias():
    """Email builders call flask_babel.gettext as _g; extraction must see those literals."""
    import extract_update_translations as extract
    from app.services.translation.catalog_source import EXTRACT_KEYWORDS as source_keywords

    assert "_g" in extract.KEYWORDS
    assert "_g" in gate.EXTRACT_KEYWORDS
    assert "_g" in source_keywords
    assert list(extract.KEYWORDS) == list(gate.EXTRACT_KEYWORDS)
    assert tuple(extract.KEYWORDS) == tuple(source_keywords)
