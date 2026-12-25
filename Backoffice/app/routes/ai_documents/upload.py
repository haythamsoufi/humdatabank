"""
AI Document upload, reprocess, and background processing pipeline routes.
"""

import os
import logging
import threading
import time
from datetime import timedelta
from typing import Callable, Dict, Any, Optional

from flask import request, current_app
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from sqlalchemy import or_, null

from app.extensions import db, limiter
from app.models import AIDocument, AIDocumentChunk, AIEmbedding, Country
from app.services.ai.documents.processor import (
    AIDocumentProcessor,
    DocumentProcessingError,
    enforce_chunk_cap,
    is_ocr_available,
)
from app.services.ai.documents.chunking import AIChunkingService, drop_empty_chunks
from app.services.ai.documents.metadata import enrich_document_metadata, classify_chunk_semantic_type, build_heading_hierarchy, truncate_section_title, sanitize_chunk_content_for_fts
from app.services.ai.documents.embedding import AIEmbeddingService, EmbeddingError
from app.services.ai.documents.vector_store import AIVectorStore
from app.utils.common.datetime_helpers import utcnow
from app.routes.admin.shared import admin_required, permission_required_any
from app.utils.forms.advanced_validation import AdvancedValidator
from app.utils.files.file_scanning import check_upload_safe
from app.utils.api.api_helpers import GENERIC_ERROR_MESSAGE
from app.utils.api.api_responses import json_accepted, json_bad_request, json_forbidden, json_not_found, json_ok, json_server_error
from app.services.platform import storage_service as _storage

from . import ai_docs_bp
from .helpers import (
    MAX_AI_DOCUMENT_SIZE,
    AI_DOCUMENTS_MANAGE_PERMISSIONS,
    _can_manage_ai_documents,
    _ai_doc_source_ready,
    _ai_doc_storage_delete,
    _try_claim_inflight_document,
    _release_inflight_document,
    _summarize_processing_error,
    _validate_ifrc_fetch_url,
    _download_ifrc_document,
)

logger = logging.getLogger(__name__)


# In-memory current step during sync (status endpoint reads this; no DB column)
_document_processing_stage: Dict[int, str] = {}


def get_document_processing_stage(document_id: int) -> Optional[str]:
    """Return current processing step for document_id if processing in this process."""
    return _document_processing_stage.get(document_id)


def get_document_processing_stage_from_db(document_id: int) -> Optional[str]:
    """Return persisted processing stage from the database (cross-worker safe)."""
    try:
        doc = AIDocument.query.get(int(document_id))
        if doc and getattr(doc, "processing_stage", None):
            return str(doc.processing_stage)
    except Exception as e:
        logger.debug("get_document_processing_stage_from_db failed: %s", e)
    return None


def _mark_processing_stage(document_id: int, stage: str) -> None:
    """Persist granular stage in-memory (same worker) and in the DB (any worker)."""
    _document_processing_stage[int(document_id)] = stage
    try:
        doc = AIDocument.query.get(int(document_id))
        if doc:
            doc.processing_stage = stage
            doc.processing_heartbeat_at = utcnow()
            db.session.commit()
    except Exception as e:
        logger.debug("_mark_processing_stage failed for doc %s: %s", document_id, e)
        try:
            db.session.rollback()
        except Exception:
            pass


def _clear_processing_stage(document_id: int) -> None:
    _document_processing_stage.pop(int(document_id), None)
    try:
        doc = AIDocument.query.get(int(document_id))
        if doc:
            doc.processing_stage = None
            db.session.commit()
    except Exception as e:
        logger.debug("_clear_processing_stage failed for doc %s: %s", document_id, e)
        try:
            db.session.rollback()
        except Exception:
            pass


def _duplicate_payload(existing_id, *, caller_may_read: bool) -> Dict[str, Any]:
    """Response fields for an upload whose content hash already exists (SEC-14).

    The existing document's id is only revealed to callers who may read it; anyone else gets
    the same neutral "already exists" success without learning which (private) record matched.
    """
    payload: Dict[str, Any] = {'message': 'Document already exists', 'duplicate': True}
    if caller_may_read and existing_id is not None:
        payload['document_id'] = existing_id
    return payload


def _duplicate_upload_payload(existing) -> Dict[str, Any]:
    from app.services.ai.documents.access import can_read_ai_document

    try:
        may_read = bool(_can_manage_ai_documents() or can_read_ai_document(current_user, existing))
    except Exception as exc:
        logger.debug("duplicate upload visibility check failed (treating as not readable): %s", exc)
        may_read = False
    return _duplicate_payload(getattr(existing, 'id', None), caller_may_read=may_read)


