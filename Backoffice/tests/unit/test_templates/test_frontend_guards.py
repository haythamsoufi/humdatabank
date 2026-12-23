"""Static guards for frontend safety, accessibility and i18n (no DB, no browser).

Each guard greps templates / static JS so a regression fails CI immediately:

* FE-2   no inline ``on*=`` event handlers (CSP forbids them)
* FE-3   no ``.replace(/'/g, "\\\\'")`` attribute escaping (use SafeDom.escapeHtml / DOM APIs)
* FE-26  ``target="_blank"`` / ``window.open(..., '_blank')`` always carry ``noopener``
* FE-5/6 every ``window.t('...')`` literal is extractable (anchored in ``core/_js_i18n_strings.html``),
         templates never use a lone ``%`` inside ``_()`` literals, no raw ``fetch(`` in manage-assignment.js
* FE-7/8/10/11 layout skip link / main target / notification bell ARIA, modal shells expose dialog semantics
* FE-1   ``lib/modal-utils.js`` keeps exactly one shared keydown handler
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

BACKOFFICE = Path(__file__).resolve().parents[3]
TEMPLATES = BACKOFFICE / "app" / "templates"
JS_ROOT = BACKOFFICE / "app" / "static" / "js"
PLUGINS = BACKOFFICE / "plugins"

_SKIP_JS_PARTS = ("vendor", "libs", "node_modules")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _template_files() -> list[Path]:
    files = list(TEMPLATES.rglob("*.html"))
    files += [p for p in PLUGINS.rglob("*.html") if "templates" in p.parts]
    return sorted(files)


def _js_files() -> list[Path]:
    files: list[Path] = []
    roots = [JS_ROOT] + [p for p in PLUGINS.glob("*/static/js")]
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*.js"):
            if p.name.endswith(".min.js"):
                continue
            if any(part in _SKIP_JS_PARTS for part in p.parts):
                continue
            files.append(p)
    return sorted(files)


def _rel(path: Path) -> str:
    return path.relative_to(BACKOFFICE).as_posix()


def _is_comment(line: str) -> bool:
    s = line.strip()
    return s.startswith(("//", "*", "/*"))


# --------------------------------------------------------------------------- FE-2
_INLINE_HANDLER = re.compile(r"""(?<![\w-])on[a-z]{3,}\s*=\s*\\?["']""", re.IGNORECASE)
_TAG = re.compile(r"<[a-zA-Z][^<>]*>", re.DOTALL)
_HANDLER_NAMES = {
    "onclick", "onchange", "oninput", "onsubmit", "onload", "onerror", "onfocus", "onblur", "onkeydown",
    "onkeyup", "onkeypress", "onmouseover", "onmouseout", "onmouseenter", "onmouseleave", "ondblclick",
    "oncontextmenu", "onscroll", "onreset", "onselect", "ontoggle", "ondrop", "ondragover",
}

# Templates may legitimately contain handler-like text outside of tags (docs, code samples).
INLINE_HANDLER_ALLOWLIST: set[str] = set()


def _tags_with_inline_handlers(text: str) -> list[str]:
    hits = []
    for m in _TAG.finditer(text):
        tag = m.group(0)
        for attr in re.finditer(r"""\s(on[a-z]+)\s*=\s*["']""", tag, re.IGNORECASE):
            if attr.group(1).lower() in _HANDLER_NAMES:
                hits.append(tag[:120].replace("\n", " "))
                break
    return hits


def test_templates_have_no_inline_event_handlers():
    offenders = {}
    for path in _template_files():
        rel = _rel(path)
        if rel in INLINE_HANDLER_ALLOWLIST:
            continue
        hits = _tags_with_inline_handlers(_read(path))
        if hits:
            offenders[rel] = hits[:3]
    assert not offenders, f"Inline on*= handlers violate CSP; use addEventListener: {offenders}"


def test_static_js_builds_no_inline_event_handlers():
    offenders = {}
    for path in _js_files():
        rel = _rel(path)
        lines = []
        for no, line in enumerate(_read(path).splitlines(), 1):
            if _is_comment(line):
                continue
            for attr in _INLINE_HANDLER.finditer(line):
                name = attr.group(0).split("=")[0].strip().lower()
                if name in _HANDLER_NAMES and "<" in line:
                    lines.append(no)
                    break
        if lines:
            offenders[rel] = lines[:5]
    assert not offenders, f"JS-built HTML must not contain inline handlers: {offenders}"


# --------------------------------------------------------------------------- FE-3
_QUOTE_ESCAPE = re.compile(r"""\.replace\(\s*/'/g\s*,\s*["']\\\\'["']\s*\)""")
# CSS attribute-selector escaping (not HTML attribute escaping): safe, DOM-only context.
QUOTE_ESCAPE_ALLOWLIST = {"app/static/js/components/hierarchical-entity-selector.js"}


