"""
FDRS documents API → SubmittedDocument import.

The data sync writes metadata and approval status, and downloads file bytes when
Download document files is ticked. The Documents Verification scan stays read-only.

Catalog:
GET https://data-api.ifrc.org/api/DocumentAdmin?apiKey=...

DocumentAdmin is a flat list and the only FDRS catalog call. Each row's
``Migrationlink`` is the file URL (a YouTube ``Link`` when that field is empty).
``NewName`` is not turned into a URL, and ``/api/documents`` is not called.
Private rows stay non-public and are still downloaded.

Every National Society catalog file is imported. Questionnaire types map onto
the FDRS template document fields and keep their own language, period, and
approval status. A multi-year file is stored on the first year of its period
when that assignment exists, otherwise on the API year it was uploaded through.
Later assignments satisfy the field from that row when the period covers them.
Other catalog types (Other, statutes/laws, Picture of the Year, …) are library
rows on the same assignment (``form_item_id=None``). Global publication types
are left to resource sync. Problems are recorded on the plan summary ``issues``
list and are not silently dropped onto a later year.

Public document URLs must be percent-encoded (spaces in paths). Use GET (HEAD is unreliable).
HTTP 200/206 → save to submission storage and clear ``file_pending``.
HTTP 403/404 → retry once without a trailing ``_N`` filename suffix (API catalog
sometimes includes a duplicate suffix the file store does not); if still failing,
keep ``file_pending=True`` and set ``source_url_http_status``. A recorded 403 or
404 is not fetched again until the catalog URL changes, the caller passes
``retry_failed``, or a fresh probe returns 200/206.
When IFRC fixes the URL, a successful 200/206 clears ``source_url_http_status`` and saves the file.

After a trustworthy catalog fetch, FDRS rows in the synced assignments whose
import key is absent from that catalog are deleted, including their files.
User uploads (no ``fdrs_import_key``) are left in place. An empty or unmapped
catalog does not delete anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from io import BytesIO
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from werkzeug.datastructures import FileStorage

from fdrs_sync_constants import (
    FDRS_DOCUMENT_DOWNLOAD_PUBLIC_CODES,
    FDRS_PUBLIC_CODE_LABEL,
    FdrsSyncCancelled,
    fdrs_approval_is_importable,
    fdrs_clean_approval_text,
    fdrs_document_config_label,
    fdrs_document_form_item_id,
    fdrs_document_is_public_visibility,
    fdrs_document_status_from_approval,
    fdrs_document_type_is_global,
    fdrs_public_code,
)

logger = logging.getLogger(__name__)

DEFAULT_DOCUMENTS_ADMIN_PATH = "/api/DocumentAdmin"
DEFAULT_DATA_API_BASE = "https://data-api.ifrc.org"
CATALOG_SOURCE = "document_admin"


def _format_documents_upsert_progress(index: int, total: int, stats: Dict[str, int]) -> str:
    """Human-readable progress while upserting FDRS document metadata and optional file bytes."""
    return (
        f"FDRS documents: record {index} of {total} "
        f"(files saved this run: {stats['downloaded']}, "
        f"awaiting IFRC file download: {stats['pending']})"
    )


def _format_documents_done_message(doc_stats: Dict[str, Any]) -> str:
    inserted = doc_stats.get("inserted", 0)
    updated = doc_stats.get("updated", 0)
    unchanged = doc_stats.get("unchanged", 0)
    downloaded = doc_stats.get("downloaded", 0)
    pending = doc_stats.get("pending", 0)
    download_errors = doc_stats.get("download_errors", 0)
    url_unreachable = doc_stats.get("url_unreachable", 0)
    status_approved = doc_stats.get("status_approved", 0)
    status_pending = doc_stats.get("status_pending", 0)
    status_rejected = doc_stats.get("status_rejected", 0)
    removed = doc_stats.get("removed", 0)
    issues = doc_stats.get("issue_count", 0)
    return (
        f"FDRS documents complete: {inserted} inserted, {updated} updated, "
        f"{unchanged} unchanged, {removed} removed; "
        f"status approved={status_approved} pending={status_pending} rejected={status_rejected} "
        f"changed={doc_stats.get('status_changed', 0)}; "
        f"files saved: {downloaded}, awaiting IFRC file download: {pending}, "
        f"unreachable URLs: {url_unreachable}, download errors: {download_errors}; "
        f"issues flagged: {issues}"
    )
_FDRS_DOC_USER_AGENT = "HumanitarianDatabank-FDRS-sync/1.0"
_DEFAULT_DOWNLOAD_TIMEOUT = 120
_PROGRESS_REPORT_EVERY = 10
_DOWNLOAD_WORKERS = 6
# Statuses that mean the file host refused the URL. Later syncs leave them
# alone until the catalog URL changes or the caller asks to retry.
_TERMINAL_URL_STATUSES = frozenset({403, 404})
_HTTP_POOL = None
_HTTP_POOL_LOCK = threading.Lock()
_YEAR_IN_TEXT_RE = re.compile(r"\b(20\d{2})\b")
# FDRS writes the chosen start and end years into YearText. ``2024-2024`` is one year.
_SAME_YEAR_PERIOD_RE = re.compile(r"^(20\d{2})\s*[-–—]\s*(20\d{2})$")
# IFRC duplicate-filename suffix immediately before the extension (_1.pdf, _12.docx).
# Does not match year (_2016) or placeholder (_0).
_DUP_FILENAME_SUFFIX_RE = re.compile(r"_([1-9]\d?)(\.[A-Za-z0-9]+)$")


def encode_fdrs_document_url(url: str) -> str:
    """Percent-encode FDRS document URL paths.

    DocumentAdmin returns some links with raw spaces and others already encoded
    (``Plano%20Estrat%C3%A9gico``). The path is decoded first so an encoded link
    is not encoded twice (``%2520``), which the file host answers with 404.
    """
    parts = urllib.parse.urlsplit((url or "").strip())
    path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def fdrs_url_without_duplicate_suffix(url: str) -> Optional[str]:
    """
    Return *url* with a trailing ``_N`` filename suffix removed, or ``None``.

    The FDRS documents API sometimes returns ``…_es_1.pdf`` when the file on
    disk is ``…_es.pdf``. Only strips 1–2 digit suffixes 1–99 (not ``_0`` / years).
    """
    raw = (url or "").strip()
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    path = parts.path or ""
    dirname, sep, filename = path.rpartition("/")
    if not filename:
        return None
    new_name, n = _DUP_FILENAME_SUFFIX_RE.subn(r"\2", filename, count=1)
    if n != 1 or new_name == filename:
        return None
    new_path = f"{dirname}{sep}{new_name}" if sep else new_name
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
    )


def fdrs_url_with_noiso_folder(url: str) -> Optional[str]:
    """
    Return *url* with the empty country folder filled in, or ``None``.

    Global files (Everyone Counts, guides) come back as ``…/documents//name.pdf``.
    The file host keeps them under ``…/documents/noiso/name.pdf``.
    """
    raw = (url or "").strip()
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    if not (parts.path or "").startswith("/documents//"):
        return None
    new_path = "/documents/noiso/" + parts.path[len("/documents//"):]
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
    )


def fdrs_alternate_urls(url: str) -> List[str]:
    """Other addresses worth trying after a 403/404 on *url* (de-duplicated, in order)."""
    candidates: List[str] = []
    no_suffix = fdrs_url_without_duplicate_suffix(url)
    noiso = fdrs_url_with_noiso_folder(url)
    for candidate in (no_suffix, noiso, fdrs_url_with_noiso_folder(no_suffix or "")):
        if candidate and candidate != url and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _fdrs_http_pool():
    """Thread-safe connection pool shared by document probes and downloads."""
    global _HTTP_POOL
    if _HTTP_POOL is None:
        with _HTTP_POOL_LOCK:
            if _HTTP_POOL is None:
                import urllib3

                _HTTP_POOL = urllib3.PoolManager(num_pools=8, maxsize=32, retries=False)
    return _HTTP_POOL


def _http_get(
    url: str,
    *,
    timeout: int,
    headers: Optional[Dict[str, str]] = None,
    read_body: bool = True,
) -> Tuple[int, Optional[bytes], str]:
    """GET *url* through the shared pool.

    Returns ``(status, body, detail)``. ``body`` is set for 200/206 when
    *read_body* is true. Status ``-1`` means the request did not complete.
    """
    import urllib3

    req_headers = {"User-Agent": _FDRS_DOC_USER_AGENT}
    if headers:
        req_headers.update(headers)
    try:
        resp = _fdrs_http_pool().request(
            "GET",
            url,
            headers=req_headers,
            timeout=urllib3.Timeout(connect=10.0, read=float(timeout)),
            preload_content=bool(read_body),
            redirect=True,
        )
    except Exception as exc:
        logger.warning("FDRS document download failed for %s: %s", url[:120], exc)
        return -1, None, type(exc).__name__
    try:
        status = int(resp.status)
        detail = ""
        try:
            detail = str(resp.headers.get("Content-Type") or resp.reason or "")[:80]
        except Exception:
            detail = ""
        data = resp.data if read_body and status in (200, 206) else None
        return status, data, detail
    finally:
        try:
            resp.release_conn()
        except Exception:
            pass


def _fetch_fdrs_document_bytes_once(
    url: str,
    *,
    timeout: int,
    dry_run: bool,
) -> Tuple[Optional[bytes], int]:
    enc = encode_fdrs_document_url(url)
    headers = {"Range": "bytes=0-0"} if dry_run else None
    status, data, _detail = _http_get(enc, timeout=timeout, headers=headers, read_body=not dry_run)
    if status in (200, 206):
        return (None, status) if dry_run else (data, status)
    return None, status


def fetch_fdrs_document_bytes(
    url: str,
    *,
    timeout: int = _DEFAULT_DOWNLOAD_TIMEOUT,
    dry_run: bool = False,
) -> Tuple[Optional[bytes], int]:
    """
    Download FDRS document content via GET.

    Returns ``(data, http_status)``. *data* is set for 200/206 when not *dry_run*
    (dry_run uses a Range probe and returns ``(None, status)``).

    On HTTP 403/404, retries once without a trailing ``_N`` filename suffix
    (API catalog sometimes includes a duplicate suffix the file store does not).
    """
    raw = (url or "").strip()
    if not raw:
        return None, 0
    data, status = _fetch_fdrs_document_bytes_once(
        raw, timeout=timeout, dry_run=dry_run
    )
    if status not in (403, 404):
        return data, status
    for alt in fdrs_alternate_urls(raw):
        alt_data, alt_status = _fetch_fdrs_document_bytes_once(
            alt, timeout=timeout, dry_run=dry_run
        )
        if alt_status in (200, 206):
            logger.info(
                "FDRS document URL HTTP %s; succeeded with alternate URL: %s",
                status,
                alt[:160],
            )
            return alt_data, alt_status
    return data, status


def _save_fdrs_document_bytes(
    *,
    data: bytes,
    filename: str,
    assignment_entity_status_id: int,
    entity_type: str,
    entity_id: int,
) -> str:
    """Persist downloaded bytes using the same layout as manual submission uploads."""
    from app.utils.files.file_paths import save_submission_document

    file_storage = FileStorage(stream=BytesIO(data), filename=filename)
    return save_submission_document(
        file_storage=file_storage,
        assignment_id=assignment_entity_status_id,
        filename=filename,
        is_public=False,
        entity_type=entity_type,
        entity_id=entity_id,
    )


def _fdrs_local_file_exists(storage_path: Optional[str]) -> bool:
    """True when ``storage_path`` points at a file in the active storage provider."""
    sp = (storage_path or "").strip()
    if not sp:
        return False
    from app.services.platform import storage_service as storage

    return storage.submitted_source_exists(sp)


def cached_local_file_exists(storage_path: Optional[str], cache: Dict[str, bool]) -> bool:
    """Storage lookup memoized by path. Each path is checked at most once per cache."""
    key = (storage_path or "").strip()
    if not key:
        return False
    if key not in cache:
        cache[key] = _fdrs_local_file_exists(key)
    return cache[key]


def _url_failure_is_terminal(existing: Optional[Any], source_url: str, *, retry_failed: bool) -> bool:
    """True when a previous 403/404 should not be requested again."""
    if existing is None or retry_failed:
        return False
    if (getattr(existing, "source_url", None) or "").strip() != (source_url or "").strip():
        return False
    return getattr(existing, "source_url_http_status", None) in _TERMINAL_URL_STATUSES


def _should_attempt_download(
    row: Dict[str, Any],
    existing: Optional[Any],
    *,
    has_local_file: Optional[bool] = None,
    verify_files: bool = False,
    retry_failed: bool = False,
) -> bool:
    """Whether this row needs a file download.

    A stored file with the same URL is trusted unless *verify_files* rechecks
    storage. A 403/404 already recorded for this URL is not retried unless
    *retry_failed* is set or the catalog URL changed.
    """
    # Private rows are downloaded only when DocumentAdmin gave a non-file-host link.
    if not row.get("is_public") and not row.get("download_private"):
        return False
    source_url = (row.get("source_url") or "").strip()
    if not source_url:
        return False
    if existing is None:
        return True
    if _url_failure_is_terminal(existing, source_url, retry_failed=retry_failed):
        return False
    url_changed = (existing.source_url or "").strip() != source_url
    if existing.file_pending or not existing.storage_path or url_changed:
        return True
    if not verify_files:
        return False
    if has_local_file is None:
        has_local_file = _fdrs_local_file_exists(existing.storage_path)
    return not has_local_file


def _resolve_download_outcome(
    existing: Optional[Any],
    http_status: int,
    data: Optional[bytes],
    *,
    has_local_file: Optional[bool] = None,
    exists_cache: Optional[Dict[str, bool]] = None,
) -> Tuple[Optional[bytes], bool]:
    """
    Return ``(bytes_to_save, file_pending)``.

    Keeps an already-stored file when a re-fetch returns 403/404.
    ``has_local_file`` skips a second storage lookup when the caller already checked.
    """
    if http_status in (200, 206) and data:
        return data, False
    if existing is not None and existing.storage_path and not existing.file_pending:
        if has_local_file is None:
            if exists_cache is not None:
                has_local_file = cached_local_file_exists(existing.storage_path, exists_cache)
            else:
                has_local_file = _fdrs_local_file_exists(existing.storage_path)
        if has_local_file:
            return None, False
    return None, True


def fdrs_url_is_downloadable(http_status: Optional[int]) -> bool:
    """True when an HTTP probe status means the FDRS document URL serves bytes."""
    return http_status in (200, 206)


def resolve_fdrs_source_url_http_status(
    *,
    is_public: bool,
    source_url: str,
    file_pending: bool,
    has_local_file: bool,
    probe_status: Optional[int] = None,
    existing_status: Optional[int] = None,
) -> Optional[int]:
    """
    Persist the last failed FDRS URL probe status on ``SubmittedDocument``.

    Returns ``None`` when the URL is OK, not applicable (private doc), or a local
    copy exists. Non-downloadable probe codes (403, 404, 0, -1, …) are stored until
    a later sync clears them after IFRC fixes the URL.
    """
    if not is_public:
        return None
    if has_local_file and not file_pending:
        return None
    url = (source_url or "").strip()
    if not url:
        return 0 if file_pending else None
    if probe_status is not None:
        if fdrs_url_is_downloadable(probe_status):
            return None
        return probe_status
    if file_pending and existing_status is not None:
        return existing_status
    return None


def clean_fdrs_document_period(raw: Any) -> str:
    """Collapse a same-year FDRS range to that year.

    A document period selected with the same start and end year arrives as
    ``2024-2024``. That is the reporting year 2024. A real span such as
    ``2021-2024`` is kept.
    """
    text = " ".join(str(raw or "").split())
    match = _SAME_YEAR_PERIOD_RE.match(text)
    if match and match.group(1) == match.group(2):
        return match.group(1)
    return text


def _parse_year_text_bounds(year_text: Any) -> Tuple[Optional[int], Optional[int]]:
    """Return inclusive (start, end) calendar years parsed from FDRS YearText."""
    if year_text is None:
        return None, None
    nums = [int(y) for y in _YEAR_IN_TEXT_RE.findall(str(year_text))]
    if not nums:
        return None, None
    return min(nums), max(nums)


def _parse_api_year(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    match = _YEAR_IN_TEXT_RE.search(text)
    if not match:
        return None
    return int(match.group(1))


def _resolve_document_assignment_year(
    doc: Dict[str, Any],
    iso3: str,
    assignment_by_key: Dict[Tuple[str, str], int],
) -> Tuple[Optional[str], str]:
    """
    Map a FDRS document row to the assignment it is stored on.

    A range such as ``2020-2030`` is stored on the first year when that
    assignment exists. There is often no assignment for the final year yet.
    If the first year has no assignment, the file stays on the API ``year``
    (the assignment it was uploaded through). It is not attached to a later
    year in the range just because that assignment exists.

    Returns ``(period_name, placement)``. ``placement`` is ``range_start``,
    ``upload_year``, ``upload_year_fallback``, or ``no_assignment``.
    """
    start, _end = _parse_year_text_bounds(doc.get("YearText"))
    upload_year = _parse_api_year(doc.get("year"))

    if start is not None and (str(start), iso3) in assignment_by_key:
        return str(start), "range_start"
    if upload_year is not None and (str(upload_year), iso3) in assignment_by_key:
        if start is not None and start != upload_year:
            return str(upload_year), "upload_year_fallback"
        return str(upload_year), "upload_year"
    return None, "no_assignment"


def _document_in_sync_scope(
    doc: Dict[str, Any],
    storage_year: str,
    sync_year_set: Optional[Set[int]],
) -> bool:
    """True when this sync should write the file onto its home assignment.

    A 2024 sync still stores a ``2021-2024`` file on 2021, because 2024 is
    satisfied from that row. A file whose period does not meet the synced
    years is left for a sync of its own year.
    """
    if not sync_year_set:
        return True
    try:
        if int(storage_year) in sync_year_set:
            return True
    except (TypeError, ValueError):
        return False
    start, end = _parse_year_text_bounds(doc.get("YearText"))
    if start is None or end is None:
        return False
    return any(start <= year <= end for year in sync_year_set)


_MAX_IMPORT_ISSUES = 100


def _record_import_issue(
    summary: Dict[str, Any],
    doc: Dict[str, Any],
    *,
    code: str,
    detail: str,
    **extra: Any,
) -> None:
    summary["issue_count"] = int(summary.get("issue_count") or 0) + 1
    by_code = summary.setdefault("issues_by_code", {})
    by_code[code] = int(by_code.get(code) or 0) + 1
    issues = summary.setdefault("issues", [])
    if len(issues) >= _MAX_IMPORT_ISSUES:
        return
    issues.append(
        {
            "code": code,
            "iso3": (doc.get("iso3") or "").strip(),
            "filename": (doc.get("name") or "").strip(),
            "document_type": (doc.get("document_type") or "").strip(),
            "api_year": doc.get("year"),
            "period": clean_fdrs_document_period(doc.get("YearText") or ""),
            "language": (doc.get("LangCode") or "").strip(),
            "detail": detail,
            **extra,
        }
    )


def _admin_year_text(year: Any, end_year: Any) -> str:
    """YearText equivalent of DocumentAdmin ``Year`` / ``EndYear``."""
    start = _parse_api_year(year)
    end = _parse_api_year(end_year)
    if start is None:
        return ""
    if end is None or end == start:
        return str(start)
    return f"{start}-{end}"


def document_admin_file_url(row: Dict[str, Any]) -> str:
    """File address carried on the DocumentAdmin row.

    ``Migrationlink`` is that address. It is not a second catalog call, and
    ``NewName`` is not expanded into a path. Video rows also carry a placeholder
    ``Migrationlink`` (``documents/noiso/<title>``); their real address is the
    YouTube ``Link``, which is what the cover image is generated from.
    """
    migration = row.get("Migrationlink") if isinstance(row.get("Migrationlink"), str) else ""
    migration = migration.strip()
    link = row.get("Link") if isinstance(row.get("Link"), str) else ""
    link = link.strip()
    lowered = link.casefold()
    youtube = bool(link) and ("youtube.com" in lowered or "youtu.be" in lowered)
    doc_type = (row.get("DocumentType") or "").strip()
    if youtube and doc_type in {"FrontendVideo", "VideoGuide"}:
        return link
    if migration:
        return migration
    if youtube:
        return link
    return ""


def _clean_fdrs_person(value: Any) -> str:
    """Uploader / editor as FDRS sends it (a display name or an email), trimmed to the column."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:255]


