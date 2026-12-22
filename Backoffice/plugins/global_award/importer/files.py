"""Workbooks the importer can read: uploads kept in plugin storage and logframes in the repository root.

Uploads go through ``plugin_storage`` (``UPLOAD_FOLDER`` locally, Azure Blob in deployed
environments) so they survive a container redeploy. Nothing is written under ``instance/``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.services.platform.plugin_storage import plugin_storage
from app.utils.common.datetime_helpers import parse_iso_utc
from plugins.global_award.constants import PLUGIN_ID, REPO_ROOT

log = logging.getLogger(__name__)

FILE_ID = re.compile(r"^[0-9a-f]{32}$")
_INDEX_REL = "uploads/index.json"
STORED_LIMIT = 12
# The two workbooks the importer takes, each with its own upload slot.
SLOT_LOGFRAME = "logframe"
SLOT_SECTORAL = "sectoral"
SLOTS = (SLOT_LOGFRAME, SLOT_SECTORAL)
# A repository workbook is offered for a slot when its name looks like that workbook.
_REPO_NAME_HINTS = {
    SLOT_LOGFRAME: ("global award", "marc", "log frame", "logframe"),
    SLOT_SECTORAL: ("sectoral",),
}

REF_REPO = "repo"
REF_STORED = "stored"


def _store():
    return plugin_storage(PLUGIN_ID)


def _file_rel(file_id: str) -> str:
    return f"uploads/{file_id}.xlsx"


def _read_index() -> Dict[str, Dict[str, Any]]:
    """File id -> meta for every kept upload. Empty when nothing has been uploaded yet."""
    try:
        payload = _store().read_json(_INDEX_REL, default={})
    except Exception:  # storage may be Azure Blob, which raises its own error types
        log.exception("Global Award upload index could not be read")
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        key: value
        for key, value in payload.items()
        if FILE_ID.match(str(key)) and isinstance(value, dict)
    }


def _write_index(index: Dict[str, Dict[str, Any]]) -> None:
    _store().write_json(_INDEX_REL, index)


def _slot_of(meta: Dict[str, Any]) -> str:
    """Uploads kept before there were two slots have no slot and are logframes."""
    slot = str(meta.get("slot") or SLOT_LOGFRAME)
    return slot if slot in SLOTS else SLOT_LOGFRAME


def delete_stored(file_id: str, slot: str = SLOT_LOGFRAME) -> bool:
    """Remove an uploaded workbook of ``slot`` from storage and the index.

    Repository workbooks are not stored here and cannot be deleted this way.
    Returns ``True`` when the upload was listed for that slot.
    """
    meta = _stored_meta(file_id)
    if meta is None or _slot_of(meta) != slot:
        return False
    try:
        _store().delete(_file_rel(file_id))
    except Exception:  # storage may be Azure Blob, which raises its own error types
        log.exception("Global Award upload %s could not be deleted from storage", file_id)
        return False
    index = _read_index()
    index.pop(file_id, None)
    _write_index(index)
    return True


def store_upload(data: bytes, filename: str, slot: str = SLOT_LOGFRAME) -> str:
    """Keep an uploaded workbook and return its file id.

    The same bytes are stored once per slot; uploading them again only refreshes the name
    and time, so the list does not fill with copies of one file.
    """
    digest = hashlib.sha256(data).hexdigest()
    index = _read_index()
    file_id = next(
        (key for key, meta in index.items() if meta.get("sha256") == digest and _slot_of(meta) == slot),
        None,
    )
    if file_id is None or not _store().exists(_file_rel(file_id)):
        file_id = file_id or uuid.uuid4().hex
        _store().write_bytes(_file_rel(file_id), data)
    index[file_id] = {
        "filename": filename,
        "size": len(data),
        "sha256": digest,
        "slot": slot,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    _write_index(index)
    return file_id


def _stored_meta(file_id: str) -> Optional[Dict[str, Any]]:
    if not file_id or not FILE_ID.match(file_id):
        return None
    return _read_index().get(file_id)


def stored_name(file_id: str) -> str:
    meta = _stored_meta(file_id)
    return str(meta.get("filename") or "Uploaded workbook") if meta else "Uploaded workbook"


def repo_workbooks(slot: str = SLOT_LOGFRAME) -> List[Path]:
    """Workbooks for ``slot`` in the repository root, newest first."""
    hints = _REPO_NAME_HINTS.get(slot, ())
    try:
        candidates = [
            path
            for path in REPO_ROOT.glob("*.xlsx")
            if path.is_file()
            and not path.name.startswith("~$")
            and any(hint in path.name.casefold() for hint in hints)
        ]
    except OSError:
        return []
    return sorted(candidates, key=lambda path: path.stat().st_mtime, reverse=True)


def repo_workbook(name: str, slot: str = SLOT_LOGFRAME) -> Optional[Path]:
    """The repository workbook called ``name``, only when it is one that is offered for ``slot``."""
    for path in repo_workbooks(slot):
        if path.name == name:
            return path
    return None


def _format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _instant(value: Any) -> Optional[datetime]:
    """UTC instant for an uploaded-at string or a filesystem mtime.

    The import tab formats this in the browsing user's zone. A preformatted
    UTC label would ignore that zone.
    """
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    return parse_iso_utc(value)


def list_disk_files(slot: str = SLOT_LOGFRAME) -> List[Dict[str, Any]]:
    """Uploads kept for ``slot``, then its repository workbooks. Each row carries a ``ref``."""
    rows: List[Dict[str, Any]] = []
    stored = [
        (str(meta.get("uploaded_at") or ""), file_id, meta)
        for file_id, meta in _read_index().items()
        if _slot_of(meta) == slot
    ]
    for uploaded, file_id, meta in sorted(stored, key=lambda row: row[0], reverse=True)[:STORED_LIMIT]:
        size = meta.get("size") if isinstance(meta.get("size"), int) else 0
        rows.append({
            "name": str(meta.get("filename") or "Uploaded workbook"),
            "found": True,
            "size_label": _format_bytes(int(size or 0)),
            "modified_at": _instant(uploaded),
            "note": "Uploaded to this server.",
            "kind": REF_STORED,
            "ref": f"{REF_STORED}:{file_id}",
        })
    for path in repo_workbooks(slot):
        stat = path.stat()
        rows.append({
            "name": path.name,
            "found": True,
            "size_label": _format_bytes(stat.st_size),
            "modified_at": _instant(stat.st_mtime),
            "note": "Stored with the repository.",
            "kind": REF_REPO,
            "ref": f"{REF_REPO}:{path.name}",
        })
    return rows


def read_ref(ref: str, slot: str = SLOT_LOGFRAME) -> Optional[tuple[bytes, str]]:
    """``(workbook bytes, display name)`` for a ref from :func:`list_disk_files` of ``slot``, or ``None``.

    A file kept for the other slot does not resolve, so a logframe cannot be imported as the
    sectoral workbook or the other way round. A stored file whose bytes are gone from storage
    does not resolve either.
    """
    kind, _sep, value = (ref or "").partition(":")
    if kind == REF_STORED:
        meta = _stored_meta(value)
        if meta is None or _slot_of(meta) != slot:
            return None
        try:
            if not _store().exists(_file_rel(value)):
                return None
            data = _store().read_bytes(_file_rel(value))
        except Exception:  # storage may be Azure Blob, which raises its own error types
            log.exception("Global Award upload %s could not be read from storage", value)
            return None
        return data, str(meta.get("filename") or "Uploaded workbook")
    if kind == REF_REPO:
        path = repo_workbook(value, slot)
        if path is None:
            return None
        try:
            return path.read_bytes(), path.name
        except OSError:
            return None
    return None
