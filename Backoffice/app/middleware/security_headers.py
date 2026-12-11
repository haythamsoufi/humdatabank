# Security headers middleware for Flask
import os
import re
from urllib.parse import urlparse

from flask import current_app, request

from app.models.embed_content import POWERBI_EMBED_DOMAINS, TABLEAU_EMBED_DOMAINS

_STRICT_MODES = {"off", "report-only", "enforce"}

# Origins the app is known to load from (see templates/static JS). Path-scoped entries are used by the
# strict candidate policy so a whole public CDN (any npm/GitHub package) is not trusted for scripts.
_STRICT_SCRIPT_SOURCES = (
    "https://unpkg.com/swagger-ui-dist@5.9.0/",
    "https://unpkg.com/html2canvas@1.4.1/dist/",
    "https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/",
    "https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/",
    "https://www.gstatic.com/charts/",
)
_STRICT_IMG_SOURCES = (
    "https://api.mapbox.com",
    "https://tile.openstreetmap.org",
    "https://*.tile.openstreetmap.org",
    "https://www.gstatic.com",
    # National Society logos (app/utils/branding/sector_logo_urls.py ns_logo_url) and IFRC icon sets
    "https://raw.githubusercontent.com",
)
_EXTRA_SOURCE_RE = re.compile(r"^(https://[A-Za-z0-9*.-]+(:\d+)?(/[A-Za-z0-9._~/@-]*)?|blob:|data:)$")

_PERMISSIONS_POLICY = (
    "geolocation=(self), "
    "microphone=(), "
    "camera=(), "
    "payment=(), "
    "magnetometer=(), "
    "gyroscope=(), "
    "accelerometer=(), "
    "display-capture=(), "
    "midi=(), "
    "fullscreen=(self), "
    "sync-xhr=()"
)
# Desktop-only features: Android WebView's Chromium rejects them as unrecognised and logs a console error.
# `browsing-topics` is intentionally omitted: the Topics API is Chromium-only and has been removed/retired,
# so current browsers log "Unrecognized feature: 'browsing-topics'".
_DESKTOP_ONLY_PERMISSIONS = "usb=(), serial=(), hid=()"


def _is_mobile_webview():
    if request.headers.get("X-Mobile-App"):
        return True
    return "; wv)" in request.headers.get("User-Agent", "")


def _permissions_policy():
    if _is_mobile_webview():
        return _PERMISSIONS_POLICY
    return f"{_PERMISSIONS_POLICY}, {_DESKTOP_ONLY_PERMISSIONS}"


def _config_value(name):
    value = current_app.config.get(name)
    if value is None or value == "":
        value = os.environ.get(name, "")
    return str(value).strip()


def _csp_strict_mode():
    mode = _config_value("CSP_STRICT_MODE").lower()
    return mode if mode in _STRICT_MODES else "off"


def _legacy_hashes_enabled():
    """CSP_LEGACY_SCRIPT_HASHES (config/env, default on): kill switch for the legacy script hashes."""
    return _config_value("CSP_LEGACY_SCRIPT_HASHES").lower() not in {"0", "false", "no", "off"}


def _csp_extra_sources(name):
    """Space/comma separated extra CSP sources from env/config; anything that is not an https origin is dropped."""
    raw = _config_value(name)
    tokens = [t for t in re.split(r"[\s,]+", raw) if t]
    return [t for t in tokens if _EXTRA_SOURCE_RE.match(t)]


def _apply_baseline_headers(response):
    """Headers that do not depend on the CSP variant (shared by the default and plugin-override paths)."""
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = _permissions_policy()
    response.headers['X-Permitted-Cross-Domain-Policies'] = 'none'
    # Keeps window.opener for popups this page opens (OAuth/print/map helpers) while isolating it from
    # cross-origin pages that open us.
    response.headers['Cross-Origin-Opener-Policy'] = 'same-origin-allow-popups'
    if request.is_secure:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains; preload'
    response.headers.pop('Server', None)
    response.headers['X-App-Origin'] = '1'
    # Only HTML documents: static assets and JSON APIs are deliberately readable cross-origin
    # (Website, mobile web views, CDN) and are governed by CORS instead.
    if response.mimetype == 'text/html' and not request.path.startswith('/static/'):
        response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    return response


