# ========== File: app/routes/public.py ==========
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

from flask import Blueprint, render_template, redirect, url_for, request, flash, current_app, abort, jsonify, make_response, send_file
from werkzeug.exceptions import HTTPException
from app.models import db, Resource, SubmittedDocument
from app.services.documents import public_access
from sqlalchemy import text
import os
from datetime import datetime
from app.utils.common.datetime_helpers import utcnow
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_error
from app.services.platform import storage_service as storage

from app.services.forms.processing_service import slugify_age_group

bp = Blueprint("public", __name__)

THUMBNAIL_SUBFOLDER_NAME = 'thumbnails'
_PDF_THUMB_MAX_BYTES = 25 * 1024 * 1024
_PDF_THUMB_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_PDF_THUMB_LOCK = Lock()
_PDF_THUMB_MAX_ENTRIES = 128

_ALLOWED_PLUGIN_HOSTS = frozenset({'chatgpt.com', 'www.chatgpt.com'})


def _plugin_redirect_url() -> str:
    """Return a validated ChatGPT plugin listing URL from app config, or abort 404."""
    url = (current_app.config.get('CHATGPT_PLUGIN_URL') or '').strip()
    if not url:
        abort(404)
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or host not in _ALLOWED_PLUGIN_HOSTS:
        current_app.logger.error('Invalid CHATGPT_PLUGIN_URL configured: %s', url)
        abort(404)
    return url

# =================== RESOURCE DOWNLOAD ROUTES ===================
# These routes allow public access to resources without API key

@bp.route("/resources/download/<int:resource_id>/<language>", methods=["GET"])
def download_resource_file(resource_id, language):
    """Download a resource file in a specific language."""
    resource = Resource.query.get_or_404(resource_id)
    translation = resource.get_translation(language)

    if not translation or not translation.file_relative_path:
        target = translation.public_external_url if translation else None
        if target:
            return redirect(target)
        current_app.logger.error(f"Public download (doc): No file path for resource ID {resource_id} in language {language}")
        abort(404, description="Document file not found for this resource.")

    if not storage.exists(storage.RESOURCES, translation.file_relative_path):
        current_app.logger.error(f"Public download (doc): File not found for ID {resource_id}")
        abort(404)

    mimetype = 'application/pdf' if translation.filename.lower().endswith('.pdf') else None
    response = storage.stream_response(
        storage.RESOURCES, translation.file_relative_path,
        filename=translation.filename, mimetype=mimetype, as_attachment=False,
    )

    if translation.filename.lower().endswith('.pdf'):
        response.headers['Accept-Ranges'] = 'bytes'
        allowed_origins = current_app.config.get('CORS_ALLOWED_ORIGINS') or []
        request_origin = request.headers.get('Origin', '')
        if request_origin and (allowed_origins == '*' or request_origin in allowed_origins):
            response.headers['Access-Control-Allow-Origin'] = request_origin
            response.headers['Vary'] = 'Origin'
        else:
            # Public, unauthenticated document (pdf.js / Power BI embeds). ``*`` is only safe because
            # this route never sends Access-Control-Allow-Credentials and sets no cookies.
            response.headers['Access-Control-Allow-Origin'] = '*'
        response.headers['Access-Control-Allow-Headers'] = 'Range'
        response.headers['Access-Control-Expose-Headers'] = 'Accept-Ranges, Content-Encoding, Content-Length, Content-Range'

    return response

@bp.route("/resources/thumbnail/<int:resource_id>/<language>", methods=["GET"])
def download_resource_thumbnail(resource_id, language):
    """Download a resource thumbnail in a specific language with fallback to English."""
    resource = Resource.query.get_or_404(resource_id)
    translation = resource.get_translation(language)

    # If requested language doesn't have thumbnail, try English fallback
    if (not translation or not translation.thumbnail_relative_path) and language != 'en':
        current_app.logger.info(f"Public download (thumb): No thumbnail for resource ID {resource_id} in {language}, trying English fallback")
        translation = resource.get_translation('en')

    if not translation or not translation.thumbnail_relative_path:
        current_app.logger.warning(f"Public download (thumb): No thumbnail path for resource ID {resource_id} in language {language} or English fallback")
        abort(404, description="Thumbnail not found for this resource.")

    if not storage.exists(storage.RESOURCES, translation.thumbnail_relative_path):
        current_app.logger.error(f"Public download (thumb): Thumbnail not found for ID {resource_id}")
        abort(404)

    return storage.stream_response(
        storage.RESOURCES, translation.thumbnail_relative_path,
        filename=os.path.basename(translation.thumbnail_relative_path),
        as_attachment=False,
    )

