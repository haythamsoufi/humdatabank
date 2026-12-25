#!/usr/bin/env python3
"""
Blocking CI gate (.github/workflows/backoffice-ci.yml): the translations catalog
is current and all .po files compile cleanly.

Why this checks files even though translation values live in the database:
``translation_string`` owns msgstr text, but the set of msgids still comes from
``pybabel extract`` into translations/messages.pot, and Flask-Babel still serves
requests from compiled .mo files. The database only learns about a new msgid
after extraction writes it into the .po files and the catalog is imported, so
no database check can notice a new _() call that was never extracted.

Two checks:

1. Staleness — extracts a fresh messages.pot from the source code (without
   touching the committed file) and compares msgids.  Fails if any msgid is
   present in the source but absent from the committed catalog, which means
   a developer added a new _() call without running
   scripts/i18n/extract_update_translations.py.

2. Compile — loads every locale .po file via polib.  Fails if any file raises
   a parse error, which would cause gettext to silently fall back to msgids at
   runtime.

3. Content — for every translated entry in every locale:
     * placeholders must match between msgid and msgstr (``%(name)s``, ``%s``/``%d``,
       ``{name}``/``{}`` for python-brace-format entries); a mismatch raises KeyError/TypeError
       or prints raw placeholders at render time;
     * HTML tags present in the msgid must be present in the msgstr, and the msgstr may not add
       tags the msgid does not have (translated text is trusted markup app-wide: Jinja newstyle
       gettext does ``Markup(msgstr) % args``);
     * a msgstr may never contain ``<script``/``<iframe``/``<object``/``<embed``, ``javascript:``
       or an ``on<event>=`` attribute inside a tag.

4. Coverage (warning only) — reports locales below ``TRANSLATION_MIN_COVERAGE`` percent
   (default 60, English excluded). Set ``TRANSLATION_COVERAGE_ENFORCE=1`` to make it fail.

Exit code 0 → all checks pass.
Exit code 1 → at least one check failed (details printed to stderr).

Environment:
    TRANSLATION_MIN_COVERAGE     minimum percent translated per target locale (default 60)
    TRANSLATION_COVERAGE_ENFORCE 1/true/yes → coverage below the minimum fails the run

Usage (from Backoffice/):
    python scripts/ci/check_translations_current.py
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

CURRENT_DIR = Path(__file__).resolve().parent
BACKOFFICE_DIR = CURRENT_DIR.parent.parent
I18N_SCRIPTS_DIR = BACKOFFICE_DIR / "scripts" / "i18n"
DEFAULT_MIN_COVERAGE = 60.0
CONTENT_BASELINE = Path(__file__).resolve().parent / "translation_content_baseline.txt"
BABEL_CFG = BACKOFFICE_DIR / "config" / "babel.cfg"
TRANSLATIONS_DIR = BACKOFFICE_DIR / "translations"
COMMITTED_POT = TRANSLATIONS_DIR / "messages.pot"

if str(I18N_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(I18N_SCRIPTS_DIR))
from extract_update_translations import KEYWORDS as EXTRACT_KEYWORDS  # noqa: E402

errors: list[str] = []
baselined: dict[str, int] = {}


# ── Check 1: staleness ────────────────────────────────────────────────────────

def _extract_msgids_from_pot(pot_path: Path) -> set[str]:
    try:
        import polib  # type: ignore
        po = polib.pofile(str(pot_path))
        return {e.msgid for e in po if e.msgid and not getattr(e, "obsolete", False)}
    except Exception as exc:
        print(f"[translations-check] Warning: could not parse {pot_path}: {exc}", file=sys.stderr)
        return set()


def check_staleness() -> None:
    if not BABEL_CFG.exists():
        print(
            "[translations-check] babel.cfg not found — skipping staleness check",
            file=sys.stderr,
        )
        return
    if not COMMITTED_POT.exists():
        errors.append(
            "translations/messages.pot does not exist. "
            "Run: py scripts/i18n/extract_update_translations.py"
        )
        return

    with tempfile.NamedTemporaryFile(suffix=".pot", delete=False) as tmp:
        tmp_pot = Path(tmp.name)

    try:
        extract_cmd = [
            sys.executable,
            "-m",
            "babel.messages.frontend",
            "extract",
            "-F",
            str(BABEL_CFG),
            "-o",
            str(tmp_pot),
            "--sort-output",
        ]
        for keyword in EXTRACT_KEYWORDS:
            extract_cmd.extend(["-k", keyword])
        extract_cmd.append(".")
        result = subprocess.run(
            extract_cmd,
            cwd=str(BACKOFFICE_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            errors.append(
                "pybabel extract failed — fix template/syntax errors before checking staleness:\n"
                f"{result.stderr or result.stdout or '(no output)'}"
            )
            return

        fresh_ids = _extract_msgids_from_pot(tmp_pot)
        committed_ids = _extract_msgids_from_pot(COMMITTED_POT)

        new_ids = fresh_ids - committed_ids
        if new_ids:
            sample = sorted(new_ids)[:10]
            more = len(new_ids) - len(sample)
            msg = (
                f"{len(new_ids)} translatable string(s) are in the source code but "
                f"missing from translations/messages.pot.\n"
                f"  Run: py scripts/i18n/extract_update_translations.py\n"
                f"  Translating them in the admin grid does not fix this: the catalog "
                f"has to list the msgid before the database can hold a value for it.\n"
                f"  New strings (first {len(sample)}):\n"
            )
            for s in sample:
                msg += f"    • {s!r}\n"
            if more > 0:
                msg += f"    … and {more} more"
            errors.append(msg.rstrip())
    finally:
        try:
            tmp_pot.unlink()
        except OSError:
            pass


# ── Check 2: compile ──────────────────────────────────────────────────────────

def check_compile() -> None:
    try:
        import polib  # type: ignore
    except ImportError:
        errors.append(
            "polib is not installed. Run: pip install polib\n"
            "(Also check that requirements.txt includes polib.)"
        )
        return

    baseline = load_baseline()
    for po_file in sorted(TRANSLATIONS_DIR.rglob("messages.po")):
        tmp_mo = None
        try:
            po = polib.pofile(str(po_file))
            # Exercise the .mo serialization path — polib expects a filesystem path here.
            with tempfile.NamedTemporaryFile(suffix=".mo", delete=False) as tmp:
                tmp_mo = tmp.name
            po.save_as_mofile(tmp_mo)
        except Exception as exc:
            rel = po_file.relative_to(BACKOFFICE_DIR)
            errors.append(f"PO compile error in {rel}: {exc}")
            continue
        finally:
            if tmp_mo:
                try:
                    os.unlink(tmp_mo)
                except OSError:
                    pass
        locale = po_file.parent.parent.name
        problems = find_problems(po, locale)
        new = [p for p in problems if p[0] not in baseline]
        baselined[locale] = len(problems) - len(new)
        errors.extend(format_problems(new, locale))


# ── Check 3: content (placeholders, markup, unsafe text) ──────────────────────

_PCT_NAMED = r"%\([A-Za-z_][A-Za-z0-9_]*\)[#0\-+]*\d*(?:\.\d+)?[sdifrxXeEgGc]"
_PCT_BARE = r"%[#0\-+]*\d*(?:\.\d+)?[sdifrxXeEgGc]"
_PERCENT_RE = re.compile(f"{_PCT_NAMED}|{_PCT_BARE}")
_BRACE_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*(?:[.\[][^{}]*)?\}|\{\d*\}")
_TAG_RE = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9]*)\b[^<>]*>")
_UNSAFE_RES = (
    (re.compile(r"<\s*(?:script|iframe|object|embed)\b", re.IGNORECASE), "script/iframe/object/embed tag"),
    (re.compile(r"javascript\s*:", re.IGNORECASE), "javascript: URL"),
    (re.compile(r"<[^<>]*\son[a-z]+\s*=", re.IGNORECASE), "inline on<event>= handler"),
)
MAX_REPORTED_PER_LOCALE = 8


def placeholders(text: str, brace: bool = False) -> Counter:
    """Multiset of format placeholders in *text* (``%%`` is a literal percent, not a placeholder)."""
    stripped = (text or "").replace("%%", "")
    found = Counter(_PERCENT_RE.findall(stripped))
    if brace:
        found.update(_BRACE_RE.findall(text or ""))
    return found


def html_tags(text: str) -> Counter:
    """Multiset of ``(is_closing, tag_name)`` in *text*."""
    return Counter((m.group(1) == "/", m.group(2).lower()) for m in _TAG_RE.finditer(text or ""))


def unsafe_markup(text: str) -> str | None:
    """Description of the first unsafe construct in a translated string, or None."""
    for rx, label in _UNSAFE_RES:
        if rx.search(text or ""):
            return label
    return None


def _msgstr_forms(entry) -> list[tuple[str, str]]:
    """``[(source_msgid, msgstr), ...]`` for singular and plural entries (empty msgstr skipped)."""
    if entry.msgid_plural:
        return [
            (entry.msgid if int(idx) == 0 else entry.msgid_plural, text)
            for idx, text in sorted((entry.msgstr_plural or {}).items(), key=lambda kv: int(kv[0]))
            if (text or "").strip()
        ]
    return [(entry.msgid, entry.msgstr)] if (entry.msgstr or "").strip() else []


def validate_entry(entry) -> list[str]:
    """Problems in one translated entry (empty list when it is fine or untranslated)."""
    problems: list[str] = []
    flags = entry.flags or []
    use_percent = "python-format" in flags or "%(" in entry.msgid
    use_brace = "python-brace-format" in flags
    plural_union_ph = placeholders(entry.msgid, use_brace) + placeholders(entry.msgid_plural or "", use_brace)
    for source, msgstr in _msgstr_forms(entry):
        if use_percent or use_brace:
            want = placeholders(source, use_brace)
            have = placeholders(msgstr, use_brace)
            if not use_percent:
                have = Counter({k: v for k, v in have.items() if not k.startswith("%")})
                want = Counter({k: v for k, v in want.items() if not k.startswith("%")})
            if entry.msgid_plural:
                unknown = set(have) - set(plural_union_ph)
                bad = bool(unknown)
            else:
                bad = want != have
            if bad:
                problems.append(f"placeholder mismatch: msgid has {sorted(want)} but msgstr has {sorted(have)}")
        src_tags, dst_tags = html_tags(source), html_tags(msgstr)
        if src_tags != dst_tags:
            missing = sorted((src_tags - dst_tags).elements())
            extra = sorted((dst_tags - src_tags).elements())
            if entry.msgid_plural:
                union = html_tags(entry.msgid) + html_tags(entry.msgid_plural)
                missing = []
                extra = sorted((dst_tags - union).elements())
            if missing or extra:
                problems.append(f"markup mismatch: missing {missing} extra {extra}")
        unsafe = unsafe_markup(msgstr)
        if unsafe and unsafe != unsafe_markup(source):
            problems.append(f"unsafe markup in msgstr ({unsafe})")
    return problems


def entry_key(locale: str, entry) -> str:
    """Stable baseline key: ``<locale>:<12 hex chars of sha1(msgctxt NUL msgid)>``."""
    raw = f"{entry.msgctxt or ''}\0{entry.msgid}".encode("utf-8")
    return f"{locale}:{hashlib.sha1(raw).hexdigest()[:12]}"


def find_problems(po, locale: str) -> list[tuple[str, str, list[str]]]:
    """``[(key, msgid, problems)]`` for every translated, non-obsolete entry failing ``validate_entry``."""
    out = []
    for entry in po:
        if not entry.msgid or entry.obsolete:
            continue
        problems = validate_entry(entry)
        if problems:
            out.append((entry_key(locale, entry), entry.msgid, problems))
    return out


def format_problems(problems: list[tuple[str, str, list[str]]], locale: str) -> list[str]:
    """Error lines (capped per locale) for ``find_problems`` output."""
    lines = [
        f"[{locale}] {msgid[:80]!r}: {'; '.join(items)}"
        for _key, msgid, items in problems[:MAX_REPORTED_PER_LOCALE]
    ]
    if len(problems) > len(lines):
        lines.append(f"[{locale}] … and {len(problems) - len(lines)} more entries with content problems")
    return lines


def validate_po(po, locale: str, baseline: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """Error strings for entries of *po* that fail ``validate_entry`` and are not in *baseline*."""
    return format_problems([p for p in find_problems(po, locale) if p[0] not in baseline], locale)


def load_baseline(path: Path = CONTENT_BASELINE) -> set[str]:
    """Known pre-existing content problems (``scripts/ci/translation_content_baseline.txt``).

    Each non-comment line starts with an ``entry_key``. The file exists so the gate can fail on every
    NEW problem while the existing ones are fixed by translators; delete a line once it is fixed.
    """
    if not path.is_file():
        return set()
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keys.add(line.split()[0])
    return keys


def write_baseline(path: Path = CONTENT_BASELINE) -> int:
    """Rewrite the baseline from the current catalogs (``--write-baseline``). Returns entries written."""
    import polib  # type: ignore

    rows = []
    for po_file in sorted(TRANSLATIONS_DIR.rglob("messages.po")):
        locale = po_file.parent.parent.name
        for key, msgid, items in find_problems(polib.pofile(str(po_file)), locale):
            rows.append(f"{key}  # {items[0].split(':')[0]}: {msgid[:70]!r}".replace("\n", " "))
    header = (
        "# Known translation content problems tolerated by scripts/ci/check_translations_current.py.\n"
        "# Format: <locale>:<sha1[:12] of msgctxt NUL msgid>  # kind: msgid preview\n"
        "# Fix the msgstr in the translation tool/DB, then delete the line. NEW problems always fail CI.\n"
        "# Regenerate with: python scripts/ci/check_translations_current.py --write-baseline\n"
    )
    path.write_text(header + "\n".join(sorted(rows)) + "\n", encoding="utf-8")
    return len(rows)


# ── Check 4: coverage (warning only unless enforced) ──────────────────────────

def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def coverage_messages(report: dict, minimum: float) -> list[str]:
    """One line per target locale below *minimum* percent (English/source excluded)."""
    return [
        f"{locale}: {s['percent']}% translated ({s['translated']}/{s['total']}) is below {minimum:g}%"
        for locale, s in sorted(report.items())
        if not s.get("source") and "error" not in s and s["percent"] < minimum
    ]


def check_coverage() -> list[str]:
    """Run the coverage report; returns warning lines (also appended to ``errors`` when enforced)."""
    i18n_dir = BACKOFFICE_DIR / "scripts" / "i18n"
    if str(i18n_dir) not in sys.path:
        sys.path.insert(0, str(i18n_dir))
    try:
        import translation_coverage  # type: ignore
    except Exception as exc:
        return [f"coverage report unavailable: {exc}"]
    try:
        minimum = float(os.environ.get("TRANSLATION_MIN_COVERAGE", DEFAULT_MIN_COVERAGE))
    except ValueError:
        minimum = DEFAULT_MIN_COVERAGE
    report = translation_coverage.collect(TRANSLATIONS_DIR)
    print(translation_coverage.format_table(report))
    lines = coverage_messages(report, minimum)
    if lines and _truthy(os.environ.get("TRANSLATION_COVERAGE_ENFORCE")):
        errors.extend(f"coverage: {line}" for line in lines)
    return lines


# ── Main ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--write-baseline" in args:
        count = write_baseline()
        print(f"[translations-check] Wrote {count} known content problem(s) to {CONTENT_BASELINE.name}")
        return 0

    print("[translations-check] Running staleness check…")
    check_staleness()

    print("[translations-check] Running compile + content check…")
    check_compile()
    if any(baselined.values()):
        summary = ", ".join(f"{loc}={n}" for loc, n in sorted(baselined.items()) if n)
        print(
            f"[translations-check] WARNING known content problems tolerated via {CONTENT_BASELINE.name}: {summary}"
        )

    print("[translations-check] Coverage (warning only unless TRANSLATION_COVERAGE_ENFORCE=1):")
    for line in check_coverage():
        print(f"[translations-check] WARNING {line}")

    if errors:
        print("\n[translations-check] FAILED — issues found:\n", file=sys.stderr)
        for i, err in enumerate(errors, 1):
            print(f"  [{i}] {err}\n", file=sys.stderr)
        return 1

    print("[translations-check] All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