@ai_docs_bp.route('/upload', methods=['POST'])
@admin_required
@permission_required_any(*AI_DOCUMENTS_MANAGE_PERMISSIONS)
@limiter.limit("10 per minute")
def upload_document():
    """
    Upload and process a document for AI search.

    Accepts multipart/form-data with:
    - file: Document file (PDF, Word, Excel, etc.)
    - title: Optional title (defaults to filename)
    - is_public: Boolean - whether document is readable by other users (admin only)
    - allowed_roles: Optional comma-separated role codes restricting who may read a public document
    - searchable: Boolean - whether to enable AI search

    Returns:
        JSON with document ID and processing status
    """
    try:
        if 'file' not in request.files:
            return json_bad_request('No file provided')

        file = request.files['file']
        if file.filename == '':
            return json_bad_request('No file selected')

        title = request.form.get('title', '').strip() or file.filename
        is_public = request.form.get('is_public', 'false').lower() == 'true'
        searchable = request.form.get('searchable', 'true').lower() == 'true'

        from app.services.organization.authorization_service import AuthorizationService
        if is_public and not AuthorizationService.is_admin(current_user):
            return json_forbidden('Only admins can create public documents')

        from app.services.ai.documents.access import normalize_allowed_roles

        roles_ok, allowed_roles = normalize_allowed_roles(request.form.get('allowed_roles'))
        if not roles_ok:
            return json_bad_request('allowed_roles must be a comma-separated list of role codes')
        if allowed_roles is not None and not AuthorizationService.is_admin(current_user):
            return json_forbidden('Only admins can restrict documents by role')

        processor = AIDocumentProcessor()

        if not processor.is_supported_file(file.filename):
            return json_bad_request(f'Unsupported file type. Supported: {", ".join(processor.SUPPORTED_TYPES.keys())}')

        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)

        if file_size > MAX_AI_DOCUMENT_SIZE:
            return json_bad_request(f'File too large. Maximum size is {MAX_AI_DOCUMENT_SIZE // (1024*1024)}MB')

        file_ext = os.path.splitext(file.filename)[1].lower() if file.filename else ''
        if file_ext:
            mime_valid, detected_mime = AdvancedValidator.validate_mime_type(file, [file_ext])
            if not mime_valid:
                logger.warning(f"MIME type mismatch for {file.filename}: expected {file_ext}, detected {detected_mime}")
                return json_bad_request(f'File content does not match extension. Detected type: {detected_mime or "unknown"}')

        # Malware scan before anything is persisted (fails closed outside DEBUG; see SEC-2).
        scan_error = check_upload_safe(file, label=file.filename)
        if scan_error:
            return json_bad_request(scan_error)

        filename = secure_filename(file.filename)
        rel_path = f"temp_{utcnow().timestamp()}_{filename}"
        _storage.upload(_storage.AI_DOCUMENTS, rel_path, file)
        temp_path = _storage.get_absolute_path(_storage.AI_DOCUMENTS, rel_path)

        try:
            content_hash = processor.calculate_content_hash(temp_path)

            existing = AIDocument.query.filter_by(content_hash=content_hash).first()
            if existing:
                os.remove(temp_path)
                return json_ok(**_duplicate_upload_payload(existing))

            file_type = processor.get_file_type(filename)
            file_size = os.path.getsize(temp_path)

            detected_country_id = None
            detected_country_name = None
            detected_countries = []
            detected_scope = None
            try:
                from app.services.ai.documents.country_detection import detect_countries

                det = detect_countries(filename=filename, title=title, text=None)
                detected_country_id = det.primary_country_id
                detected_country_name = det.primary_country_name
                detected_countries = det.countries
                detected_scope = det.scope
            except Exception as e:
                logger.debug("country detection failed: %s", e)
                detected_country_id, detected_country_name = None, None

            doc = AIDocument(
                title=title,
                filename=filename,
                file_type=file_type,
                file_size_bytes=file_size,
                storage_path=rel_path,
                content_hash=content_hash,
                processing_status='pending',
                user_id=current_user.id,
                is_public=is_public,
                allowed_roles=allowed_roles,
                searchable=searchable,
                country_id=detected_country_id,
                country_name=detected_country_name,
                geographic_scope=detected_scope,
            )
            db.session.add(doc)
            db.session.flush()

            if detected_countries:
                from app.models import Country as CountryModel
                for cid, _cname in detected_countries:
                    c = db.session.get(CountryModel, cid)
                    if c and c not in doc.countries:
                        doc.countries.append(c)

            db.session.commit()
            document_id = doc.id
            _run_import_process_in_thread(
                current_app._get_current_object(),
                document_id,
                temp_path,
                filename,
                cleanup_temp=False,
                clear_storage_path=False,
            )
            return json_accepted(
                document_id=document_id,
                status='processing',
                message='Upload started; poll document status for progress.',
            )

        except Exception as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

    except Exception as e:
        logger.error(f"Document upload error: {e}", exc_info=True)
        return json_server_error(GENERIC_ERROR_MESSAGE)