# =================== PUBLIC DOCUMENT THUMBNAILS ===================
# Serve document thumbnails publicly for approved public documents

def _public_document_or_404(identifier) -> SubmittedDocument:
    document = public_access.find_document(identifier)
    if document is None or not public_access.is_publicly_displayable(document):
        abort(404)
    return document


def _stream_public_thumbnail(document: SubmittedDocument):
    stored = _stored_thumbnail_response(document)
    if stored is not None:
        return stored
    jpeg = _pdf_first_page_jpeg(document)
    if not jpeg:
        abort(404)
    response = make_response(jpeg)
    response.headers["Content-Type"] = "image/jpeg"
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


def _stored_thumbnail_response(document: SubmittedDocument):
    if not document.thumbnail_relative_path:
        return None
    thumb_cat = storage.submitted_document_rel_storage_category(document.thumbnail_relative_path)
    if not storage.exists(thumb_cat, document.thumbnail_relative_path):
        return None
    return storage.stream_response(
        thumb_cat, document.thumbnail_relative_path,
        filename=os.path.basename(document.thumbnail_relative_path),
        as_attachment=False,
    )


def _pdf_first_page_jpeg(document: SubmittedDocument) -> bytes | None:
    """First page of a public PDF that has no stored thumbnail."""
    if not (document.filename or "").lower().endswith(".pdf"):
        return None
    cache_key = f"{document.public_id}:{document.storage_path}"
    with _PDF_THUMB_LOCK:
        cached = _PDF_THUMB_CACHE.get(cache_key)
        if cached is not None:
            _PDF_THUMB_CACHE.move_to_end(cache_key)
            return cached
    pdf_bytes = _submitted_pdf_bytes(document)
    if not pdf_bytes:
        return None
    jpeg = _render_pdf_jpeg(pdf_bytes)
    if not jpeg:
        return None
    with _PDF_THUMB_LOCK:
        _PDF_THUMB_CACHE[cache_key] = jpeg
        _PDF_THUMB_CACHE.move_to_end(cache_key)
        while len(_PDF_THUMB_CACHE) > _PDF_THUMB_MAX_ENTRIES:
            _PDF_THUMB_CACHE.popitem(last=False)
    return jpeg