def test_no_backslash_quote_attribute_escaping():
    offenders = {}
    for path in _js_files() + _template_files():
        rel = _rel(path)
        if rel in QUOTE_ESCAPE_ALLOWLIST:
            continue
        if _QUOTE_ESCAPE.search(_read(path)):
            offenders[rel] = True
    assert not offenders, (
        "Escaping ' as \\' does not protect HTML attributes (breaks out on \" and &); "
        f"use SafeDom.escapeHtml / dataset / DOM APIs: {sorted(offenders)}"
    )


# --------------------------------------------------------------------------- FE-26
_ANCHOR_BLANK = re.compile(r"""<a\b[^<>]*\btarget\s*=\s*\\?["']_blank\\?["'][^<>]*>""", re.IGNORECASE | re.DOTALL)
_OPEN_BLANK = re.compile(r"""window\.open\([^;\n]*['"]_blank['"][^;\n]*;""")


def test_target_blank_links_have_noopener():
    offenders = {}
    for path in _template_files() + _js_files():
        rel = _rel(path)
        text = _read(path)
        bad = []
        for m in _ANCHOR_BLANK.finditer(text):
            if "noopener" not in m.group(0).lower():
                bad.append(m.group(0)[:100].replace("\n", " "))
        for m in _OPEN_BLANK.finditer(text):
            if "noopener" in m.group(0).lower():
                continue
            # `w = window.open(url, '_blank'); w.opener = null` keeps popup-blocked detection.
            if "opener = null" in text[m.end(): m.end() + 160]:
                continue
            bad.append(m.group(0)[:100])
        if bad:
            offenders[rel] = bad[:3]
    assert not offenders, f'target="_blank" needs rel="noopener noreferrer": {offenders}'


# --------------------------------------------------------------------------- FE-5/6 (i18n)
ANCHOR_FILE = TEMPLATES / "core" / "_js_i18n_strings.html"
_T_LITERAL = re.compile(r"""\b(?:window\.t|window\.tf)\(\s*(['"])((?:\\.|(?!\1).)*)\1""")
_ANCHOR_LITERAL = re.compile(r"""\{\{\s*_\(\s*"((?:\\.|[^"\\])*)"\s*\)\s*\}\}""")


def _unescape(raw: str) -> str:
    return raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def test_window_t_literals_are_anchored_for_extraction():
    """pybabel (config/babel.cfg) does not scan JS, so window.t('x') msgids live in an anchor template."""
    anchored = {_unescape(m.group(1)) for m in _ANCHOR_LITERAL.finditer(_read(ANCHOR_FILE))}
    missing = {}
    for path in _js_files():
        for m in _T_LITERAL.finditer(_read(path)):
            quote, raw = m.group(1), m.group(2)
            literal = raw.replace("\\" + quote, quote).replace("\\n", "\n").replace("\\\\", "\\")
            if literal not in anchored:
                missing.setdefault(literal, _rel(path))
    assert not missing, (
        "Add these msgids to app/templates/core/_js_i18n_strings.html "
        f"(or pass them from the template): {dict(list(missing.items())[:10])} ({len(missing)} total)"
    )


_GETTEXT_LITERAL = re.compile(r"""\b_\(\s*(['"])((?:\\.|(?!\1).)*)\1\s*[,)]""")


def test_template_gettext_literals_have_no_lone_percent():
    """Jinja newstyle gettext applies ``%`` formatting: a lone ``%`` raises ValueError at render time."""
    offenders = {}
    for path in _template_files():
        if path == ANCHOR_FILE:
            continue
        bad = []
        for m in _GETTEXT_LITERAL.finditer(_read(path)):
            lit = m.group(2)
            if re.search(r"%(?![%(])", lit.replace("%%", "")):
                bad.append(lit[:70])
        if bad:
            offenders[_rel(path)] = bad[:3]
    assert not offenders, f"Escape % as %% inside _() literals: {offenders}"


def test_manage_assignment_uses_csrf_aware_fetch():
    text = _read(JS_ROOT / "admin" / "manage-assignment.js")
    raw = [
        no
        for no, line in enumerate(text.splitlines(), 1)
        if re.search(r"(?<![.\w$])fetch\(", line) and not _is_comment(line) and "hdFetch" not in line
    ]
    # The only legitimate raw fetch reference is inside hdFetch's fallback (`window.fetch.bind`).
    assert not raw, f"Use hdFetch()/getFetch() (CSRF refresh + shared errors), raw fetch( at lines {raw}"


_NATIVE_DIALOG = re.compile(r"(?<![.\w])(?:window\.)?(?:alert|confirm|prompt)\(")
# Native dialogs are tolerated ONLY as the `else` fallback of the shared helper
# (core/confirm-dialogs.js, loaded by core/layout.html): a helper name must appear in the
# few lines above. New code must call showAlert / showConfirmation / confirmAsync.
_DIALOG_HELPERS = re.compile(
    r"showAlert|showConfirmation|showDangerConfirmation|showSubmitConfirmation|showToast|confirmAsync"
)
NATIVE_DIALOG_ALLOWLIST_FILES: set[str] = set()