@ai_docs_bp.route('/<int:document_id>/reprocess', methods=['POST'])
@login_required
@limiter.limit("5 per minute")
def reprocess_document(document_id: int):
    """Reprocess a document (re-chunk and re-embed)."""
    try:
        doc = AIDocument.query.get_or_404(document_id)

        if not _can_manage_ai_documents():
            if doc.user_id != current_user.id:
                return json_forbidden('Access denied')

        # BE-5: do NOT flip the row to "pending" until every precondition below (source file
        # resolvable) has passed; the early 404 returns used to leave it "pending" forever.
        previous_status = doc.processing_status
        previous_error = doc.processing_error

        temp_path = None
        file_path = None
        filename = doc.filename or 'document'

        temp_from_submitted = None
        resolve_file = None
        if doc.source_url:
            source_url = doc.source_url

            def resolve_file():
                # Runs on the background thread — the network download is the slow part
                # this route should not block on, so it's deferred here instead of running
                # inline before the 202 response.
                downloaded_temp_path, downloaded_filename, file_size, content_hash, file_type = (
                    _download_ifrc_document(source_url)
                )
                fresh_doc = AIDocument.query.get(int(document_id))
                if fresh_doc:
                    fresh_doc.file_size_bytes = file_size
                    fresh_doc.content_hash = content_hash
                    fresh_doc.file_type = file_type
                    fresh_doc.filename = downloaded_filename
                    db.session.commit()
                return downloaded_temp_path, downloaded_temp_path, downloaded_filename, True
        else:
            if not doc.storage_path or not _ai_doc_source_ready(doc):
                return json_not_found('Source file not found')
            if getattr(doc, "submitted_document_id", None):
                lp, is_temp = _storage.local_path_for_submitted_document_processing(doc.storage_path)
                if not lp:
                    return json_not_found('Source file not found')
                file_path = lp
                if is_temp:
                    temp_from_submitted = lp
            elif os.path.isabs(doc.storage_path):
                file_path = doc.storage_path
            else:
                file_path = _storage.get_absolute_path(_storage.AI_DOCUMENTS, doc.storage_path)

        try:
            doc.processing_status = 'pending'
            doc.processing_error = None
            db.session.commit()
            start_single_document_processing(
                current_app._get_current_object(),
                document_id,
                file_path=file_path,
                filename=filename,
                temp_path=temp_path,
                temp_from_submitted=temp_from_submitted,
                clear_storage_path=False,
                resolve_file=resolve_file,
            )
        except Exception:
            # The worker never started: put the row back rather than leaving it "pending".
            try:
                db.session.rollback()
                doc_again = AIDocument.query.get(document_id)
                if doc_again is not None and str(getattr(doc_again.processing_status, 'value', doc_again.processing_status)) == 'pending':
                    doc_again.processing_status = previous_status
                    doc_again.processing_error = previous_error
                    db.session.commit()
            except Exception as restore_err:
                logger.warning("Could not restore status for document %s: %s", document_id, restore_err)
                db.session.rollback()
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            if temp_from_submitted and os.path.exists(temp_from_submitted):
                try:
                    os.remove(temp_from_submitted)
                except OSError:
                    pass
            raise

        return json_accepted(
            document_id=document_id,
            status='processing',
            message='Reprocess started; poll document status for progress.',
        )

    except Exception as e:
        logger.error(f"Reprocess document error: {e}", exc_info=True)
        return json_server_error(GENERIC_ERROR_MESSAGE)


# ---------------------------------------------------------------------------
# Background processing pipeline
# ---------------------------------------------------------------------------


def _run_import_process_in_thread(
    app,
    document_id: int,
    file_path: str,
    filename: str,
    *,
    cleanup_temp: bool = True,
    clear_storage_path: bool = True,
):
    """
    Run _process_document_sync in a background thread with app context.
    - cleanup_temp: remove file_path after processing (use True for IFRC import temp files).
    - clear_storage_path: set doc.storage_path = None after processing (use True for URL-only IFRC docs).
    """
    def run():
        with app.app_context():
            try:
                doc = AIDocument.query.get(document_id)
                if not doc:
                    return
                try:
                    _process_document_sync(document_id, file_path, filename)
                except Exception as e:
                    logger.error(f"Background process failed: {e}", exc_info=True)
                    try:
                        db.session.rollback()
                    except Exception as rb_e:
                        logger.debug("Rollback after process failure: %s", rb_e)
                    try:
                        doc2 = AIDocument.query.get(document_id)
                        if doc2:
                            doc2.processing_status = 'failed'
                            doc2.processing_error = GENERIC_ERROR_MESSAGE
                            db.session.commit()
                    except Exception as update_e:
                        logger.debug("Status update after process failure: %s", update_e)
                        db.session.rollback()
            finally:
                if cleanup_temp and file_path and os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except OSError as e:
                        logger.warning(f"Could not remove temp file {file_path}: {e}")
                if clear_storage_path:
                    try:
                        doc = AIDocument.query.get(document_id)
                        if doc:
                            doc.storage_path = None
                            db.session.commit()
                    except Exception as e:
                        logger.error(f"Cleanup error: {e}", exc_info=True)

    t = threading.Thread(target=run, daemon=False, name=f"ai-doc-upload-{document_id}")
    t.start()


