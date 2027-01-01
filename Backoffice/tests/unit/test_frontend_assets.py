"""Frontend asset guards (WS6B: FE-9/12/13/14/17/19/21/23/24/25). DB-free: no app fixtures."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
from flask import Flask

BACKOFFICE = Path(__file__).resolve().parents[2]
TEMPLATES = BACKOFFICE / "app" / "templates"
STATIC = BACKOFFICE / "app" / "static"
SW = STATIC / "js" / "sw.js"


def _load_script(name: str):
    path = BACKOFFICE / "scripts" / "dev" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# FE-9 / FE-24: palette contrast + semantic colors
# ---------------------------------------------------------------------------

def test_palette_meets_wcag_aa():
    contrast = _load_script("wcag_contrast")
    for label, fg, bg, minimum in contrast.PALETTE_CHECKS:
        assert contrast.contrast_ratio(fg, bg) >= minimum, label


def test_previous_palette_failed_aa_so_the_guard_is_meaningful():
    contrast = _load_script("wcag_contrast")
    for label, fg, bg in contrast.LEGACY_FAILURES:
        assert contrast.contrast_ratio(fg, bg) < 4.5, label


def test_contrast_helper_reference_values():
    contrast = _load_script("wcag_contrast")
    assert contrast.contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast.contrast_ratio("#ffffff", "#ffffff") == pytest.approx(1.0)


def test_theme_css_and_tailwind_config_use_the_darkened_palette():
    theme = (STATIC / "css" / "theme.css").read_text(encoding="utf-8")
    assert "--btn-primary: #0f766e" in theme
    assert "--btn-success: #15803d" in theme
    config = (BACKOFFICE / "assets" / "tailwind.config.js").read_text(encoding="utf-8")
    # semantic colors exist and the legacy names remain aliases (nothing breaks)
    assert "primary," in config and "success: green" in config
    assert "blue: primary" in config and "teal: primary" in config
    assert "#0d9488" not in config and "#16a34a" not in config


# ---------------------------------------------------------------------------
# FE-12/13/14/25: service worker policy (static guards; behaviour is in tests/js/sw-caching-policy.test.js)
# ---------------------------------------------------------------------------

def test_service_worker_has_no_blanket_reload_or_prod_logging():
    source = SW.read_text(encoding="utf-8")
    assert not re.search(r"cache:\s*['\"]reload['\"]", source)
    assert "console.log(" not in source
    assert "CORE_ASSETS" not in source and "FORMS_ASSETS" not in source


def test_service_worker_never_stores_public_submission_pages():
    source = SW.read_text(encoding="utf-8")
    assert "public-submission" not in source.replace("public submission", "")
    assert "CLEAR_USER_DATA" in source
    assert "ASSET_VERSION_PLACEHOLDER" in source  # the /sw.js route still injects the version


def test_every_cache_put_in_sw_is_awaited_or_in_waituntil():
    source = SW.read_text(encoding="utf-8")
    for match in re.finditer(r"cache\.put\(", source):
        line_start = source.rfind("\n", 0, match.start()) + 1
        assert "await" in source[line_start:match.start()], "cache.put must be awaited (inside waitUntil)"
    assert "event.waitUntil(putInCache" in source


def test_logout_hook_is_loaded_by_layout():
    layout = (TEMPLATES / "core" / "layout.html").read_text(encoding="utf-8")
    assert "js/core/sw-session.js" in layout
    assert "CLEAR_USER_DATA" in (STATIC / "js" / "core" / "sw-session.js").read_text(encoding="utf-8")


def test_ns_structure_nav_respects_enabled_entity_types():
    layout = (TEMPLATES / "core" / "layout.html").read_text(encoding="utf-8")
    assert "ns_structure_enabled" in layout
    assert "{% if is_focal_point and not is_admin_user and ns_structure_enabled %}" in layout
    assert "{% if ns_structure_enabled %}" in layout
    assert "url_for('main.manage_ns_hierarchy')" in layout


# ---------------------------------------------------------------------------
# FE-17: nonces on <style>, CSP policy
# ---------------------------------------------------------------------------

_STYLE_TAG = re.compile(r"<style\b([^>]*)>", re.IGNORECASE)
# Standalone report/export fragments that are not served under the app CSP.
_STYLE_NONCE_EXEMPT = ("pb_progress",)


def _template_files():
    for root in (TEMPLATES, BACKOFFICE / "plugins"):
        for path in root.rglob("*.html"):
            if any(part in path.as_posix() for part in _STYLE_NONCE_EXEMPT):
                continue
            yield path


def test_every_style_tag_in_templates_has_a_nonce():
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in _STYLE_TAG.finditer(text):
            if "nonce" not in match.group(1):
                line = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(BACKOFFICE).as_posix()}:{line}")
    assert not offenders, "bare <style> without nonce: " + ", ".join(offenders)


def _build_policy(strict: bool, nonce: str = "'nonce-abc123'", **config) -> dict[str, list[str]]:
    from app.middleware.security_headers import build_csp_policy

    app = Flask("csp-test")
    app.config.update(config)
    with app.test_request_context("/"):
        policy = build_csp_policy(nonce, strict=strict)
    return {
        part.split()[0]: part.split()[1:]
        for part in (p.strip() for p in policy.split(";"))
        if part
    }


def test_enforced_policy_keeps_unsafe_inline_for_styles_only():
    d = _build_policy(strict=False)
    assert "'unsafe-inline'" in d["style-src"]
    assert "style-src-attr" not in d
    assert "'unsafe-inline'" not in d["script-src"]


def test_strict_candidate_uses_nonce_for_style_elements_and_unsafe_inline_only_for_attributes():
    d = _build_policy(strict=True)
    assert "'nonce-abc123'" in d["style-src"]
    assert "'unsafe-inline'" not in d["style-src"]
    assert d["style-src-attr"] == ["'unsafe-inline'"]


def test_strict_policy_without_nonce_does_not_blank_the_page():
    d = _build_policy(strict=True, nonce="")
    assert "'unsafe-inline'" in d["style-src"]


def _inline_scripts(text: str):
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", text, re.DOTALL | re.IGNORECASE):
        if "src=" in match.group(1):
            continue
        yield match.group(1), match.group(2)


def _script_hashes_in_policy() -> list[str]:
    source = (BACKOFFICE / "app" / "middleware" / "security_headers.py").read_text(encoding="utf-8")
    return re.findall(r"'sha256-([A-Za-z0-9+/=]+)'", source)


def test_legacy_script_hashes_do_not_duplicate_nonced_inline_scripts():
    """A hash for a script that already carries a nonce is dead weight (FE-17 pruned one)."""
    hashes = set(_script_hashes_in_policy())
    assert len(hashes) == 9, "re-audit before changing the hash list; do not add new hashes (use a nonce)"
    redundant = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for attrs, body in _inline_scripts(text):
            if "nonce" not in attrs:
                continue
            for variant in (body, body.replace("\r\n", "\n")):
                digest = base64.b64encode(hashlib.sha256(variant.encode("utf-8")).digest()).decode()
                if digest in hashes:
                    redundant.append(path.relative_to(BACKOFFICE).as_posix())
    assert not redundant, f"hash duplicates a nonced script: {redundant}"


# ---------------------------------------------------------------------------
# FE-19: RTL font rule
# ---------------------------------------------------------------------------

def test_rtl_font_rule_is_not_universal_and_preserves_monospace():
    rtl = (STATIC / "css" / "rtl.css").read_text(encoding="utf-8")
    assert not re.search(r'html\[dir="rtl"\]\s*\*\s*\{[^}]*font-family', rtl)
    assert re.search(r':where\(code, pre, kbd, samp, tt, \.font-mono\)', rtl)
    fonts = (STATIC / "css" / "fonts-tajawal.css").read_text(encoding="utf-8")
    assert "Tajawal-Regular.woff2" in fonts and "Tajawal-Bold.woff2" in fonts
    assert (STATIC / "fonts" / "Tajawal-Regular.woff2").is_file()
    assert (STATIC / "fonts" / "Tajawal-Bold.woff2").is_file()
    layout_css = (STATIC / "css" / "layout.css").read_text(encoding="utf-8")
    assert "fonts.googleapis.com/css2?family=Tajawal" not in layout_css


# ---------------------------------------------------------------------------
# FE-21 / FE-23: build step + dependencies
# ---------------------------------------------------------------------------

def test_package_json_build_js_and_dependency_pruning():
    pkg = json.loads((BACKOFFICE / "package.json").read_text(encoding="utf-8"))
    assert pkg["scripts"]["build:js"].endswith("build-js.cjs")
    assert (BACKOFFICE / "scripts" / "assets" / "build-js.cjs").is_file()
    assert "esbuild" in pkg["devDependencies"]
    for unused in ("exceljs", "postcss-cli", "html2pdf.js", "jspdf", "ag-grid-community"):
        assert unused not in pkg.get("dependencies", {}), unused


def test_minified_static_name_only_swaps_existing_classic_scripts(tmp_path):
    from app.templating.template_context import minified_static_name

    (tmp_path / "dist" / "js" / "core").mkdir(parents=True)
    (tmp_path / "dist" / "js" / "core" / "layout.js").write_text("x", encoding="utf-8")
    folder = str(tmp_path)
    assert minified_static_name(folder, "js/core/layout.js", True) == "dist/js/core/layout.js"
    assert minified_static_name(folder, "static/js/core/layout.js", True) == "dist/js/core/layout.js"
    assert minified_static_name(folder, "js/core/layout.js", False) == "js/core/layout.js"
    assert minified_static_name(folder, "js/core/missing.js", True) == "js/core/missing.js"
    assert minified_static_name(folder, "css/output.css", True) == "css/output.css"
    assert minified_static_name(folder, "js/../../etc/passwd.js", True) == "js/../../etc/passwd.js"


def test_minified_js_flag_defaults_off():
    from app.templating.template_context import minified_js_enabled

    app = Flask("flag-test")
    assert minified_js_enabled(app) is False
    app.config["USE_MINIFIED_JS"] = "true"
    assert minified_js_enabled(app) is True


def test_layout_defers_only_order_safe_scripts():
    layout = (TEMPLATES / "core" / "layout.html").read_text(encoding="utf-8")
    # jQuery must stay synchronous: 18 templates use $() in inline scripts.
    assert re.search(r'<script src="\{\{ static_url\(\'libs/jquery-3\.7\.1\.min\.js\'\) \}\}"></script>', layout)
    for name in (
        "country-region-select",
        "thumbnail-upload",
        "assignment-status-pipeline",
        "user-hover-profile",
        "robot-personality",
    ):
        assert re.search(rf"{name}\.js'\) \}}}}\" defer></script>", layout), name


def test_app_css_does_not_follow_os_dark_theme():
    """The Backoffice UI is light-only; OS dark mode must not restyle popups."""
    theme = (STATIC / "css" / "theme.css").read_text(encoding="utf-8")
    assert re.search(r"html\s*\{[^}]*color-scheme:\s*light", theme)

    offenders = []
    for path in sorted((STATIC / "css").rglob("*.css")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "prefers-color-scheme" in text:
            offenders.append(path.relative_to(BACKOFFICE).as_posix())
    assert not offenders, f"OS dark-theme CSS remains in: {offenders}"

    modal_css = (STATIC / "css" / "modal-editor-style.css").read_text(encoding="utf-8")
    assert "--modal-editor-bg: #ffffff" in modal_css
    assert "#0f172a" not in modal_css