def normalize_document_admin_record(row: Dict[str, Any]) -> Dict[str, Any]:
    """Map one DocumentAdmin row onto the catalog shape the importer already uses.

    ``Ns`` is the donor code (``DAO001``) and ``Iso`` is ISO3, so import keys
    stay stable.     ``url`` is ``Migrationlink``, or a YouTube ``Link`` when that
    is empty. Video types use the YouTube ``Link`` even when a placeholder
    ``Migrationlink`` is present. ``is_public`` is still decided from ``Public``.
    """
    public = row.get("Public")
    code = fdrs_public_code(public)
    label = FDRS_PUBLIC_CODE_LABEL.get(code, "") if code is not None else ""
    file_url = document_admin_file_url(row)
    private_file = bool(file_url) and code not in FDRS_DOCUMENT_DOWNLOAD_PUBLIC_CODES
    year = row.get("Year")
    return {
        "don_code": (row.get("Ns") or "").strip(),
        "iso3": (row.get("Iso") or "").strip(),
        "year": "" if year in (None, "") else year,
        "YearText": _admin_year_text(year, row.get("EndYear")),
        "EndYear": row.get("EndYear"),
        "document_type": (row.get("DocumentType") or "").strip(),
        "document_typeId": row.get("DocumentTypeId"),
        "name": (row.get("Name") or row.get("FileName") or "").strip(),
        "url": file_url,
        "thumbnail": "",
        "LangCode": (row.get("LangCode") or "").strip(),
        "ApprovalStatus": label,
        "Public": public,
        "ModifiedAt": row.get("ModifiedAt"),
        "CreatedAt": row.get("CreatedAt"),
        # The API spells the creator field ``CreatedBY``.
        "CreatedBy": _clean_fdrs_person(row.get("CreatedBY") if row.get("CreatedBY") is not None else row.get("CreatedBy")),
        "ModifiedBy": _clean_fdrs_person(row.get("ModifiedBy")),
        "download_private": private_file,
        "catalog_source": CATALOG_SOURCE,
    }