def start_single_document_processing(
    app,
    document_id: int,
    *,
    file_path: Optional[str] = None,
    filename: Optional[str] = None,
    temp_path: Optional[str] = None,
    temp_from_submitted: Optional[str] = None,
    clear_storage_path: bool = False,
    pre_clear_chunks: bool = False,
    resolve_file: Optional[Callable[[], tuple]] = None,
) -> None:
    """
    Run document reprocessing in a background thread (non-blocking HTTP response).

    Pass file_path/filename directly when the source is already resolved (a local
    file). Pass resolve_file instead to defer resolution onto the background thread
    too — e.g. a source_url network download — so the request returns immediately
    either way. resolve_file is a zero-arg callable, invoked inside this thread's own
    app context, that must return (file_path, temp_path, filename, clear_storage_path);
    those four override whatever was passed in the matching keyword arguments above.
    """
    ctx = {
        "file_path": file_path,
        "filename": filename,
        "temp_path": temp_path,
        "clear_storage_path": clear_storage_path,
    }

    def run():
        with app.app_context():
            try:
                if resolve_file is not None:
                    try:
                        resolved_path, resolved_temp, resolved_name, resolved_clear = resolve_file()
                    except Exception as resolve_err:
                        logger.error(
                            "Background file resolution failed for doc %s: %s",
                            document_id, resolve_err, exc_info=True,
                        )
                        try:
                            doc2 = AIDocument.query.get(int(document_id))
                            if doc2:
                                doc2.processing_status = "failed"
                                doc2.processing_error = _summarize_processing_error(resolve_err)
                                db.session.commit()
                        except Exception as update_e:
                            logger.debug("Status update after resolve failure: %s", update_e)
                            db.session.rollback()
                        return
                    ctx["file_path"] = resolved_path
                    ctx["temp_path"] = resolved_temp
                    ctx["filename"] = resolved_name or ctx["filename"]
                    ctx["clear_storage_path"] = resolved_clear

                if pre_clear_chunks:
                    from app.models import AIDocumentChunk, AIEmbedding

                    AIDocumentChunk.query.filter_by(document_id=int(document_id)).delete()
                    AIEmbedding.query.filter_by(document_id=int(document_id)).delete()
                    doc = AIDocument.query.get(int(document_id))
                    if doc:
                        doc.total_chunks = 0
                        doc.total_embeddings = 0
                        db.session.commit()
                _process_document_sync(int(document_id), ctx["file_path"], ctx["filename"])
            except Exception as e:
                logger.error("Background reprocess failed: %s", e, exc_info=True)
                try:
                    db.session.rollback()
                except Exception as rb_e:
                    logger.debug("Rollback after reprocess failure: %s", rb_e)
                try:
                    doc2 = AIDocument.query.get(int(document_id))
                    if doc2:
                        doc2.processing_status = "failed"
                        doc2.processing_error = GENERIC_ERROR_MESSAGE
                        db.session.commit()
                except Exception as update_e:
                    logger.debug("Status update after reprocess failure: %s", update_e)
                    db.session.rollback()
            finally:
                for path in (ctx["temp_path"], temp_from_submitted):
                    if path and os.path.exists(path):
                        try:
                            os.remove(path)
                        except OSError as e:
                            logger.warning("Could not remove temp file %s: %s", path, e)
                if ctx["clear_storage_path"]:
                    try:
                        doc = AIDocument.query.get(int(document_id))
                        if doc:
                            doc.storage_path = None
                            db.session.commit()
                    except Exception as e:
                        logger.debug("Clear storage_path after reprocess failed: %s", e)

    t = threading.Thread(target=run, daemon=False, name=f"ai-doc-reprocess-{document_id}")
    t.start()


