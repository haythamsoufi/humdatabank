#!/usr/bin/env python3
"""Per-locale translation coverage for ``translations/<locale>/LC_MESSAGES/messages.po``.

Coverage = translated entries / active (non-obsolete) entries. An entry counts as
translated only when its msgstr (every plural form for plural entries) is non-empty
and it is **not** flagged ``fuzzy``. English is the source language (msgstr == msgid by
convention) and is reported but flagged as ``source``.

Usage (from Backoffice/)::

    python scripts/i18n/translation_coverage.py
    python scripts/i18n/translation_coverage.py --json
    python scripts/i18n/translation_coverage.py --markdown
    python scripts/i18n/translation_coverage.py --min 60      # exit 1 when a locale is below 60 %

Pure file reads (polib only): no database, no network.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BACKOFFICE_DIR = Path(__file__).resolve().parent.parent.parent
TRANSLATIONS_DIR = BACKOFFICE_DIR / "translations"
SOURCE_LOCALE = "en"


def entry_is_translated(entry: Any) -> bool:
    """True when *entry* has real (non-fuzzy, non-empty) translation text."""
    if "fuzzy" in (entry.flags or []):
        return False
    if entry.msgid_plural:
        forms = entry.msgstr_plural or {}
        return bool(forms) and all((v or "").strip() for v in forms.values())
    return bool((entry.msgstr or "").strip())


def po_stats(po: Any) -> dict[str, int | float]:
    """Counts for an already-loaded ``polib.POFile``."""
    active = [e for e in po if e.msgid and not e.obsolete]
    translated = sum(1 for e in active if entry_is_translated(e))
    fuzzy = sum(1 for e in active if "fuzzy" in (e.flags or []))
    obsolete = sum(1 for e in po if e.obsolete)
    total = len(active)
    return {
        "total": total,
        "translated": translated,
        "fuzzy": fuzzy,
        "untranslated": total - translated - fuzzy if total else 0,
        "obsolete": obsolete,
        "percent": round(100.0 * translated / total, 1) if total else 0.0,
    }


def locale_po_files(translations_dir: Path = TRANSLATIONS_DIR) -> dict[str, Path]:
    out: dict[str, Path] = {}
    if not translations_dir.is_dir():
        return out
    for locale_dir in sorted(translations_dir.iterdir()):
        po_path = locale_dir / "LC_MESSAGES" / "messages.po"
        if locale_dir.is_dir() and po_path.is_file():
            out[locale_dir.name] = po_path
    return out


def collect(translations_dir: Path = TRANSLATIONS_DIR) -> dict[str, dict[str, Any]]:
    """``{locale: stats}``; a parse failure is reported as ``{"error": "..."}``."""
    import polib

    result: dict[str, dict[str, Any]] = {}
    for locale, path in locale_po_files(translations_dir).items():
        try:
            stats: dict[str, Any] = dict(po_stats(polib.pofile(str(path))))
        except Exception as exc:  # pragma: no cover - exercised via check script
            stats = {"error": str(exc)}
        stats["source"] = locale == SOURCE_LOCALE
        result[locale] = stats
    return result


def below_threshold(report: dict[str, dict[str, Any]], minimum: float) -> list[str]:
    """Target locales (not the source locale) whose coverage is under *minimum* percent."""
    return [
        locale
        for locale, s in report.items()
        if not s.get("source") and "error" not in s and s["percent"] < minimum
    ]


def format_table(report: dict[str, dict[str, Any]], markdown: bool = False) -> str:
    header = ["locale", "total", "translated", "untranslated", "fuzzy", "obsolete", "percent"]
    rows = []
    for locale, s in report.items():
        if "error" in s:
            rows.append([locale, "PARSE ERROR", s["error"], "", "", "", ""])
            continue
        label = f"{locale} (source)" if s.get("source") else locale
        rows.append(
            [label, s["total"], s["translated"], s["untranslated"], s["fuzzy"], s["obsolete"], f"{s['percent']}%"]
        )
    if markdown:
        lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
        return "\n".join(lines)
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)]
    fmt = "  ".join("{:<%d}" % w for w in widths)
    return "\n".join([fmt.format(*header)] + [fmt.format(*[str(c) for c in r]) for r in rows])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Translation coverage per locale.")
    parser.add_argument("--dir", type=Path, default=TRANSLATIONS_DIR, help="translations directory")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--markdown", action="store_true", help="print a Markdown table")
    parser.add_argument("--min", type=float, default=None, help="exit 1 if a target locale is below this percent")
    args = parser.parse_args(argv)

    report = collect(args.dir)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_table(report, markdown=args.markdown))

    if args.min is not None:
        low = below_threshold(report, args.min)
        if low:
            print(f"Below {args.min}% coverage: {', '.join(low)}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
