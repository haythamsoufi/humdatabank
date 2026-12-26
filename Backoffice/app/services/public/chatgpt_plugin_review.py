"""Temporary ChatGPT plugin review walkthrough stored in upload storage."""

from __future__ import annotations

from pathlib import Path

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.services.platform import storage_service as storage
from app.utils.files.file_scanning import check_upload_safe

STORAGE_CATEGORY = storage.SYSTEM
STORAGE_REL_PATH = "chatgpt-plugin/review-demo.mp4"
DOWNLOAD_NAME = "ifrc-network-databank-review-demo.mp4"
MAX_BYTES = 50 * 1024 * 1024


def review_demo_in_storage() -> bool:
    return storage.exists(STORAGE_CATEGORY, STORAGE_REL_PATH)


def stream_review_demo_from_storage():
    """Stream the stored walkthrough for the public review URL."""
    response = storage.stream_response(
        STORAGE_CATEGORY,
        STORAGE_REL_PATH,
        filename=DOWNLOAD_NAME,
        mimetype="video/mp4",
        as_attachment=False,
    )
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "public, max-age=3600"
    # Reviewers open this URL directly; allow the native MP4 player.
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; media-src 'self'; frame-ancestors 'none'"
    )
    return response


def local_review_demo_path() -> Path:
    configured = (current_app.config.get("CHATGPT_PLUGIN_REVIEW_DEMO_PATH") or "").strip()
    if configured:
        return Path(configured)
    return Path(current_app.instance_path) / "chatgpt-plugin" / "review-demo.mp4"


def _rewind(file_storage: FileStorage) -> None:
    try:
        file_storage.stream.seek(0)
    except Exception:
        pass


def _looks_like_mp4(file_storage: FileStorage) -> bool:
    _rewind(file_storage)
    header = file_storage.stream.read(12) or b""
    _rewind(file_storage)
    return len(header) >= 8 and header[4:8] == b"ftyp"


def _upload_size(file_storage: FileStorage) -> int:
    stream = file_storage.stream
    _rewind(file_storage)
    stream.seek(0, 2)
    size = stream.tell()
    _rewind(file_storage)
    return int(size or 0)


def save_review_demo_upload(file_storage: FileStorage | None) -> str | None:
    """Validate and store the walkthrough. Return an error message, or None on success."""
    if file_storage is None or not (file_storage.filename or "").strip():
        return "Choose an MP4 file to upload."

    filename = file_storage.filename.strip()
    if not filename.lower().endswith(".mp4"):
        return "The review walkthrough must be an MP4 file."

    if not _looks_like_mp4(file_storage):
        return "The uploaded file is not a valid MP4."

    size = _upload_size(file_storage)
    if size <= 0:
        return "The uploaded file is empty."
    if size > MAX_BYTES:
        return "The review walkthrough must be 50 MB or smaller."

    scan_error = check_upload_safe(file_storage, label=filename)
    if scan_error:
        return scan_error

    storage.upload(STORAGE_CATEGORY, STORAGE_REL_PATH, file_storage)
    current_app.logger.info(
        "Stored ChatGPT plugin review walkthrough at %s/%s (%s bytes)",
        STORAGE_CATEGORY,
        STORAGE_REL_PATH,
        size,
    )
    return None