def _apply_country_detection_to_doc(doc: AIDocument, extracted: dict | None, document_id: int) -> None:
    """
    Run country detection from extracted content and update doc's country_id, country_name,
    geographic_scope, and ai_document_countries M2M. Used by processing and by redetect-country.
    """
    if not isinstance(extracted, dict):
        return
    try:
        linked_country = None
        try:
            if getattr(doc, "submitted_document", None):
                linked_country = getattr(doc.submitted_document, "document_country", None)
        except Exception as e:
            logger.debug("Linked country lookup failed: %s", e)
            linked_country = None

        if linked_country and getattr(linked_country, "id", None):
            logger.info(
                "Country detection bypassed for AI document %s due to linked submitted country id=%s name=%r (existing_scope=%r)",
                document_id,
                int(getattr(linked_country, "id", 0) or 0),
                getattr(linked_country, "name", None),
                getattr(doc, "geographic_scope", None),
            )
            doc.country_id = int(linked_country.id)
            doc.country_name = getattr(linked_country, "name", None)
            if linked_country not in doc.countries:
                doc.countries.append(linked_country)
        else:
            from app.services.ai.documents.country_detection import (
                detect_countries,
                strip_ns_org_references,
            )

            detection_text = extracted.get("text") if isinstance(extracted, dict) else None
            detection_mode = "full_text"
            _src_for_ifrc = str(getattr(doc, "source_url", "") or "").strip()
            is_ifrc_source = bool(_src_for_ifrc) and bool(_validate_ifrc_fetch_url(_src_for_ifrc)[0])
            try:
                if is_ifrc_source and isinstance(extracted, dict):
                    pages = extracted.get("pages") or []
                    if isinstance(pages, list) and pages:
                        first_page = pages[0] if isinstance(pages[0], dict) else {}
                        first_page_text = (first_page.get("text") or "").strip()
                        if first_page_text:
                            _exclude_last_n_lines = 8
                            lines = first_page_text.splitlines()
                            if len(lines) > _exclude_last_n_lines:
                                first_page_text = "\n".join(lines[:-_exclude_last_n_lines]).strip()
                            if first_page_text:
                                _exclude_bottom_fraction = 0.25
                                cut = max(0, int(len(first_page_text) * (1.0 - _exclude_bottom_fraction)))
                                detection_text = first_page_text[:cut].strip() or first_page_text
                            else:
                                raw = (first_page.get("text") or "").strip()
                                cut = max(0, int(len(raw) * 0.75))
                                detection_text = raw[:cut].strip() or raw
                            detection_mode = "ifrc_page_1_exclude_bottom"
            except Exception as e:
                logger.debug("IFRC page detection text extraction failed: %s", e)

            if is_ifrc_source and detection_text:
                _before = len(str(detection_text))
                detection_text = strip_ns_org_references(detection_text)
                if detection_text is not None and len(str(detection_text)) < _before:
                    logger.debug(
                        "Country detection: stripped NS org references from IFRC text (%s -> %s chars)",
                        _before,
                        len(str(detection_text)),
                    )

            logger.info(
                "Country detection input mode for AI document %s: mode=%s source_url=%r text_chars=%s",
                document_id,
                detection_mode,
                getattr(doc, "source_url", None),
                len(str(detection_text)) if detection_text is not None else 0,
            )

            det = detect_countries(
                filename=getattr(doc, "filename", None),
                title=getattr(doc, "title", None),
                text=detection_text,
            )
            doc.country_id = det.primary_country_id
            doc.country_name = det.primary_country_name
            doc.geographic_scope = det.scope
            logger.info(
                "Country detection applied for AI document %s: primary_country_id=%r primary_country_name=%r scope=%r countries=%s source=%s confidence=%.2f reason=%s",
                document_id,
                det.primary_country_id,
                det.primary_country_name,
                det.scope,
                [name for _cid, name in (det.countries or [])],
                getattr(det, "source", "keyword"),
                float(getattr(det, "confidence", 0) or 0),
                getattr(det, "reason", "") or "",
            )

            try:
                from app.models.embeddings import ai_document_countries
                from sqlalchemy.dialects.postgresql import insert as pg_insert

                raw = det.countries or []
                country_ids: list[int] = []
                for cid, _cname in raw:
                    try:
                        if cid is not None:
                            country_ids.append(int(cid))
                    except Exception as e:
                        logger.debug("country_id parse failed: %s", e)
                        continue

                db.session.execute(
                    ai_document_countries.delete().where(ai_document_countries.c.ai_document_id == int(document_id))
                )

                if country_ids:
                    seen: set[int] = set()
                    values = []
                    for cid in country_ids:
                        if cid in seen:
                            continue
                        seen.add(cid)
                        values.append({"ai_document_id": int(document_id), "country_id": int(cid)})

                    stmt = pg_insert(ai_document_countries).values(values)
                    stmt = stmt.on_conflict_do_nothing(index_elements=["ai_document_id", "country_id"])
                    db.session.execute(stmt)

                try:
                    db.session.expire(doc, ["countries"])
                except Exception as expire_e:
                    logger.debug("Expire countries after update failed: %s", expire_e)
            except Exception as e:
                logger.warning("Failed to update ai_document_countries for AI document %s: %s", document_id, e)
    except Exception as e:
        logger.warning("Country detection failed for AI document %s: %s", document_id, e)