def test_no_new_native_alert_confirm_in_static_js():
    offenders = {}
    for path in _js_files():
        rel = _rel(path)
        if rel in NATIVE_DIALOG_ALLOWLIST_FILES or rel.startswith("plugins/"):
            continue
        hits = []
        lines = _read(path).splitlines()
        for no, line in enumerate(lines, 1):
            if _is_comment(line):
                continue
            if _NATIVE_DIALOG.search(line):
                context = "\n".join(lines[max(0, no - 14): no])
                if not _DIALOG_HELPERS.search(context):
                    hits.append(no)
        if hits:
            offenders[rel] = hits[:5]
    assert not offenders, f"Use showAlert/showConfirmation instead of native dialogs: {offenders}"


# --------------------------------------------------------------------------- FE-7/8/10/11 (a11y)
def test_layout_has_skip_link_main_target_and_bell_aria():
    layout = _read(TEMPLATES / "core" / "layout.html")
    assert 'href="#main-content"' in layout, "skip link missing"
    assert re.search(r"<main\b[^>]*\bid=\"main-content\"", layout), "<main id=main-content> missing"
    bell = re.search(r"<button\b[^>]*id=\"notifications-bell-button\"[^>]*>", layout, re.DOTALL)
    assert bell, "notification bell button not found"
    for attr in ("aria-expanded", "aria-haspopup", "aria-controls", "data-label-base"):
        assert attr in bell.group(0), f"notification bell is missing {attr}"


_DIALOG_SHELL = re.compile(r"""<div\b[^<>]*\bid=["'][^"']*[Mm]odal[^"']*["'][^<>]*>""", re.DOTALL)


def test_fixed_overlay_modals_declare_dialog_role():
    """Any full-screen overlay named *modal* must expose role=dialog + aria-modal (+ a label)."""
    offenders = {}
    for path in _template_files():
        text = _read(path)
        bad = []
        for m in _DIALOG_SHELL.finditer(text):
            tag = m.group(0)
            if "fixed" not in tag or "inset-0" not in tag:
                continue
            if 'role="dialog"' in tag or 'role="alertdialog"' in tag or "{{ role" in tag or "{{ dialog_" in tag:
                if "aria-modal" in tag or 'role="alertdialog"' in tag:
                    continue
            if "role=" in tag and "dialog" not in tag:
                continue  # presentation wrappers handled by an inner dialog
            bad.append(tag[:110].replace("\n", " "))
        if bad:
            offenders[_rel(path)] = bad[:3]
    assert not offenders, f"Overlay modals need role=dialog aria-modal aria-labelledby: {offenders}"


def test_modal_shell_macro_and_js_shell_declare_dialog_semantics():
    macro = _read(TEMPLATES / "macros" / "modal_shell.html")
    assert 'role="dialog"' in macro and 'aria-modal="true"' in macro and "aria-labelledby" in macro
    js_shell = _read(JS_ROOT / "core" / "confirm-dialogs.js")
    assert "setAttribute('role', 'dialog')" in js_shell
    assert "setAttribute('aria-modal', 'true')" in js_shell
    assert "aria-labelledby" in js_shell


# --------------------------------------------------------------------------- FE-1 (focus management)
def test_modal_utils_has_single_shared_keydown_handler_and_keeps_public_api():
    text = _read(JS_ROOT / "lib" / "modal-utils.js")
    assert len(re.findall(r"addEventListener\(\s*'keydown'", text)) == 1
    for name in ("makeModal", "activate", "deactivate", "getTopModal"):
        assert name in text
    assert "inert" in text, "page content behind the top modal must be made inert"
    assert "focus(" in text and "opener" in text, "focus must move into / return from the modal"


@pytest.mark.parametrize(
    "rel",
    [
        "app/templates/admin/api_management.html",
        "app/templates/admin/templates/kobo_data_import.html",
    ],
)
def test_fe2_named_templates_stay_free_of_inline_handlers(rel):
    assert not _tags_with_inline_handlers(_read(BACKOFFICE / rel))


def test_ag_grid_templates_do_not_duplicate_helper_record_counts():
    """The AG Grid helper already paints the live record count under the title."""
    explore = _read(TEMPLATES / "admin" / "data_exploration" / "explore_data.html")
    assert 'id="data-info"' not in explore
    security = _read(TEMPLATES / "admin" / "analytics" / "security_events.html")
    assert "count=events.total" not in security
    imputation = _read(TEMPLATES / "admin" / "templates" / "data_sync_imputation.html")
    assert 'id="preview-results-count"' not in imputation
    common_words = _read(TEMPLATES / "admin" / "common_words" / "manage_common_words.html")
    assert 'id="total-count"' not in common_words
    audit = _read(TEMPLATES / "admin" / "analytics" / "audit_trail.html")
    assert 'audit-trail-panel relative p-4 sm:p-6' in audit
    assert "px-6 pt-4" not in audit
    eo = _read(PLUGINS / "emergency_operations" / "templates" / "settings.html")
    assert "snapshot-filtered-count" not in eo
    governance = _read(TEMPLATES / "admin" / "governance" / "dashboard.html")
    assert 'class="analytics-filter-card"' in governance
    assert "space-y-3 analytics-filter-card" not in governance
    quality = _read(TEMPLATES / "admin" / "translations" / "quality_dashboard.html")
    assert 'data-role="pending-count"' not in quality
