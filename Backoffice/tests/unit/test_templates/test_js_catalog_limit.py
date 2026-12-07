"""F26: the inline client catalog (``inject_js_translations``) must carry every string the JS looks up.

``window.t`` only sees msgids that pass ``filter_js_catalog``. A literal longer than the limit silently
renders in English, so every ``window.t`` / ``window.tf`` / ``_t`` literal in the static JS must fit.
DB-free; no app context.
"""

from __future__ import annotations

import re
from pathlib import Path

import json

import polib

from app.templating.template_context import (
    JS_CATALOG_MAX_LEN,
    filter_js_catalog,
    load_anchored_msgids,
    parse_anchored_msgids,
)

BACKOFFICE = Path(__file__).resolve().parents[3]
JS_ROOT = BACKOFFICE / "app" / "static" / "js"
_SKIP = ("vendor", "libs", "node_modules", "dist")
_LITERAL = re.compile(r"""\b(?:window\.t|window\.tf|_t)\(\s*(['"])((?:\\.|(?!\1).)*)\1""")


def test_filter_keeps_limit_boundary_and_drops_newlines_empties_and_long():
    at_limit = "a" * JS_CATALOG_MAX_LEN
    over = "b" * (JS_CATALOG_MAX_LEN + 1)
    kept = filter_js_catalog(
        {
            at_limit: "x",
            over: "y",
            "multi\nline": "z",
            "": "empty key",
            "untranslated": "",
            "ok": "fine",
            ("tuple", 1): "plural key",
        }
    )
    assert set(kept) == {at_limit, "ok"}


def test_limit_covers_the_155_char_matrix_migration_message():
    msgid = (
        "Migrate moves this data and updates the references to the new code. Without it, "
        "existing data stays under the old code and will no longer show in the form."
    )
    assert len(msgid) > 150, "regression: this string was dropped by the old 150 limit"
    assert msgid in filter_js_catalog({msgid: "translated"})


def test_every_window_t_literal_fits_the_inline_catalog_limit():
    too_long = {}
    for path in sorted(JS_ROOT.rglob("*.js")):
        if path.name.endswith(".min.js") or any(part in _SKIP for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in _LITERAL.finditer(text):
            literal = m.group(2).replace("\\" + m.group(1), m.group(1)).replace("\\n", "\n")
            if len(literal) > JS_CATALOG_MAX_LEN or "\n" in literal:
                too_long[literal[:60]] = path.relative_to(BACKOFFICE).as_posix()
    assert not too_long, (
        f"window.t literals longer than {JS_CATALOG_MAX_LEN} chars (or multi-line) never reach the browser "
        f"catalog; shorten them or pass them from the template via data-*: {too_long}"
    )


# ---------------------------------------------------------------- F42: anchored-set catalog
TEMPLATES = BACKOFFICE / "app" / "templates"
ANCHORS = load_anchored_msgids(TEMPLATES)


def test_anchor_parser_unescapes_and_ignores_other_lines():
    src = '{% if false %}\n{{ _("Say \\"hi\\"") }}\n{{ _("50% done") }}\n{{ other("x") }}\n{% endif %}\n'
    assert parse_anchored_msgids(src) == {'Say "hi"', "50% done"}
    assert load_anchored_msgids(BACKOFFICE / "does-not-exist") == frozenset()


def test_real_anchor_template_loads_and_contains_the_long_matrix_message():
    assert len(ANCHORS) > 700
    assert any(len(m) > 150 for m in ANCHORS), "anchored strings longer than the legacy limit must be allowed"


def test_anchored_filter_returns_only_anchored_msgids_at_any_length():
    long_anchored = "x" * 400
    catalog = {
        "anchored": "A",
        long_anchored: "L",
        "not anchored": "N",
        "anchored but empty": "",
        ("plural", 1): "P",
    }
    out = filter_js_catalog(catalog, anchored={"anchored", long_anchored, "anchored but empty", "missing"})
    assert out == {"anchored": "A", long_anchored: "L"}


def test_anchored_filter_empty_set_falls_back_to_length_rule():
    assert filter_js_catalog({"ok": "x", "y" * 500: "z"}, anchored=frozenset()) == {"ok": "x"}


def test_catalog_size_is_bounded_by_the_anchored_set_not_the_server_catalog():
    anchored = {f"anchored {i}" for i in range(50)}
    synthetic = {f"server string number {i} " + "w" * 120: "t" * 80 for i in range(20000)}
    synthetic.update({m: "translated" for m in anchored})
    out = filter_js_catalog(synthetic, anchored=anchored)
    assert set(out) == anchored
    assert len(json.dumps(out)) < 5_000 < len(json.dumps(filter_js_catalog(synthetic)))


def test_real_catalogs_are_reduced_to_a_small_fraction_and_keep_every_anchored_translation():
    for locale in ("ru", "ar", "fr", "es", "hi", "zh"):
        po = polib.pofile(str(BACKOFFICE / "translations" / locale / "LC_MESSAGES" / "messages.po"))
        catalog = {e.msgid: e.msgstr for e in po if e.msgid and not e.obsolete and e.msgstr and not e.msgid_plural}
        reduced = filter_js_catalog(catalog, anchored=ANCHORS)
        legacy = filter_js_catalog(catalog)
        assert set(reduced) == {m for m in ANCHORS if m in catalog}, locale
        assert len(json.dumps(reduced)) < 0.25 * len(json.dumps(legacy)), locale
        assert len(reduced) <= len(ANCHORS)