# Upper bound for how long a duplicate request blocks a worker thread waiting on another processor.
_DUPLICATE_WAIT_MAX_SECONDS = 900
_CLAIM_ATTEMPTS = 3
_CLAIM_RETRY_DELAY_SECONDS = 0.5


class DocumentClaimError(RuntimeError):
    """The cross-worker processing claim could not be established (database error)."""


def _processing_lease_expired(heartbeat_at, lease_seconds: float, *, now=None) -> bool:
    """True when ``heartbeat_at`` is older than the lease (a crashed worker never renews it).

    ``None`` means "no heartbeat information" and is never treated as expired (conservative).
    """
    if heartbeat_at is None:
        return False
    from app.utils.common.datetime_helpers import ensure_utc

    current = ensure_utc(now) if now is not None else utcnow()
    return (current - ensure_utc(heartbeat_at)).total_seconds() > float(lease_seconds)


def _processing_lease_seconds() -> int:
    try:
        return max(60, int(current_app.config.get("AI_DOCS_AUTOFIX_STALE_PROCESSING_TIMEOUT_SECONDS", 900) or 900))
    except Exception:
        return 900


def _duplicate_wait_seconds() -> int:
    try:
        configured = int(current_app.config.get("AI_DOCS_DUPLICATE_WAIT_SECONDS", 600) or 600)
    except Exception as e:
        logger.debug("AI_DOCS_DUPLICATE_WAIT_SECONDS config invalid: %s", e)
        configured = 600
    return max(5, min(configured, _DUPLICATE_WAIT_MAX_SECONDS))


def _wait_for_other_processor(document_id: int, *, poll_seconds: float = 2.0) -> None:
    """Block (bounded) until another worker finishes ``document_id``, then return.

    Stops early when the document disappears, leaves ``processing``, or the other worker's
    heartbeat lease expired (it died; the stale-recovery job will reset the row).
    """
    deadline = time.monotonic() + _duplicate_wait_seconds()
    lease = _processing_lease_seconds()
    while time.monotonic() < deadline:
        try:
            db.session.rollback()
        except Exception as rb_e:
            logger.debug("Rollback during duplicate wait: %s", rb_e)
        d = AIDocument.query.get(document_id)
        if not d:
            return
        status = getattr(d, "processing_status", None)
        if status and status != "processing":
            return
        if _processing_lease_expired(getattr(d, "processing_heartbeat_at", None), lease):
            logger.warning("Document %s: other processor's heartbeat lease expired; no longer waiting", document_id)
            return
        time.sleep(poll_seconds)
    logger.warning("Document %s: gave up waiting for another processor after %ss", document_id, _duplicate_wait_seconds())


def _claim_document_for_processing(document_id: int) -> int:
    """Atomically claim ``document_id`` (conditional UPDATE); return rows claimed (1 or 0).

    The UPDATE is the lock: a concurrent claimer re-evaluates the WHERE clause after the first
    commit and matches zero rows. A claim also succeeds over a ``processing`` row whose heartbeat
    lease expired (crashed worker). On database errors the claim is retried and then ABORTS with
    :class:`DocumentClaimError` — never falls back to a non-atomic read-then-write, which could
    run two workers on one document.
    """
    now = utcnow()
    lease_cutoff = (now - timedelta(seconds=_processing_lease_seconds())).replace(tzinfo=None)
    last_exc: Optional[Exception] = None
    for attempt in range(1, _CLAIM_ATTEMPTS + 1):
        try:
            claimed = (
                AIDocument.query
                .filter(AIDocument.id == document_id)
                .filter(
                    db.or_(
                        AIDocument.processing_status.is_(None),
                        AIDocument.processing_status != 'processing',
                        AIDocument.processing_heartbeat_at < lease_cutoff,
                    )
                )
                .update(
                    {
                        'processing_status': 'processing',
                        'processing_error': None,
                        'processing_heartbeat_at': now.replace(tzinfo=None),
                    },
                    synchronize_session=False,
                )
            )
            db.session.commit()
            return int(claimed or 0)
        except Exception as exc:
            last_exc = exc
            db.session.rollback()
            logger.warning("Claim attempt %s/%s failed for document %s: %s", attempt, _CLAIM_ATTEMPTS, document_id, exc)
            if attempt < _CLAIM_ATTEMPTS:
                time.sleep(_CLAIM_RETRY_DELAY_SECONDS * attempt)
    raise DocumentClaimError(f"Could not claim document {document_id} for processing") from last_exc