def fetch_fdrs_documents_api(base_url: str, api_key: str, *, timeout: int = 180) -> List[Dict[str, Any]]:
    """
    Return flat, normalized document records (``don_code``, ``iso3``, ``url``, …).

    This is the only FDRS document catalog call: ``GET /api/DocumentAdmin``.
    No year is sent, because the server filter matches the numeric year only, not
    a period range (a 2021–2024 report is stored with ``year=2021``).
    ``build_document_import_plan`` places a range on its first year and still
    includes it when a synced year falls inside that range.
    """
    base = (base_url or "").strip().rstrip("/") or DEFAULT_DATA_API_BASE
    qs = urllib.parse.urlencode({"apiKey": api_key})
    req = urllib.request.Request(
        f"{base}{DEFAULT_DOCUMENTS_ADMIN_PATH}?{qs}",
        headers={"User-Agent": _FDRS_DOC_USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"DocumentAdmin payload type {type(payload).__name__}")
    documents = [normalize_document_admin_record(row) for row in payload if isinstance(row, dict)]
    logger.info("FDRS documents: DocumentAdmin returned %s rows", len(documents))
    return documents


def _doc_approval_raw(doc: Dict[str, Any]) -> Any:
    for key in ("ApprovalStatus", "approvalStatus", "approval_status"):
        if doc.get(key) not in (None, ""):
            return doc.get(key)
    return None


def _doc_public_raw(doc: Dict[str, Any]) -> Any:
    if doc.get("Public") not in (None, ""):
        return doc.get("Public")
    return doc.get("public")


def _fdrs_document_import_key(doc: Dict[str, Any]) -> str:
    raw = "|".join(
        [
            (doc.get("don_code") or "").strip(),
            str(doc.get("year") or ""),
            str(doc.get("document_typeId") or ""),
            (doc.get("name") or "").strip(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]


def _plan_row_from_doc(
    doc: Dict[str, Any],
    *,
    iso3: str,
    year_str: str,
    aes_id: int,
    doc_type: str,
) -> Dict[str, Any]:
    approval_raw = _doc_approval_raw(doc)
    public_raw = _doc_public_raw(doc)
    return {
        "fdrs_import_key": _fdrs_document_import_key(doc),
        "assignment_entity_status_id": aes_id,
        "form_item_id": fdrs_document_form_item_id(doc_type),
        "filename": (doc.get("name") or "document.pdf").strip(),
        "source_url": (doc.get("url") or "").strip(),
        "thumbnail_url": (doc.get("thumbnail") or "").strip() or None,
        "language": (doc.get("LangCode") or "en").strip().lower() or "en",
        "document_type": fdrs_document_config_label(doc_type),
        "period": clean_fdrs_document_period(doc.get("YearText") or year_str),
        "is_public": fdrs_document_is_public_visibility(
            approval_raw,
            public_code=public_raw,
        ),
        "download_private": bool(doc.get("download_private")),
        "iso3": iso3,
        "year": year_str,
        "fdrs_document_type": doc_type,
        "approval_status": fdrs_clean_approval_text(approval_raw),
        "public_code": fdrs_public_code(public_raw),
        "status": fdrs_document_status_from_approval(
            approval_raw,
            public_code=public_raw,
        ),
        "modified_at": doc.get("ModifiedAt"),
        "created_at": doc.get("CreatedAt"),
        "created_by": _clean_fdrs_person(doc.get("CreatedBy")),
        "modified_by": _clean_fdrs_person(doc.get("ModifiedBy")),
    }


def load_iso2_to_iso3() -> Dict[str, str]:
    """ISO2 -> ISO3 from the Backoffice countries table (needs an app context).

    DocumentAdmin ``Iso`` is the two-letter code (``FI``), while assignments are
    keyed by ISO3 (``FIN``). Returns ``{}`` when the lookup is unavailable.
    """
    try:
        from app.models.core import Country

        out: Dict[str, str] = {}
        for iso2, iso3 in Country.query.with_entities(Country.iso2, Country.iso3).all():
            code2 = (iso2 or "").strip().upper()
            code3 = (iso3 or "").strip().upper()
            if len(code2) == 2 and len(code3) == 3:
                out.setdefault(code2, code3)
        return out
    except Exception as exc:
        logger.warning("FDRS documents: ISO2 to ISO3 lookup failed: %s", exc)
        return {}


def _catalog_iso3(raw: Any, iso2_to_iso3: Optional[Dict[str, str]]) -> str:
    """Return the ISO3 for a catalog ``Iso`` value (two- or three-letter)."""
    code = (str(raw or "")).strip().upper()
    if len(code) == 2:
        return (iso2_to_iso3 or {}).get(code, "")
    return code


def build_document_import_plan(
    documents: List[Dict[str, Any]],
    assignment_rows: List[Dict[str, Any]],
    *,
    template_id: int = 21,
    sync_years: Optional[List[int]] = None,
    iso2_to_iso3: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Select importable FDRS documents and map each file to its home assignment.

    Every catalog file is kept, including several languages or parts of the same
    document type. Each row keeps its language, period, and approval status.
    A multi-year file is stored on the first year of ``YearText`` when that
    assignment exists, otherwise on the API year it was uploaded through.
    Issues (no home assignment, missing language, a range start with no
    assignment, duplicate catalog rows) are listed on ``summary["issues"]``.

    Returns (plan_rows, summary).
    """
    del template_id  # reserved for future template-specific rules
    assignment_by_key: Dict[Tuple[str, str], int] = {
        (r["period_name"], r["iso3"]): int(r["assignment_entity_status_id"]) for r in assignment_rows
    }
    sync_year_set = {int(y) for y in sync_years} if sync_years else None

    summary: Dict[str, Any] = {
        "total_api_docs": len(documents),
        "skipped_no_iso3": 0,
        "skipped_no_assignment": 0,
        "skipped_unmapped_type": 0,  # retained for older job UIs; now unused (0)
        "skipped_global_type": 0,
        "skipped_approval": 0,
        "skipped_duplicate": 0,
        "skipped_sync_year": 0,
        "planned": 0,
        "planned_template_slots": 0,
        "planned_library": 0,
        "status_approved": 0,
        "status_pending": 0,
        "status_rejected": 0,
        "issue_count": 0,
        "issues_by_code": {},
        "issues": [],
        "catalog_source": CATALOG_SOURCE if documents else "",
    }
    # Import keys written or retained by this catalog. Removal uses this set.
    # Popped before the summary is stored on the job.
    present_import_keys: Set[str] = set()
    # Catalog keys the country importer will never store (global types, unknown
    # approval, no country, no home assignment). Popped before the summary is stored.
    not_importable_keys: Set[str] = set()

    def _mark_not_importable(doc: Dict[str, Any]) -> None:
        not_importable_keys.add(_fdrs_document_import_key(doc))

    candidates: List[Tuple[str, str, str, Dict[str, Any]]] = []

    for doc in documents:
        doc_type = (doc.get("document_type") or "").strip()
        if not doc_type or fdrs_document_type_is_global(doc_type):
            summary["skipped_global_type"] += 1
            _mark_not_importable(doc)
            continue
        approval_raw = _doc_approval_raw(doc)
        public_raw = _doc_public_raw(doc)
        if not fdrs_approval_is_importable(approval_raw, public_raw):
            summary["skipped_approval"] += 1
            _mark_not_importable(doc)
            continue

        iso3 = _catalog_iso3(doc.get("iso3"), iso2_to_iso3)
        if not iso3:
            summary["skipped_no_iso3"] += 1
            _mark_not_importable(doc)
            continue
        if not (doc.get("LangCode") or "").strip():
            _record_import_issue(
                summary,
                doc,
                code="missing_language",
                detail="Catalog row has no LangCode; the file is still imported with language en.",
            )
        start_year, end_year = _parse_year_text_bounds(doc.get("YearText"))
        upload_year = _parse_api_year(doc.get("year"))
        if (
            start_year is not None
            and end_year is not None
            and upload_year is not None
            and (upload_year < start_year or upload_year > end_year)
        ):
            _record_import_issue(
                summary,
                doc,
                code="upload_year_outside_period",
                detail=(
                    f"API year {upload_year} is outside the document period "
                    f"{start_year}-{end_year}."
                ),
            )
        year_str, placement = _resolve_document_assignment_year(doc, iso3, assignment_by_key)
        if not year_str:
            summary["skipped_no_assignment"] += 1
            _mark_not_importable(doc)
            _record_import_issue(
                summary,
                doc,
                code="no_home_assignment",
                detail=(
                    "No assignment for the first year of the period or for the "
                    "year the file was uploaded through. It was not attached to a later year."
                ),
            )
            continue
        if placement == "upload_year_fallback":
            _record_import_issue(
                summary,
                doc,
                code="stored_on_upload_year",
                detail=(
                    f"The period starts in {start_year}, which has no assignment. "
                    f"The file is stored on {year_str}, the year it was uploaded through."
                ),
                storage_year=year_str,
            )
        if not _document_in_sync_scope(doc, year_str, sync_year_set):
            summary["skipped_sync_year"] += 1
            continue

        present_import_keys.add(_fdrs_document_import_key(doc))
        candidates.append((iso3, year_str, doc_type, doc))

    plan: List[Dict[str, Any]] = []
    seen_keys: set = set()

    def _append_plan_doc(iso3: str, year_str: str, doc_type: str, doc: Dict[str, Any]) -> None:
        import_key = _fdrs_document_import_key(doc)
        if import_key in seen_keys:
            summary["skipped_duplicate"] += 1
            _record_import_issue(
                summary,
                doc,
                code="duplicate_catalog_row",
                detail="The same donor, API year, document type, and filename appeared more than once.",
            )
            return
        seen_keys.add(import_key)
        aes_id = assignment_by_key[(year_str, iso3)]
        row = _plan_row_from_doc(
            doc,
            iso3=iso3,
            year_str=year_str,
            aes_id=aes_id,
            doc_type=doc_type,
        )
        plan.append(row)
        if row["form_item_id"] is not None:
            summary["planned_template_slots"] += 1
        else:
            summary["planned_library"] += 1
        if row["status"] == "approved":
            summary["status_approved"] += 1
        elif row["status"] == "rejected":
            summary["status_rejected"] += 1
        else:
            summary["status_pending"] += 1

    for iso3, year_str, doc_type, doc in candidates:
        _append_plan_doc(iso3, year_str, doc_type, doc)
    if summary["issue_count"]:
        logger.warning(
            "FDRS document import issues: %s",
            summary.get("issues_by_code"),
        )

    summary["planned"] = len(plan)
    summary["present_import_keys"] = present_import_keys
    summary["not_importable_keys"] = not_importable_keys
    return plan, summary


def _parse_fdrs_modified_at(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s[:26])
    except ValueError:
        return None


def _check_cancel(cancel_check: Optional[Callable[[], bool]]) -> None:
    if cancel_check and cancel_check():
        raise FdrsSyncCancelled()


def _document_progress_percent(
    index: int,
    total: int,
    *,
    progress_start_pct: float,
    progress_end_pct: float,
) -> float:
    if total <= 0:
        return progress_end_pct
    span = max(progress_end_pct - progress_start_pct, 0.0)
    return progress_start_pct + (span * (index / total))


def stored_document_status(value: Any) -> str:
    """Canonical pending/approved/rejected text for a stored status value."""
    if value is None:
        return "pending"
    if hasattr(value, "value"):
        value = value.value
    text = str(value).strip().casefold()
    if text in ("approved", "rejected", "pending"):
        return text
    return "pending"


def choose_fdrs_slot_document(slot_rows: List[Any], *, filename: Optional[str] = None) -> Optional[Any]:
    """FDRS row to reuse when the import key is new but the assignment field already has one.

    A renamed file must update the existing row. Leaving the old row pending hides
    a newer approved document, because any pending sibling wins in compliance.
    """
    rows = [row for row in slot_rows or [] if getattr(row, "fdrs_import_key", None)]
    if not rows:
        return None
    name = (filename or "").strip()
    if name:
        named = [row for row in rows if (getattr(row, "filename", None) or "") == name]
        if named:
            rows = named

    def _recency(row: Any) -> Tuple[str, int]:
        uploaded = getattr(row, "uploaded_at", None)
        stamp = uploaded.isoformat() if hasattr(uploaded, "isoformat") else str(uploaded or "")
        try:
            row_id = int(getattr(row, "id", 0) or 0)
        except (TypeError, ValueError):
            row_id = 0
        return (stamp, row_id)

    return max(rows, key=_recency)


def select_fdrs_document_for_upsert(
    keyed_row: Optional[Any],
    slot_rows: List[Any],
    *,
    filename: Optional[str] = None,
) -> Tuple[Optional[Any], bool]:
    """Return ``(row, adopted)``. ``adopted`` means the import key will move onto a slot row."""
    if keyed_row is not None:
        return keyed_row, False
    chosen = choose_fdrs_slot_document(slot_rows, filename=filename)
    return chosen, chosen is not None


def fdrs_pending_slot_siblings(canonical: Any, slot_rows: List[Any], canonical_status: str) -> List[Any]:
    """Other FDRS rows on this field that are still pending while the slot is approved or rejected."""
    if canonical_status not in ("approved", "rejected"):
        return []
    pending: List[Any] = []
    for row in slot_rows or []:
        if row is canonical:
            continue
        if not getattr(row, "fdrs_import_key", None):
            continue
        if stored_document_status(getattr(row, "status", None)) == "pending":
            pending.append(row)
    return pending


def public_document_sync_summary(stats: Dict[str, Any]) -> Dict[str, Any]:
    """Flat document counts for the sync summary and the last-check banner."""
    error = stats.get("documents_sync_error")
    return {
        "inserted": int(stats.get("documents_inserted") or 0),
        "updated": int(stats.get("documents_updated") or 0),
        "unchanged": int(stats.get("documents_unchanged") or 0),
        "removed": int(stats.get("documents_removed") or 0),
        "errors": int(stats.get("documents_errors") or 0),
        "status_approved": int(stats.get("documents_status_approved") or 0),
        "status_pending": int(stats.get("documents_status_pending") or 0),
        "status_rejected": int(stats.get("documents_status_rejected") or 0),
        "status_changed": int(stats.get("documents_status_changed") or 0),
        "sync_error": (str(error)[:300] if error else None),
    }


def fdrs_document_removal_allowed(summary: Dict[str, Any]) -> bool:
    """True when the catalog fetch is safe to treat as the source of truth.

    An empty payload or a failed country map must not wipe local FDRS documents.
    A catalog that never resolves onto an assignment is the same kind of failure.
    A year slice that resolved documents onto other years is a real empty slice
    and may clear that year's FDRS rows.
    """
    total = int(summary.get("total_api_docs") or 0)
    if total <= 0:
        return False
    if int(summary.get("skipped_no_iso3") or 0) >= total:
        return False
    if int(summary.get("planned") or 0) > 0:
        return True
    return int(summary.get("skipped_sync_year") or 0) > 0


def scoped_fdrs_assignment_ids(
    assignment_rows: Iterable[Dict[str, Any]],
    sync_years: Optional[Iterable[int]] = None,
) -> Set[int]:
    """Assignment ids this sync may add, update, or remove documents for."""
    year_set: Optional[Set[int]] = None
    if sync_years:
        parsed: Set[int] = set()
        for year in sync_years:
            try:
                parsed.add(int(year))
            except (TypeError, ValueError):
                continue
        year_set = parsed or None
    ids: Set[int] = set()
    for row in assignment_rows or []:
        raw_id = row.get("assignment_entity_status_id")
        if raw_id is None:
            continue
        if year_set is not None:
            period = str(row.get("period_name") or "").strip()
            try:
                if int(period) not in year_set:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            ids.add(int(raw_id))
        except (TypeError, ValueError):
            continue
    return ids


def select_stale_fdrs_documents(rows: Iterable[Any], present_keys: Iterable[str]) -> List[Any]:
    """FDRS rows whose import key is absent from the current catalog.

    Rows without an import key are user uploads and are never selected.
    """
    keep = set(present_keys or [])
    stale: List[Any] = []
    for row in rows or []:
        key = getattr(row, "fdrs_import_key", None)
        if not key or key in keep:
            continue
        stale.append(row)
    return stale


def _purge_fdrs_document_files(
    storage_path: Optional[str],
    thumbnail_relative_path: Optional[str] = None,
) -> None:
    """Archive then delete the stored file and thumbnail. Failures are logged."""
    from app.services.platform import storage_service as storage

    archive_uuid = uuid.uuid4().hex
    for rel, subdir in (
        (storage_path, ""),
        (thumbnail_relative_path, "thumbnails"),
    ):
        safe = (rel or "").replace("\\", "/").strip("/")
        if not safe:
            continue
        try:
            category = storage.submitted_document_rel_storage_category(safe)
        except Exception as exc:
            logger.warning("FDRS document storage category failed for %s: %s", safe, exc)
            continue
        if not storage.exists(category, safe):
            continue
        base = safe.rsplit("/", 1)[-1]
        if subdir:
            archive_rel = f"archive/deleted/{archive_uuid}/{subdir}/{base}"
        else:
            archive_rel = f"archive/deleted/{archive_uuid}/{base}"
        try:
            storage.archive(category, safe, archive_rel)
        except Exception as exc:
            logger.warning("FDRS document archive failed for %s: %s", safe, exc)
        try:
            storage.delete(category, safe)
        except Exception as exc:
            logger.warning("FDRS document file delete failed for %s: %s", safe, exc)


def _delete_fdrs_document_row(document: Any) -> None:
    """Delete linked AI rows, then the submitted document."""
    from app.extensions import db
    from app.models.embeddings import AIDocument

    doc_id = getattr(document, "id", None)
    if doc_id is not None:
        linked = AIDocument.query.filter(AIDocument.submitted_document_id == doc_id).all()
        for ai_doc in linked:
            db.session.delete(ai_doc)
        if linked:
            db.session.flush()
    db.session.delete(document)


def remove_fdrs_documents_missing_from_catalog(
    *,
    present_keys: Iterable[str],
    assignment_rows: List[Dict[str, Any]],
    summary: Dict[str, Any],
    sync_years: Optional[List[int]] = None,
    dry_run: bool = False,
    batch_size: int = 500,
    change_recorder: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, int]:
    """Delete FDRS documents in scope that the current catalog no longer lists.

    Returns ``(removed, errors)``. ``removed`` is the dry-run count when
    *dry_run* is set. Returns ``(0, 0)`` without querying when the catalog
    fetch is not safe to treat as complete.
    """
    if not fdrs_document_removal_allowed(summary):
        logger.warning(
            "FDRS document removal skipped: catalog was empty or could not be mapped "
            "(total=%s planned=%s skipped_no_iso3=%s skipped_sync_year=%s)",
            summary.get("total_api_docs"),
            summary.get("planned"),
            summary.get("skipped_no_iso3"),
            summary.get("skipped_sync_year"),
        )
        return 0, 0

    scoped_ids = scoped_fdrs_assignment_ids(assignment_rows, sync_years)
    if not scoped_ids:
        logger.info("FDRS document removal skipped: no assignments in this sync")
        return 0, 0

    from app.extensions import db
    from app.models.documents import SubmittedDocument

    keep = set(present_keys or [])
    candidates = SubmittedDocument.query.filter(
        SubmittedDocument.assignment_entity_status_id.in_(list(scoped_ids)),
        SubmittedDocument.fdrs_import_key.isnot(None),
    ).all()
    stale = select_stale_fdrs_documents(candidates, keep)
    if not stale:
        return 0, 0

    by_assignment: Dict[int, Dict[str, Any]] = {}
    for row in assignment_rows or []:
        raw_id = row.get("assignment_entity_status_id")
        if raw_id is None:
            continue
        try:
            by_assignment[int(raw_id)] = row
        except (TypeError, ValueError):
            continue

    removed = 0
    errors = 0
    for document in stale:
        _check_cancel(cancel_check)
        assignment = by_assignment.get(int(document.assignment_entity_status_id or 0), {})
        filename = document.filename
        storage_path = document.storage_path
        thumbnail_path = document.thumbnail_relative_path
        change = {
            "op": "document_removed",
            "aes_id": document.assignment_entity_status_id,
            "item_id": document.form_item_id,
            "iso3": assignment.get("iso3"),
            "year": assignment.get("period_name"),
            "label": filename,
            "kpi": document.document_type,
            "old_value": filename,
            "new_value": None,
        }
        if dry_run:
            removed += 1
            continue
        try:
            with db.session.begin_nested():
                _delete_fdrs_document_row(document)
        except FdrsSyncCancelled:
            raise
        except Exception as exc:
            errors += 1
            logger.error(
                "FDRS document removal failed for assignment=%s filename=%s: %s",
                change["aes_id"],
                change["label"],
                exc,
            )
            continue
        _purge_fdrs_document_files(storage_path, thumbnail_path)
        removed += 1
        if change_recorder is not None:
            try:
                change_recorder(change)
            except Exception as exc:
                logger.debug("FDRS document removal change log failed: %s", exc)
        if batch_size and removed % batch_size == 0:
            db.session.commit()
    if not dry_run and removed:
        db.session.commit()
    logger.info("FDRS documents removed: %s (dry_run=%s, errors=%s)", removed, dry_run, errors)
    return removed, errors


def _same_document_field(current: Any, new: Any, attr: str) -> bool:
    """True when assigning *new* to *attr* would not change the stored value."""
    if attr == "status":
        return stored_document_status(current) == stored_document_status(new)
    if attr in ("uploaded_at", "fdrs_created_at"):
        if current is None or new is None:
            return current is new
        if getattr(current, "tzinfo", None) is not None:
            current = current.replace(tzinfo=None)
        if getattr(new, "tzinfo", None) is not None:
            new = new.replace(tzinfo=None)
        return current == new
    if attr in ("file_pending", "is_public"):
        return bool(current) == bool(new)
    if attr in ("form_item_id", "assignment_entity_status_id", "source_url_http_status"):
        return current == new
    return ("" if current is None else str(current)) == ("" if new is None else str(new))


def _document_row_differs(existing: Any, desired: Dict[str, Any]) -> bool:
    return any(
        not _same_document_field(getattr(existing, attr), value, attr)
        for attr, value in desired.items()
    )


def _apply_document_fields(existing: Any, desired: Dict[str, Any]) -> bool:
    """Assign only fields that differ. Returns True when at least one changed."""
    changed = False
    for attr, value in desired.items():
        if _same_document_field(getattr(existing, attr), value, attr):
            continue
        setattr(existing, attr, value)
        changed = True
    return changed


def upsert_fdrs_document_metadata(
    plan_rows: List[Dict[str, Any]],
    *,
    uploaded_by_user_id: int,
    dry_run: bool = False,
    batch_size: int = 500,
    download_timeout: int = _DEFAULT_DOWNLOAD_TIMEOUT,
    download_files: bool = False,
    verify_files: bool = False,
    retry_failed: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    change_recorder: Optional[Callable[[Dict[str, Any]], None]] = None,
    progress_start_pct: float = 82.0,
    progress_end_pct: float = 94.0,
) -> Dict[str, int]:
    """Insert or update SubmittedDocument rows.

    Each catalog file is its own row, matched by ``fdrs_import_key``. A second
    language or part is inserted beside the first. An existing row is moved
    when the plan now stores that file on a different assignment.

    ``download_files`` fetches file bytes. The data sync writes metadata and
    status, and downloads files only when Download document files is ticked.
    Unchanged rows are not written, so the linked AI document hook does not run
    for them.
    """
    from app.extensions import db
    from app.models.assignments import AssignmentEntityStatus
    from app.models.documents import SubmittedDocument
    from app.models.enums import DocumentStatus

    stats = {
        "loaded": len(plan_rows),
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "skipped": 0,
        "errors": 0,
        "downloaded": 0,
        "pending": 0,
        "download_errors": 0,
        "url_unreachable": 0,
        "status_approved": 0,
        "status_pending": 0,
        "status_rejected": 0,
        "status_changed": 0,
        "reassigned": 0,
    }
    if not plan_rows:
        return stats

    total_rows = len(plan_rows)

    def _emit_progress(index: int, *, message: str) -> None:
        if not progress_cb and not cancel_check:
            return
        _check_cancel(cancel_check)
        if not progress_cb:
            return
        pct = _document_progress_percent(
            index,
            total_rows,
            progress_start_pct=progress_start_pct,
            progress_end_pct=progress_end_pct,
        )
        try:
            progress_cb(
                {
                    "stage": "documents_upsert",
                    "message": message,
                    "current": index,
                    "total": total_rows,
                    "percent": pct,
                    "stats": dict(stats),
                }
            )
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            logger.debug("documents upsert progress_cb failed: %s", e)

    _emit_progress(
        0,
        message=f"Starting FDRS document sync ({total_rows} records from IFRC API)...",
    )

    keys = [r["fdrs_import_key"] for r in plan_rows if r.get("fdrs_import_key")]
    existing_by_key: Dict[str, SubmittedDocument] = {}
    if keys:
        for doc in SubmittedDocument.query.filter(SubmittedDocument.fdrs_import_key.in_(keys)).all():
            if doc.fdrs_import_key:
                existing_by_key[doc.fdrs_import_key] = doc

    aes_ids = {
        int(r["assignment_entity_status_id"])
        for r in plan_rows
        if r.get("assignment_entity_status_id") is not None
    }
    aes_by_id: Dict[int, AssignmentEntityStatus] = {}
    if aes_ids:
        for aes in AssignmentEntityStatus.query.filter(AssignmentEntityStatus.id.in_(aes_ids)).all():
            aes_by_id[aes.id] = aes

    def _record_status(old_status: Optional[str], new_status: str, source: Dict[str, Any]) -> None:
        if dry_run or change_recorder is None or old_status == new_status:
            return
        try:
            change_recorder(
                {
                    "op": "document_status",
                    "aes_id": source.get("assignment_entity_status_id"),
                    "item_id": source.get("form_item_id"),
                    "iso3": source.get("iso3"),
                    "year": source.get("year"),
                    "label": source.get("filename"),
                    "kpi": source.get("document_type"),
                    "old_value": old_status,
                    "new_value": new_status,
                }
            )
        except Exception as exc:
            logger.debug("FDRS document status change log failed: %s", exc)

    exists_cache: Dict[str, bool] = {}

    def _trusted_local(path: Optional[str], *, check: bool) -> bool:
        if not (path or "").strip():
            return False
        if not check:
            return True
        return cached_local_file_exists(path, exists_cache)

    for i, row in enumerate(plan_rows, start=1):
        _check_cancel(cancel_check)
        import_key = row.get("fdrs_import_key")
        if not import_key:
            stats["skipped"] += 1
            continue
        try:
            form_item_raw = row.get("form_item_id")
            form_item_id = int(form_item_raw) if form_item_raw is not None else None
            existing = existing_by_key.get(import_key)
            previous_status = stored_document_status(existing.status) if existing is not None else None
            modified_at = _parse_fdrs_modified_at(row.get("modified_at"))
            from app.utils.common.datetime_helpers import utcnow

            uploaded_at = modified_at or utcnow()
            doc_status = DocumentStatus.normalize(
                row.get("status")
                or fdrs_document_status_from_approval(
                    row.get("approval_status"),
                    public_code=row.get("public_code"),
                )
            )

            storage_path = existing.storage_path if existing else None
            file_pending = True if existing is None else bool(existing.file_pending)
            source_url = (row.get("source_url") or "").strip()
            is_public_doc = bool(row.get("is_public"))
            download_status: Optional[int] = None
            saved_now = False

            if not download_files:
                # Metadata and status only. Leave any file already stored as it is.
                if existing is None:
                    if not is_public_doc and not row.get("download_private"):
                        file_pending = False
                        storage_path = None
                    elif not source_url:
                        file_pending = False
                        storage_path = None
                    else:
                        file_pending = True
                        storage_path = None
            elif not is_public_doc and not row.get("download_private"):
                file_pending = False
                if existing and existing.storage_path and _trusted_local(
                    existing.storage_path, check=verify_files
                ):
                    storage_path = existing.storage_path
                else:
                    storage_path = None
            elif not source_url:
                if existing and existing.storage_path and not existing.file_pending:
                    file_pending = False
                    storage_path = existing.storage_path
            else:
                pre_local = None
                if existing is not None and existing.storage_path and not existing.file_pending:
                    pre_local = _trusted_local(existing.storage_path, check=verify_files)
                if _should_attempt_download(
                    row,
                    existing,
                    has_local_file=pre_local,
                    verify_files=verify_files,
                    retry_failed=retry_failed,
                ):
                    _check_cancel(cancel_check)
                    data, download_status = fetch_fdrs_document_bytes(
                        source_url,
                        timeout=download_timeout,
                        dry_run=dry_run,
                    )
                    save_bytes, file_pending = _resolve_download_outcome(
                        existing,
                        download_status,
                        data,
                        has_local_file=pre_local,
                        exists_cache=exists_cache,
                    )
                    if save_bytes and not dry_run:
                        aes = aes_by_id.get(int(row["assignment_entity_status_id"]))
                        if aes is None:
                            stats["download_errors"] += 1
                            logger.error(
                                "FDRS document missing assignment_entity_status_id=%s for import_key=%s",
                                row.get("assignment_entity_status_id"),
                                import_key,
                            )
                            file_pending = True
                            storage_path = existing.storage_path if existing else None
                        else:
                            storage_path = _save_fdrs_document_bytes(
                                data=save_bytes,
                                filename=row["filename"],
                                assignment_entity_status_id=aes.id,
                                entity_type=aes.entity_type,
                                entity_id=aes.entity_id,
                            )
                            exists_cache[(storage_path or "").strip()] = True
                            saved_now = True
                            stats["downloaded"] += 1
                    elif dry_run and download_status in (200, 206):
                        stats["downloaded"] += 1
                    elif download_status in (403, 404):
                        stats["pending"] += 1
                        if pre_local:
                            storage_path = existing.storage_path if existing else None
                        else:
                            storage_path = None
                    elif download_status not in (200, 206):
                        stats["download_errors"] += 1
                        if pre_local:
                            storage_path = existing.storage_path if existing else None
                        else:
                            storage_path = None
                    else:
                        stats["pending"] += 1
                        if pre_local:
                            storage_path = existing.storage_path if existing else None
                        else:
                            storage_path = None
                elif existing is not None:
                    if existing.storage_path and not existing.file_pending:
                        file_pending = False
                        storage_path = existing.storage_path
                    else:
                        file_pending = True
                        storage_path = existing.storage_path or None

            if download_files:
                if saved_now:
                    has_local_file = True
                elif storage_path and not file_pending:
                    has_local_file = _trusted_local(storage_path, check=verify_files)
                else:
                    has_local_file = False
                source_url_http_status = resolve_fdrs_source_url_http_status(
                    is_public=is_public_doc,
                    source_url=source_url,
                    file_pending=file_pending,
                    has_local_file=has_local_file,
                    probe_status=download_status,
                    existing_status=getattr(existing, "source_url_http_status", None) if existing else None,
                )
            elif existing is not None:
                source_url_http_status = existing.source_url_http_status
            else:
                source_url_http_status = None
            if (
                download_files
                and source_url_http_status is not None
                and not fdrs_url_is_downloadable(source_url_http_status)
            ):
                stats["url_unreachable"] += 1

            desired: Dict[str, Any] = {
                "assignment_entity_status_id": int(row["assignment_entity_status_id"]),
                "form_item_id": form_item_id,
                "filename": row["filename"],
                "source_url": row.get("source_url"),
                "thumbnail_source_url": row.get("thumbnail_url"),
                "language": row.get("language"),
                "document_type": row.get("document_type"),
                "period": row.get("period"),
                "is_public": is_public_doc,
                "status": doc_status,
                "file_pending": file_pending,
                "storage_path": storage_path,
                "source_url_http_status": source_url_http_status,
            }
            if modified_at:
                desired["uploaded_at"] = modified_at
            # Only overwrite when the catalog supplied a value, so a plan rebuilt from a
            # stored scan sheet (which has no uploader columns) cannot blank real names.
            created_at = _parse_fdrs_modified_at(row.get("created_at"))
            if created_at:
                desired["fdrs_created_at"] = created_at
            created_by = _clean_fdrs_person(row.get("created_by"))
            if created_by:
                desired["fdrs_created_by"] = created_by
            modified_by = _clean_fdrs_person(row.get("modified_by"))
            if modified_by:
                desired["fdrs_modified_by"] = modified_by

            def _count_document_status() -> None:
                if doc_status == DocumentStatus.APPROVED:
                    stats["status_approved"] += 1
                elif doc_status == DocumentStatus.REJECTED:
                    stats["status_rejected"] += 1
                else:
                    stats["status_pending"] += 1
                if existing is not None and previous_status != stored_document_status(doc_status):
                    stats["status_changed"] += 1

            row_changed = existing is None or _document_row_differs(existing, desired)
            if dry_run:
                if existing is None:
                    stats["inserted"] += 1
                elif row_changed:
                    stats["updated"] += 1
                else:
                    stats["unchanged"] += 1
                _count_document_status()
                continue

            if existing:
                # Assign only changed fields so an unchanged row stays clean and the
                # AIDocument before_flush hook does not query for it.
                new_aes_id = int(row["assignment_entity_status_id"])
                moved = existing.assignment_entity_status_id != new_aes_id
                if _apply_document_fields(existing, desired):
                    if moved:
                        stats["reassigned"] += 1
                    db.session.add(existing)
                    stats["updated"] += 1
                    _record_status(previous_status, stored_document_status(doc_status), row)
                else:
                    stats["unchanged"] += 1
            else:
                entry = SubmittedDocument(
                    assignment_entity_status_id=int(row["assignment_entity_status_id"]),
                    form_item_id=form_item_id,
                    filename=row["filename"],
                    storage_path=storage_path,
                    source_url=row.get("source_url"),
                    thumbnail_source_url=row.get("thumbnail_url"),
                    uploaded_at=uploaded_at,
                    uploaded_by_user_id=uploaded_by_user_id,
                    fdrs_created_by=created_by or None,
                    fdrs_modified_by=modified_by or None,
                    fdrs_created_at=created_at,
                    language=row.get("language"),
                    document_type=row.get("document_type"),
                    period=row.get("period"),
                    is_public=is_public_doc,
                    fdrs_import_key=import_key,
                    file_pending=file_pending,
                    source_url_http_status=source_url_http_status,
                    status=doc_status,
                )
                db.session.add(entry)
                existing_by_key[import_key] = entry
                stats["inserted"] += 1

            _count_document_status()

            if (
                batch_size
                and i % batch_size == 0
                and (stats["inserted"] + stats["updated"]) > 0
            ):
                db.session.commit()

            if i == 1 or i % _PROGRESS_REPORT_EVERY == 0 or i == total_rows:
                _emit_progress(
                    i,
                    message=_format_documents_upsert_progress(i, total_rows, stats),
                )
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            stats["errors"] += 1
            logger.error("FDRS document row error: %s", e)

    if not dry_run and (stats["inserted"] + stats["updated"]) > 0:
        db.session.commit()
    return stats


def run_fdrs_documents_sync(
    *,
    base_url: str,
    api_key: str,
    assignment_rows: List[Dict[str, Any]],
    years: Optional[List[int]] = None,
    uploaded_by_user_id: int,
    dry_run: bool = False,
    batch_size: int = 500,
    download_files: bool = False,
    verify_files: bool = False,
    retry_failed: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    change_recorder: Optional[Callable[[Dict[str, Any]], None]] = None,
    progress_start_pct: float = 82.0,
    progress_end_pct: float = 94.0,
) -> Dict[str, Any]:
    def _progress(**kwargs: Any) -> None:
        _check_cancel(cancel_check)
        if not progress_cb:
            return
        try:
            progress_cb(kwargs)
        except FdrsSyncCancelled:
            raise
        except Exception as e:
            logger.debug("documents progress_cb failed: %s", e)

    fetch_pct = progress_start_pct
    _progress(
        stage="fetch_documents",
        message="Fetching FDRS document list from IFRC API...",
        percent=fetch_pct,
        current=0,
        total=0,
    )
    documents = fetch_fdrs_documents_api(base_url, api_key)
    plan, summary = build_document_import_plan(
        documents,
        assignment_rows,
        sync_years=years,
        iso2_to_iso3=load_iso2_to_iso3(),
    )
    present_keys = set(summary.pop("present_import_keys", ()) or ())
    summary.pop("not_importable_keys", None)
    planned = int(summary.get("planned") or 0)
    plan_message = (
        f"FDRS documents: {planned} records to sync (metadata and status)"
        if not download_files
        else f"FDRS documents: {planned} records to sync (metadata and file download)"
    )
    _progress(
        stage="documents_plan",
        message=plan_message,
        percent=progress_start_pct,
        current=0,
        total=planned,
        extra={"documents_summary": summary},
    )
    doc_stats = upsert_fdrs_document_metadata(
        plan,
        uploaded_by_user_id=uploaded_by_user_id,
        dry_run=dry_run,
        batch_size=batch_size,
        download_files=download_files,
        verify_files=verify_files,
        retry_failed=retry_failed,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
        change_recorder=change_recorder,
        progress_start_pct=progress_start_pct,
        progress_end_pct=progress_end_pct,
    )
    try:
        removed, removal_errors = remove_fdrs_documents_missing_from_catalog(
            present_keys=present_keys,
            assignment_rows=assignment_rows,
            summary=summary,
            sync_years=years,
            dry_run=dry_run,
            batch_size=batch_size,
            change_recorder=change_recorder,
            cancel_check=cancel_check,
        )
        doc_stats["removed"] = removed
        doc_stats["errors"] = int(doc_stats.get("errors") or 0) + removal_errors
        doc_stats["issue_count"] = int(summary.get("issue_count") or 0)
    except FdrsSyncCancelled:
        raise
    except Exception as exc:
        logger.error("FDRS document removal failed: %s", exc, exc_info=True)
        doc_stats["removed"] = 0
        doc_stats["errors"] = int(doc_stats.get("errors") or 0) + 1
        doc_stats["issue_count"] = int(summary.get("issue_count") or 0)
    _progress(
        stage="documents_done",
        message=_format_documents_done_message(doc_stats),
        percent=progress_end_pct,
        current=planned,
        total=planned,
        extra={"documents_stats": doc_stats},
    )
    return {"documents_summary": summary, "documents_stats": doc_stats}


def scan_file_action(probe_status: Optional[int], *, needs_file: bool) -> str:
    """What the document scan should do with one catalog file.

    ``download`` fetches bytes (probe was 200/206, or there was no probe, and the
    row still needs a file). ``record_status`` writes a failed probe and does not
    download. ``skip`` leaves the stored file alone.
    """
    if probe_status in (None, 200, 206):
        return "download" if needs_file else "skip"
    return "record_status"


def iter_bounded_downloads(
    jobs: List[Dict[str, Any]],
    *,
    workers: int = _DOWNLOAD_WORKERS,
    fetch: Optional[Callable[..., Tuple[Optional[bytes], int]]] = None,
    timeout: int = _DEFAULT_DOWNLOAD_TIMEOUT,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Iterator[Tuple[Dict[str, Any], Optional[bytes], int]]:
    """Download document bytes with at most ``workers * 2`` jobs in flight.

    Worker threads only fetch bytes. Each yielded job carries ``peak_in_flight``.
    """
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    if fetch is None:
        fetch = fetch_fdrs_document_bytes
    worker_count = max(1, min(int(workers), 32))
    window = worker_count * 2
    peak = 0

    def _one(job: Dict[str, Any]) -> Tuple[Optional[bytes], int]:
        try:
            data, status = fetch(job["url"], timeout=timeout)
            return data, int(status)
        except FdrsSyncCancelled:
            raise
        except Exception as exc:
            logger.warning(
                "FDRS document download failed for %s: %s",
                str(job.get("url") or "")[:120],
                exc,
            )
            return None, -1

    pool = ThreadPoolExecutor(max_workers=worker_count)
    inflight: Dict[Any, Dict[str, Any]] = {}
    pending = iter(jobs)

    def _submit() -> bool:
        nonlocal peak
        try:
            job = next(pending)
        except StopIteration:
            return False
        inflight[pool.submit(_one, job)] = job
        peak = max(peak, len(inflight))
        return True

    try:
        for _ in range(window):
            if cancel_check and cancel_check():
                raise FdrsSyncCancelled()
            if not _submit():
                break
        while inflight:
            if cancel_check and cancel_check():
                raise FdrsSyncCancelled()
            done, _waiting = wait(set(inflight), return_when=FIRST_COMPLETED)
            for fut in done:
                job = inflight.pop(fut)
                data, status = fut.result()
                job["peak_in_flight"] = peak
                yield job, data, status
                if cancel_check and cancel_check():
                    raise FdrsSyncCancelled()
                _submit()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _probe_row_import_key(row: Dict[str, Any]) -> str:
    type_id = row.get("document_type_id")
    if type_id in (None, ""):
        type_id = row.get("document_typeId")
    return _fdrs_document_import_key(
        {
            "don_code": row.get("don_code"),
            "year": row.get("year"),
            "document_typeId": type_id,
            "name": row.get("name"),
        }
    )


def load_fdrs_assignment_rows(template_id: int) -> List[Dict[str, Any]]:
    """Assignment rows for document placement: period, ISO3, assignment id."""
    from app.extensions import db
    from app.models.assignments import AssignedForm, AssignmentEntityStatus
    from app.models.core import Country

    rows: List[Dict[str, Any]] = []
    query = (
        db.session.query(AssignedForm.period_name, AssignmentEntityStatus.id, Country.iso3)
        .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .join(Country, Country.id == AssignmentEntityStatus.entity_id)
        .filter(
            AssignedForm.template_id == int(template_id),
            AssignmentEntityStatus.entity_type == "country",
        )
    )
    for period_name, aes_id, iso3_raw in query.all():
        period = (period_name or "").strip()
        iso3 = (iso3_raw or "").strip() if iso3_raw else ""
        if aes_id is not None and period and iso3:
            rows.append(
                {
                    "period_name": period,
                    "iso3": iso3,
                    "assignment_entity_status_id": int(aes_id),
                }
            )
    return rows


def catalog_not_importable_keys(
    catalog_docs: List[Dict[str, Any]],
    *,
    template_id: int,
    years: Optional[List[int]] = None,
) -> Set[str]:
    """Import keys the country document importer will not store."""
    if not catalog_docs:
        return set()
    _plan, summary = build_document_import_plan(
        catalog_docs,
        load_fdrs_assignment_rows(template_id),
        sync_years=years,
        iso2_to_iso3=load_iso2_to_iso3(),
    )
    keys = set(summary.pop("not_importable_keys", ()) or ())
    summary.pop("present_import_keys", None)
    return keys


def download_pending_documents(
    documents: List[Any],
    *,
    probe_status: Optional[Dict[str, int]] = None,
    workers: int = _DOWNLOAD_WORKERS,
    dry_run: bool = False,
    download_timeout: int = _DEFAULT_DOWNLOAD_TIMEOUT,
    verify_files: bool = True,
    retry_failed: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, int]:
    """Download files for rows that need them, and record failed probe statuses.

    HTTP runs on worker threads. File saves and database writes stay on the
    caller thread. ``probe_status`` maps ``fdrs_import_key`` to the scan's HTTP
    status so a 403/404 is not fetched again.
    """
    from app.extensions import db
    from app.models.assignments import AssignmentEntityStatus

    stats = {
        "downloaded": 0,
        "pending": 0,
        "download_errors": 0,
        "url_unreachable": 0,
        "skipped": 0,
        "errors": 0,
        "peak_in_flight": 0,
        "status_written": 0,
    }
    if not documents:
        return stats

    exists_cache: Dict[str, bool] = {}
    probe_status = probe_status or {}
    jobs: List[Dict[str, Any]] = []
    doc_by_id = {int(doc.id): doc for doc in documents}

    def _emit(done: int, total: int, message: str) -> None:
        if not progress_cb:
            return
        try:
            progress_cb(
                {
                    "stage": "documents_download",
                    "message": message,
                    "current": done,
                    "total": total,
                    "percent": 90.0 + (4.0 * done / total) if total else 94.0,
                    "stats": dict(stats),
                }
            )
        except FdrsSyncCancelled:
            raise
        except Exception as exc:
            logger.debug("document download progress_cb failed: %s", exc)

    for doc in documents:
        _check_cancel(cancel_check)
        key = (getattr(doc, "fdrs_import_key", None) or "").strip()
        source_url = (getattr(doc, "source_url", None) or "").strip()
        probed = probe_status.get(key) if key else None
        row = {
            "source_url": source_url,
            "is_public": bool(getattr(doc, "is_public", False)),
            "download_private": (not bool(getattr(doc, "is_public", False))) and bool(source_url),
        }
        has_local = None
        if getattr(doc, "storage_path", None) and not getattr(doc, "file_pending", False):
            has_local = (
                cached_local_file_exists(doc.storage_path, exists_cache)
                if verify_files
                else True
            )
        # A fresh 200/206 probe is new evidence, even when the last sync stored 403.
        row_retry = retry_failed or probed in (200, 206)
        needs_file = _should_attempt_download(
            row,
            doc,
            has_local_file=has_local,
            verify_files=verify_files,
            retry_failed=row_retry,
        )
        action = scan_file_action(probed, needs_file=needs_file)
        if action == "skip":
            probed = probe_status.get(key) if key else None
            if probed in (200, 206) and doc.source_url_http_status != int(probed):
                doc.source_url_http_status = int(probed)
                if not dry_run:
                    db.session.add(doc)
                stats["status_written"] += 1
            stats["skipped"] += 1
            continue
        if action == "record_status":
            if has_local:
                stats["skipped"] += 1
                continue
            changed = False
            if not doc.file_pending:
                doc.file_pending = True
                changed = True
            if doc.is_public and doc.source_url_http_status != probed:
                doc.source_url_http_status = probed
                changed = True
            if changed and not dry_run:
                db.session.add(doc)
                stats["url_unreachable"] += 1
            elif changed:
                stats["url_unreachable"] += 1
            else:
                stats["skipped"] += 1
            continue
        if not source_url:
            stats["skipped"] += 1
            continue
        jobs.append(
            {
                "doc_id": int(doc.id),
                "url": source_url,
                "filename": doc.filename,
                "aes_id": doc.assignment_entity_status_id,
            }
        )

    aes_ids = {int(job["aes_id"]) for job in jobs if job.get("aes_id") is not None}
    aes_by_id = {}
    if aes_ids:
        for aes in AssignmentEntityStatus.query.filter(AssignmentEntityStatus.id.in_(aes_ids)).all():
            aes_by_id[int(aes.id)] = aes

    total = len(jobs)
    done = 0
    _emit(0, total, f"Downloading {total} FDRS document file(s)...")
    for job, data, status in iter_bounded_downloads(
        jobs,
        workers=workers,
        timeout=download_timeout,
        cancel_check=cancel_check,
    ):
        done += 1
        stats["peak_in_flight"] = max(stats["peak_in_flight"], int(job.get("peak_in_flight") or 0))
        doc = doc_by_id.get(int(job["doc_id"]))
        if doc is None:
            stats["errors"] += 1
            continue
        try:
            if status in (200, 206) and data and not dry_run:
                aes = aes_by_id.get(int(job["aes_id"])) if job.get("aes_id") is not None else None
                if aes is None:
                    stats["download_errors"] += 1
                    doc.file_pending = True
                else:
                    doc.storage_path = _save_fdrs_document_bytes(
                        data=data,
                        filename=job["filename"] or doc.filename,
                        assignment_entity_status_id=aes.id,
                        entity_type=aes.entity_type,
                        entity_id=aes.entity_id,
                    )
                    doc.file_pending = False
                    doc.source_url_http_status = None
                    stats["downloaded"] += 1
            elif status in (200, 206) and dry_run:
                stats["downloaded"] += 1
            else:
                doc.file_pending = True
                if doc.is_public and status not in (200, 206):
                    doc.source_url_http_status = status
                if status in (403, 404):
                    stats["pending"] += 1
                    stats["url_unreachable"] += 1
                else:
                    stats["download_errors"] += 1
            if not dry_run:
                db.session.add(doc)
        except FdrsSyncCancelled:
            raise
        except Exception as exc:
            stats["errors"] += 1
            logger.error("FDRS document save failed for %s: %s", job.get("doc_id"), exc)
        if done == 1 or done % 10 == 0 or done == total:
            _emit(done, total, f"Downloaded {stats['downloaded']} of {total} FDRS document file(s)")
    if not dry_run and (
        stats["downloaded"]
        or stats["url_unreachable"]
        or stats["pending"]
        or stats["download_errors"]
        or stats["status_written"]
    ):
        db.session.commit()
    return stats


def sync_scanned_documents(
    catalog_docs: List[Dict[str, Any]],
    probe_rows: List[Dict[str, Any]],
    *,
    template_id: int = 21,
    uploaded_by_user_id: int,
    years: Optional[List[int]] = None,
    workers: int = _DOWNLOAD_WORKERS,
    retry_failed: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Set[str], Dict[str, int]]:
    """Upsert catalog metadata, then download files the scan found reachable.

    Returns ``(not_importable_keys, download_stats)`` for the documents in
    *catalog_docs*. Callers classifying a wider sheet should build that set
    separately.
    """
    from app.models.documents import SubmittedDocument

    assignment_rows = load_fdrs_assignment_rows(template_id)
    plan, summary = build_document_import_plan(
        catalog_docs,
        assignment_rows,
        sync_years=years,
        iso2_to_iso3=load_iso2_to_iso3(),
    )
    not_importable = set(summary.pop("not_importable_keys", ()) or ())
    summary.pop("present_import_keys", None)
    upsert_fdrs_document_metadata(
        plan,
        uploaded_by_user_id=int(uploaded_by_user_id),
        download_files=False,
        dry_run=False,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
    )
    keys = [row["fdrs_import_key"] for row in plan if row.get("fdrs_import_key")]
    docs = (
        SubmittedDocument.query.filter(SubmittedDocument.fdrs_import_key.in_(keys)).all()
        if keys
        else []
    )
    probe: Dict[str, int] = {}
    for row in probe_rows:
        key = _probe_row_import_key(row)
        try:
            probe[key] = int(row.get("http_status"))
        except (TypeError, ValueError):
            continue
    targeted = [doc for doc in docs if (doc.fdrs_import_key or "") in probe]
    download_stats = download_pending_documents(
        targeted,
        probe_status=probe,
        workers=workers,
        verify_files=True,
        retry_failed=retry_failed,
        progress_cb=progress_cb,
        cancel_check=cancel_check,
    )
    return not_importable, download_stats