def add_security_headers(response):
    """Add comprehensive security headers to all responses.

    Note: Static files have their own cache headers set by the custom static route.
    This function preserves those cache headers and doesn't override them.
    """
    # Skip cache header modification for static files that have custom cache headers
    # Static files are handled by the custom route in app/__init__.py
    if hasattr(response, '_skip_cache_override') and response._skip_cache_override:
        # Don't modify cache headers for static files
        pass
    elif request.endpoint == 'static' or request.path.startswith('/static/'):
        # Don't modify cache headers for static files
        pass
    else:
        # For non-static files, ensure no-cache if not already set
        # This prevents caching of dynamic content
        if 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'

    # Quarto-generated HTML reports (extension output) are self-contained files with inline
    # scripts, data: script blobs, and data: stylesheets — incompatible with the app CSP.
    # They are served at authenticated routes so a report-specific relaxed policy is safe.
    endpoint = getattr(request, 'endpoint', None)
    csp_override = None
    try:
        plugin_manager = getattr(current_app, 'plugin_manager', None)
        if plugin_manager is not None:
            csp_override = plugin_manager.get_csp_override(endpoint, request.path)
    except Exception as e:
        current_app.logger.debug("Extension CSP override lookup failed: %s", e)

    if csp_override is not None:
        # None / "" omits the header so a cross-origin parent (Power BI) can frame
        # a page whose CSP deliberately does not set frame-ancestors.
        frame_options = getattr(csp_override, "x_frame_options", "SAMEORIGIN")
        if frame_options:
            response.headers['X-Frame-Options'] = frame_options
        else:
            response.headers.pop('X-Frame-Options', None)
        _apply_baseline_headers(response)
        corp = getattr(csp_override, "cross_origin_resource_policy", None)
        if corp:
            response.headers['Cross-Origin-Resource-Policy'] = corp
        response.headers['Content-Security-Policy'] = csp_override.policy
        return response

    # Prevent clickjacking
    response.headers['X-Frame-Options'] = 'DENY'

    # Legacy XSS auditors introduced their own vulnerabilities; CSP is the control, so disable them.
    response.headers['X-XSS-Protection'] = '0'

    _apply_baseline_headers(response)

    from app.utils.security.csp_nonce import get_csp_nonce
    try:
        csp_nonce = get_csp_nonce()
        nonce_directive = f"'nonce-{csp_nonce}'"
    except Exception as e:
        current_app.logger.debug("CSP nonce generation failed: %s", e)
        nonce_directive = ""

    strict_mode = _csp_strict_mode()
    # Responses serving user uploads set their own lockdown CSP (storage_service.harden_upload_response).
    if 'Content-Security-Policy' not in response.headers:
        response.headers['Content-Security-Policy'] = build_csp_policy(nonce_directive, strict=strict_mode == 'enforce')
    if strict_mode == 'report-only':
        response.headers['Content-Security-Policy-Report-Only'] = build_csp_policy(nonce_directive, strict=True)

    return response