def _process_document_sync(document_id: int, file_path: str, filename: str):
    """
    Process a document synchronously.

    Steps:
    1. Extract text and metadata
    2. Chunk the document
    3. Generate embeddings
    4. Store in vector database

    Args:
        document_id: ID of the AIDocument record
        file_path: Path to the file
        filename: Original filename
    """
    doc = AIDocument.query.get(document_id)
    if not doc:
        raise ValueError(f"Document {document_id} not found")

    if not _try_claim_inflight_document(int(document_id)):
        logger.warning("Skipping duplicate processing for document %s (already running in this process)", document_id)
        _wait_for_other_processor(document_id, poll_seconds=1.0)
        return

    # This call now holds the in-process guard: it must always be released, and the in-memory
    # stage entry dropped, however we leave. The *database* stage is only ours to clear once the
    # cross-worker claim below succeeded (otherwise we would erase another worker's progress).
    owns_db_claim = False
    try:
        claim_count = _claim_document_for_processing(document_id)

        if claim_count == 0:
            logger.warning("Skipping duplicate processing for document %s (already claimed by another worker)", document_id)
            _wait_for_other_processor(document_id, poll_seconds=2.0)
            return
        owns_db_claim = True

        doc = AIDocument.query.get(document_id)

        _mark_processing_stage(document_id, 'resetting')
        AIDocumentChunk.query.filter_by(document_id=document_id).delete()
        AIEmbedding.query.filter_by(document_id=document_id).delete()
        doc.total_chunks = 0
        doc.total_embeddings = 0
        doc.total_tokens = 0
        doc.total_pages = None
        db.session.commit()

        _mark_processing_stage(document_id, 'extracting')
        logger.info(f"Processing document {document_id}: {filename}")
        processor = AIDocumentProcessor()

        extracted = processor.process_document(
            file_path=file_path,
            filename=filename,
            extract_images=current_app.config.get('AI_MULTIMODAL_ENABLED', False),
            ocr_enabled=is_ocr_available(),
        )
        import time as _time_proc
        _time_proc.sleep(0)

        _apply_country_detection_to_doc(doc, extracted, document_id)

        try:
            tables = extracted.get('tables') or []
            from app.services.ai.documents.submitted_metadata import (
                apply_enriched_metadata_to_ai_doc,
                enrich_ai_document_metadata_from_content,
            )
            enriched_meta = enrich_ai_document_metadata_from_content(
                doc,
                filename=filename,
                text=extracted.get('text', ''),
                total_pages=extracted.get('metadata', {}).get('total_pages'),
                pdf_metadata=extracted.get('metadata'),
                has_tables=len(tables) > 0,
                table_extraction_success=len(tables) > 0,
                source_url=getattr(doc, 'source_url', None),
            )
            apply_enriched_metadata_to_ai_doc(doc, enriched_meta)
            db.session.commit()
        except Exception as _meta_err:
            logger.warning("Metadata enrichment failed for doc %s: %s", document_id, _meta_err)

        _mark_processing_stage(document_id, 'chunking')

        logger.info(f"Chunking document {document_id}")
        chunker = AIChunkingService()

        text_chunks = chunker.chunk_document(
            text=extracted['text'],
            pages=extracted.get('pages'),
            sections=extracted.get('sections'),
            strategy='semantic'
        )

        table_chunks = chunker.chunk_tables(extracted.get('tables') or [])

        upr_visual_chunks = chunker.chunk_upr_visuals(
            pages=extracted.get("pages"),
            document_title=getattr(doc, "title", None),
            document_filename=getattr(doc, "filename", None),
        )

        chunks = list(text_chunks) + list(table_chunks) + list(upr_visual_chunks)
        # AI-8: blank chunks (including ones that become blank after FTS sanitising) must never
        # reach storage — embedding providers skip blank inputs, which would misalign vectors.
        chunks = drop_empty_chunks([c for c in chunks if sanitize_chunk_content_for_fts(c.content).strip()])
        # AI-12: bound per-document chunk count (clear failure instead of unbounded embedding cost).
        enforce_chunk_cap(len(chunks))
        for idx, ch in enumerate(chunks):
            try:
                ch.chunk_index = idx
            except Exception as e:
                logger.debug("Setting chunk_index failed: %s", e)

        doc.total_chunks = len(chunks)
        doc.total_tokens = sum(c.token_count for c in chunks)
        doc.total_pages = extracted['metadata'].get('total_pages')
        _mark_processing_stage(document_id, 'creating_chunks')
        db.session.commit()

        logger.info(f"Creating {len(chunks)} chunk records for document {document_id}")
        # Idempotent ingest: a previous attempt may have committed chunks before failing.
        AIDocumentChunk.query.filter_by(document_id=document_id).delete()
        AIEmbedding.query.filter_by(document_id=document_id).delete()
        db.session.commit()
        chunk_records = []

        for chunk in chunks:
            extra = chunk.metadata
            extra_metadata = (
                extra
                if (extra is not None and isinstance(extra, dict) and len(extra) > 0)
                else null()
            )
            chunk_record = AIDocumentChunk(
                document_id=document_id,
                content=sanitize_chunk_content_for_fts(chunk.content),
                content_length=chunk.char_count,
                token_count=chunk.token_count,
                chunk_index=chunk.chunk_index,
                page_number=chunk.page_number,
                section_title=truncate_section_title(chunk.section_title),
                chunk_type=chunk.chunk_type,
                overlap_with_previous=chunk.overlap_chars,
                extra_metadata=extra_metadata,
                semantic_type=classify_chunk_semantic_type(chunk.content, chunk.chunk_type),
                heading_hierarchy=build_heading_hierarchy(
                    section_title=truncate_section_title(chunk.section_title),
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    document_title=getattr(doc, 'title', None),
                ),
            )
            db.session.add(chunk_record)
            chunk_records.append(chunk_record)

        db.session.commit()
        _doc_searchable = bool(getattr(doc, "searchable", True))
        db.session.remove()
        import time as _time_inner
        _time_inner.sleep(0)

        if _doc_searchable:
            _mark_processing_stage(document_id, 'embedding')
            logger.info(f"Generating embeddings for document {document_id}")
            embedder = AIEmbeddingService()

            texts = [chunk.content for chunk in chunks]
            embeddings, total_cost = embedder.generate_embeddings_batch(texts, batch_size=100)
            # AI-8: one vector per chunk, in order. A mismatch would silently attach vectors to the
            # wrong chunk text, so fail the document instead.
            if len(embeddings) != len(chunk_records):
                raise EmbeddingError(
                    f"Embedding count mismatch: {len(embeddings)} vectors for {len(chunk_records)} chunks"
                )

            doc = AIDocument.query.get(document_id)
            if doc is None:
                raise ValueError(f"Document {document_id} disappeared during embedding generation")

            doc.embedding_model = embedder.model
            doc.embedding_dimensions = embedder.dimensions
            _mark_processing_stage(document_id, 'storing_embeddings')

            logger.info(f"Storing {len(embeddings)} embeddings for document {document_id}")
            vector_store = AIVectorStore()

            chunks_with_embeddings = [
                (chunk_records[i], embeddings[i], total_cost / len(embeddings))
                for i in range(len(chunks))
            ]

            vector_store.store_document_embeddings(document_id, chunks_with_embeddings)

            logger.info(f"Document {document_id} processing complete. Cost: ${total_cost:.4f}")
        else:
            doc = AIDocument.query.get(document_id)

        if doc is None:
            doc = AIDocument.query.get(document_id)
        doc.processing_status = 'completed'
        doc.processed_at = utcnow()
        db.session.commit()

    except DocumentProcessingError as e:
        logger.error(f"Document processing error: {e}")
        try:
            db.session.rollback()
        except Exception as rb_e:
            logger.debug("Rollback after processing error: %s", rb_e)
        try:
            doc2 = AIDocument.query.get(document_id) if owns_db_claim else None
            if doc2:
                doc2.processing_status = 'failed'
                doc2.processing_error = _summarize_processing_error(e)
                db.session.commit()
        except Exception as update_e:
            logger.debug("Status update after processing error: %s", update_e)
            db.session.rollback()
        raise

    except EmbeddingError as e:
        logger.error(f"Embedding generation error: {e}")
        try:
            db.session.rollback()
        except Exception as rb_e:
            logger.debug("Rollback after embedding error: %s", rb_e)
        try:
            doc2 = AIDocument.query.get(document_id) if owns_db_claim else None
            if doc2:
                doc2.processing_status = 'failed'
                doc2.processing_error = _summarize_processing_error(e)
                db.session.commit()
        except Exception as update_e:
            logger.debug("Status update after embedding error: %s", update_e)
            db.session.rollback()
        raise

    except Exception as e:
        logger.error(f"Unexpected error processing document: {e}", exc_info=True)
        try:
            db.session.rollback()
        except Exception as rb_e:
            logger.debug("Rollback after unexpected error: %s", rb_e)
        try:
            doc2 = AIDocument.query.get(document_id) if owns_db_claim else None
            if doc2:
                doc2.processing_status = 'failed'
                doc2.processing_error = _summarize_processing_error(e)
                db.session.commit()
        except Exception as commit_e:
            logger.debug("commit processing_error failed: %s", commit_e)
            db.session.rollback()
        raise

    finally:
        if owns_db_claim:
            _clear_processing_stage(document_id)
        else:
            # Never touch the persisted stage of a document another worker is processing.
            _document_processing_stage.pop(int(document_id), None)
        _release_inflight_document(int(document_id))