def _submitted_pdf_bytes(document: SubmittedDocument) -> bytes | None:
    storage_path = (document.storage_path or "").strip()
    if not storage_path or not storage.submitted_source_exists(storage_path):
        _materialize_public_fdrs_file(document)
        storage_path = (document.storage_path or "").strip()
    if not storage_path or not storage.submitted_source_exists(storage_path):
        return None
    local_path, is_temp = storage.local_path_for_submitted_document_processing(storage_path)
    if not local_path:
        return None
    try:
        size = os.path.getsize(local_path)
        if size <= 0 or size > _PDF_THUMB_MAX_BYTES:
            return None
        with open(local_path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        current_app.logger.warning("Public PDF thumbnail read failed: %s", exc)
        return None
    finally:
        if is_temp:
            with suppress(OSError):
                os.remove(local_path)


def _render_pdf_jpeg(pdf_bytes: bytes) -> bytes | None:
    try:
        import fitz
    except ImportError:
        current_app.logger.warning("Public PDF thumbnail skipped: PyMuPDF is not installed")
        return None
    doc = None
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        if doc.page_count < 1:
            return None
        page = doc.load_page(0)
        if page.rect.width <= 0:
            return None
        zoom = min(280.0 / float(page.rect.width), 2.5)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("jpeg", jpg_quality=82)
    except Exception as exc:
        current_app.logger.warning("Public PDF thumbnail render failed: %s", exc)
        return None
    finally:
        if doc is not None:
            with suppress(Exception):
                doc.close()


def _materialize_public_fdrs_file(document: SubmittedDocument) -> None:
    """Fetch a public FDRS file that admin download would materialize on demand."""
    if not getattr(document, "fdrs_import_key", None) and not (document.source_url or "").strip():
        return
    try:
        manager = getattr(current_app, "plugin_manager", None)
        if manager is not None:
            manager.materialize_document(document)
    except Exception as exc:
        current_app.logger.warning(
            "Public display could not fetch FDRS file for document %s: %s",
            getattr(document, "id", None),
            exc,
        )


def _stream_public_display(document: SubmittedDocument):
    """Serve an approved public document inline.

    Cover images and FDRS files (PDF and other safe types) share this URL.
    HTML, SVG, and script types are forced to download by the storage layer.
    The path resolver matches admin download, including a one-time FDRS fetch
    when the row is public but the bytes are not stored yet.
    """
    storage_path = (document.storage_path or "").strip()
    if not storage_path or not storage.submitted_source_exists(storage_path):
        _materialize_public_fdrs_file(document)
        storage_path = (document.storage_path or "").strip()
    if not storage_path or not storage.submitted_source_exists(storage_path):
        abort(404)
    try:
        return storage.stream_submitted_document_response(
            storage_path,
            filename=document.filename or "document",
            as_attachment=False,
        )
    except HTTPException:
        raise
    except Exception as exc:
        current_app.logger.error(
            "Error displaying public document %s: %s",
            getattr(document, "public_id", None),
            exc,
            exc_info=True,
        )
        abort(404)


@bp.route("/documents/thumbnail/<uuid:public_id>", methods=["GET"])
def download_document_thumbnail_by_public_id(public_id):
    """Serve a public thumbnail for an approved public document (opaque id)."""
    return _stream_public_thumbnail(_public_document_or_404(public_id))


@bp.route("/documents/thumbnail/<int:doc_id>", methods=["GET"])
def download_document_thumbnail_public(doc_id):
    """Serve a public thumbnail by legacy integer id (deprecated; same visibility policy)."""
    return _stream_public_thumbnail(_public_document_or_404(doc_id))


# =================== PUBLIC DOCUMENT DISPLAY ===================

@bp.route("/documents/display/<uuid:public_id>", methods=["GET"])
def display_document_file_by_public_id(public_id):
    """Serve an approved public document inline (opaque id)."""
    return _stream_public_display(_public_document_or_404(public_id))


@bp.route("/documents/display/<int:doc_id>", methods=["GET"])
def display_document_file_public(doc_id):
    """Serve an approved public document by legacy integer id (deprecated; same visibility policy)."""
    return _stream_public_display(_public_document_or_404(doc_id))

# =================== LEGACY URL REDIRECTS ===================

@bp.route("/form/<uuid:public_token>", methods=["GET"])
def legacy_public_form_redirect(public_token):
    """Backward-compatible redirect for old public form URLs."""
    return redirect(url_for("forms.fill_public_form", public_token=public_token), code=302)


@bp.route("/public_submission_success/<int:submission_id>", methods=["GET"])
def legacy_public_submission_success_redirect(submission_id):
    """Retired integer success URL. Always 404 so ids cannot be enumerated."""
    abort(404)


@bp.route("/public_documents/download/<int:document_id>", methods=["GET"])
def legacy_public_document_download_redirect(document_id):
    """Backward-compatible redirect for old public document download URLs.

    The integer id is only honoured when the document is publicly downloadable, and the
    redirect target is the opaque-id URL so the integer never propagates further.
    """
    document = public_access.find_document(document_id)
    if document is None or not public_access.is_publicly_downloadable(document):
        abort(404)
    return redirect(public_access.public_document_download_url(document), code=302)


@bp.route("/landing", methods=["GET"])
def landing_page():
    """Public landing page introducing the platform and its features."""
    return render_template("public/landing.html", current_year=utcnow().year)


@bp.route("/gpt", methods=["GET"])
@bp.route("/assistant", methods=["GET"])
def plugin_redirect():
    """Short public link to the IFRC Network Databank ChatGPT plugin."""
    return redirect(_plugin_redirect_url(), code=302)


def _render_public_markdown(rel_path: str, endpoint: str):
    """Render a public markdown page with the shared privacy layout."""
    from app.services.documentation import service as docs

    root = docs.docs_root()
    file_path = Path(root) / rel_path
    if not file_path.is_file():
        current_app.logger.error("Missing public markdown: %s", file_path)
        abort(404)

    page_url = url_for(endpoint)
    content_html = docs.render_markdown_file(
        root=Path(root),
        file_path=file_path,
        current_rel=rel_path,
        doc_url_builder=lambda _rel: page_url,
        asset_url_builder=lambda _rel: page_url,
    )
    return render_template(
        "public/privacy.html",
        page_title=docs.extract_page_title(file_path),
        content_html=content_html,
        current_year=utcnow().year,
    )


@bp.route("/privacy", methods=["GET"])
@bp.route("/privacy-policy", methods=["GET"])
def privacy_policy():
    """Public privacy policy for the portal, public API, and MCP integrations."""
    return _render_public_markdown("public/privacy-policy.md", "public.privacy_policy")


@bp.route("/terms", methods=["GET"])
@bp.route("/terms-of-use", methods=["GET"])
def terms_of_use():
    """Public terms of use for the public API, MCP endpoint, and ChatGPT plugin."""
    return _render_public_markdown("public/terms.md", "public.terms_of_use")


@bp.route("/support", methods=["GET"])
def public_support():
    """Public support contact for the public API, MCP endpoint, and ChatGPT plugin."""
    return _render_public_markdown("public/support.md", "public.public_support")


@bp.route("/.well-known/openai-apps-challenge", methods=["GET"])
def openai_apps_challenge():
    """Serve the ChatGPT plugin domain-verification token as plain text."""
    token = (
        current_app.config.get("OPENAI_APPS_CHALLENGE")
        or os.environ.get("OPENAI_APPS_CHALLENGE")
        or ""
    ).strip()
    if not token:
        abort(404)
    response = make_response(token)
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    return response


def _chatgpt_review_demo_video_path() -> Path:
    """Return the gitignored review-demo MP4 path."""
    configured = (current_app.config.get("CHATGPT_PLUGIN_REVIEW_DEMO_PATH") or "").strip()
    if configured:
        return Path(configured)
    return Path(current_app.instance_path) / "chatgpt-plugin" / "review-demo.mp4"


@bp.route("/chatgpt-plugin/review-demo.mp4", methods=["GET", "HEAD"])
def chatgpt_plugin_review_demo():
    """Serve the ChatGPT plugin review walkthrough without login."""
    video_path = _chatgpt_review_demo_video_path()
    if not video_path.is_file():
        abort(404)
    response = send_file(
        video_path,
        mimetype="video/mp4",
        as_attachment=False,
        download_name="ifrc-network-databank-review-demo.mp4",
        conditional=True,
        max_age=3600,
    )
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@bp.route("/health", methods=["GET"])
def health_check():
    """Simple health check endpoint for Fly.io and load balancers.

    Returns 200 OK if the application is healthy.
    This is a lightweight endpoint that should respond quickly.
    Optionally checks database connectivity if DB_CHECK=true.
    """
    try:
        # Basic health check - just return OK immediately
        # This ensures the health check responds quickly even under load
        health_status = {
            "status": "healthy",
            "timestamp": utcnow().isoformat(),
            "service": "backoffice-databank"
        }

        # Optional: Check database connectivity (can be enabled via env var)
        # By default, this is disabled to keep health checks fast
        db_check_enabled = str(os.environ.get('HEALTH_CHECK_DB', 'false')).strip().lower() == 'true'
        if db_check_enabled:
            try:
                # Simple database connectivity check with timeout
                # Use a very simple query that should complete quickly
                db.session.execute(text('SELECT 1'))
                # Read-only probe: nothing to flush/commit (the scoped session is removed at request teardown).
                health_status["database"] = "connected"
            except Exception as db_error:
                # Log but don't fail the health check unless critical
                current_app.logger.warning(f"Health check: Database connectivity issue: {db_error}")
                health_status["database"] = "error"
                # Only mark as degraded, not unhealthy, to avoid cascading failures
                health_status["status"] = "degraded"
                # OPS-5: opt in to a non-200 on DB failure (prefer /health/ready for probes).
                if str(os.environ.get('HEALTH_FAIL_ON_DB_ERROR', 'false')).strip().lower() == 'true':
                    health_status["status"] = "unhealthy"

        status_code = 200 if health_status["status"] in ["healthy", "degraded"] else 503
        return jsonify(health_status), status_code

    except Exception as e:
        # Log the error but still return a response
        current_app.logger.error(f"Health check failed: {e}", exc_info=True)
        ts = utcnow().isoformat()
        return json_error(GENERIC_ERROR_MESSAGE, 503, health_status="unhealthy", timestamp=ts)


@bp.route("/health/live", methods=["GET", "HEAD"])
def health_live():
    """Liveness probe: process is up and serving. No DB/Redis I/O (OPS-5)."""
    from app.services.monitoring.health import liveness_payload

    return jsonify(liveness_payload(current_app)), 200


@bp.route("/health/ready", methods=["GET", "HEAD"])
def health_ready():
    """Readiness probe: DB (and Redis when configured) must answer; 503 otherwise (OPS-5).

    Reports ``git_sha`` so a deploy smoke test can confirm the new image is the one serving.
    """
    from app.services.monitoring.health import readiness_report

    report = readiness_report(current_app, db.session)
    if not report["ok"]:
        current_app.logger.warning("Readiness check failed: %s", report["checks"])
    body = {k: v for k, v in report.items() if k != "ok"}
    body["timestamp"] = utcnow().isoformat()
    body["service"] = "backoffice-databank"
    return jsonify(body), (200 if report["ok"] else 503)