def build_csp_policy(nonce_directive, *, strict):
    """
    Build the page Content-Security-Policy.

    ``strict=False`` is the enforced default: nonce-based scripts, broad-but-enumerated CDN hosts and
    ``img-src https:`` (admin-authored content - resource thumbnails, embeds, NS logos on any host -
    cannot be enumerated from the source tree, so enforced mode keeps ``https:``).
    ``strict=True`` is the candidate policy (``CSP_STRICT_MODE=report-only|enforce``): path-scoped script
    CDNs, no ``code.jquery.com`` (unused) and an enumerated ``img-src`` instead of ``https:``.
    ``style-src 'unsafe-inline'`` stays in the enforced policy. What still needs it: (1) ``style="..."``
    attributes in templates and JS (hundreds; attributes cannot carry a nonce), and (2) libraries that
    create ``<style>`` elements at runtime without a nonce (Select2, TinyMCE, ag-grid, ApexCharts).
    The strict candidate drops it for ``<style>`` elements (nonce instead) and keeps it only in
    ``style-src-attr``, so report-only runs reveal exactly the runtime-created style elements.
    """
    # Legacy script hashes (FE-17 audit, Dec 2026; re-audited against all 22k blobs in git history).
    # A hash only matters for an inline <script> that carries no nonce, and no template renders
    # such a script any more (the only nonce-less inline scripts left are the pb_progress report
    # fragments, which are served under their own plugin CSP override).
    #   * sha256-4go2tWGJ... and sha256-dt/ya86... matched nonced entry_form.html scripts: removed.
    #   * The 9 below match NO inline <script> in the working tree or in any historical blob. They
    #     can only cover scripts injected at runtime (third-party library code, old plugin settings
    #     pages), which cannot be proven absent from source. They stay in the ENFORCED policy
    #     (CSP_LEGACY_SCRIPT_HASHES=false drops them) and are omitted from the strict candidate, so a
    #     CSP_STRICT_MODE=report-only run shows whether anything still needs one. Do not add hashes.
    legacy_hashes = (
        "'sha256-F2OZJCLKXjn5GkgDK82TQCGt3VAD7pAvv2GegMmBmmA=' "  # legacy: third-party runtime inline script 1
        "'sha256-C0POBvuIg2WsFkKXuy5NW4X27PXkxKrkaQL0AjxA/B8=' "  # legacy: third-party runtime inline script 2
        "'sha256-eRf/6o7h063u1aRHq9JazzrFoegwHCJN/dFqqZg7oF0=' "  # legacy: third-party runtime inline script 3
        "'sha256-Y/4W14eTM3Az3L4dOeJ6tK2FFZ+wZxp7ssM38MBKM2g=' "  # legacy: third-party runtime inline script 5
        "'sha256-9plDW+xe6iwb+kc2Ab2H1JEg2Z7f2/5tGt6Ovl5ojFE=' "  # legacy: plugin settings inline script 1
        "'sha256-ewJJ2tQuYLmjU/myxACs+VuEoGqmyJwcCEYdr+AuMac=' "  # legacy: plugin settings inline script 2
        "'sha256-iNLi1rYoOeNI8CEXwy6NnxglbQ3BjdJZbgZHvuY89wA=' "  # legacy: plugin settings inline script 3
        "'sha256-xG5vOuTJfko1kfw3c6cQOiOXhaZxr2Yhc5uF1ybVo+c=' "  # legacy: plugin settings inline script 4
        "'sha256-ofVqu4ZzAuGbayuRZeenPtqaKeG7wyBnn5XRT9+Pyew='"   # legacy: plugin settings inline script 5
    )
    script_hashes = "" if (strict or not _legacy_hashes_enabled()) else legacy_hashes
    # Allow ES module scripts/styles from the static CDN (Azure Blob / CDN) when configured.
    static_cdn = (current_app.config.get('STATIC_CDN_URL') or '').strip().rstrip('/')
    cdn_origin = ''
    if static_cdn:
        parsed = urlparse(static_cdn)
        if parsed.scheme and parsed.netloc:
            cdn_origin = f"{parsed.scheme}://{parsed.netloc}"

    if strict:
        external_scripts = " ".join(_STRICT_SCRIPT_SOURCES)
    else:
        external_scripts = (
            "https://cdnjs.cloudflare.com https://code.jquery.com https://cdn.jsdelivr.net "
            "https://unpkg.com https://www.gstatic.com"
        )
    script_src = f"'self' {nonce_directive} {script_hashes} {cdn_origin} {external_scripts}".strip()
    style_hosts = f"{cdn_origin} https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://fonts.googleapis.com https://unpkg.com https://www.gstatic.com"
    if strict and nonce_directive:
        # Candidate policy: every app-authored <style> carries the nonce (enforced by
        # tests/unit/test_frontend_assets.py), so <style> elements no longer need 'unsafe-inline'.
        # style="" attributes cannot be nonced, hence the separate style-src-attr below.
        style_src = f"'self' {nonce_directive} {style_hosts}".strip()
    else:
        style_src = f"'self' 'unsafe-inline' {style_hosts}".strip()

    # Iframe embeds (Power BI, Tableau Public) - keep in sync with embed_content allowlists
    _frame_hosts = " ".join(
        f"https://{d}" for d in (*POWERBI_EMBED_DOMAINS, *TABLEAU_EMBED_DOMAINS)
    )
    frame_src = f"'self' {_frame_hosts}".strip()

    extra_img = " ".join(_csp_extra_sources("CSP_IMG_SRC_EXTRA"))
    if strict:
        img_src = f"'self' data: blob: {cdn_origin} {' '.join(_STRICT_IMG_SOURCES)} {extra_img}"
    else:
        img_src = f"'self' data: blob: https: {extra_img}"
    extra_connect = " ".join(_csp_extra_sources("CSP_CONNECT_SRC_EXTRA"))
    connect_src = (
        f"'self' {cdn_origin} https://unpkg.com https://www.gstatic.com https://cdn.jsdelivr.net "
        f"https://cdnjs.cloudflare.com https://nominatim.openstreetmap.org https://ipapi.co "
        f"https://api.mapbox.com {extra_connect}"
    )

    directives = [
        "default-src 'self'",
        f"script-src {script_src}",
        f"style-src {style_src}",
        *(["style-src-attr 'unsafe-inline'"] if strict and nonce_directive else []),
        f"img-src {img_src}",
        f"font-src 'self' data: {cdn_origin} https://cdnjs.cloudflare.com https://fonts.gstatic.com",
        f"connect-src {connect_src}",
        f"frame-src {frame_src}",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ]
    if request.is_secure:
        directives.append("upgrade-insecure-requests")
    return "; ".join(" ".join(d.split()) for d in directives)


def init_security_headers(app):
    """Initialize security headers middleware."""
    app.after_request(add_security_headers)
