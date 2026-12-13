"""FDRS sync efficiency: downloads, unchanged rows, imputed cache, payload reuse."""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
imports_dir = os.path.join(backoffice_dir, "scripts", "imports")
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
for p in (backoffice_dir, fdrs_scripts, imports_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_assignment_status_sync import (  # noqa: E402
    fetch_section_workflow_rows,
    workflow_fetch_reuses_reported_payload,
)
from fdrs_data_fetcher import (  # noqa: E402
    fetch_imputed_from_kpi_api,
    load_imputed_cache,
    save_imputed_cache,
)
from fdrs_documents_sync import (  # noqa: E402
    build_document_import_plan,
    cached_local_file_exists,
    download_pending_documents,
    iter_bounded_downloads,
    scan_file_action,
    upsert_fdrs_document_metadata,
)
from fdrs_sync_constants import (  # noqa: E402
    FdrsSyncCancelled,
    fdrs_section_workflow_kpi_codes,
)


def test_cached_local_file_exists_checks_storage_once(monkeypatch):
    calls = {"n": 0}

    def _exists(_path):
        calls["n"] += 1
        return True

    monkeypatch.setattr("fdrs_documents_sync._fdrs_local_file_exists", _exists)
    cache = {}
    assert cached_local_file_exists("country/1/9/file.pdf", cache) is True
    assert cached_local_file_exists("country/1/9/file.pdf", cache) is True
    assert calls["n"] == 1


def test_scan_file_action_downloads_only_reachable_rows_that_need_a_file():
    assert scan_file_action(200, needs_file=True) == "download"
    assert scan_file_action(206, needs_file=True) == "download"
    assert scan_file_action(None, needs_file=True) == "download"
    assert scan_file_action(200, needs_file=False) == "skip"
    assert scan_file_action(404, needs_file=True) == "record_status"
    assert scan_file_action(403, needs_file=False) == "record_status"


def test_global_catalog_rows_are_not_importable():
    documents = [
        {
            "don_code": "DUS001",
            "iso3": "USA",
            "document_type": "EveryoneCounts",
            "document_typeId": 9,
            "year": 2024,
            "name": "ec.pdf",
            "Public": 1,
            "ApprovalStatus": "Validated (Public)",
        }
    ]
    assignment_rows = [
        {"period_name": "2024", "iso3": "USA", "assignment_entity_status_id": 99},
    ]
    _plan, summary = build_document_import_plan(documents, assignment_rows)
    assert summary["planned"] == 0
    assert summary["skipped_global_type"] == 1
    assert len(summary["not_importable_keys"]) == 1


def test_bounded_downloads_keep_the_in_flight_window(monkeypatch):
    current = {"n": 0, "peak": 0}
    lock = threading.Lock()

    def fetch(url, timeout=120):
        with lock:
            current["n"] += 1
            current["peak"] = max(current["peak"], current["n"])
        time.sleep(0.05)
        with lock:
            current["n"] -= 1
        return b"pdf", 200

    jobs = [{"url": f"https://example.test/{i}.pdf"} for i in range(12)]
    peaks = []
    for job, data, status in iter_bounded_downloads(jobs, workers=2, fetch=fetch):
        peaks.append(job["peak_in_flight"])
        assert data == b"pdf"
        assert status == 200
    assert len(peaks) == 12
    assert max(peaks) <= 4
    assert current["peak"] <= 2


def test_bounded_downloads_honour_cancel():
    started = threading.Event()
    calls = {"n": 0}

    def fetch(url, timeout=120):
        calls["n"] += 1
        started.set()
        time.sleep(0.2)
        return b"pdf", 200

    jobs = [{"url": f"https://example.test/{i}.pdf"} for i in range(20)]
    with pytest.raises(FdrsSyncCancelled):
        list(
            iter_bounded_downloads(
                jobs,
                workers=2,
                fetch=fetch,
                cancel_check=started.is_set,
            )
        )
    assert calls["n"] < 20


def test_parallel_imputed_fetch_matches_serial_order(monkeypatch):
    def _get(url, api_key=None, timeout=30, headers=None):
        if "KPI_A_IP" in url:
            rows = [{"doncode": "D1", "value": "9", "source": "I"}]
        else:
            rows = [
                {"doncode": "D2", "value": "1", "source": "R"},
                {"doncode": "D2", "value": "4", "source": "I"},
            ]
        return rows

    monkeypatch.setattr("fdrs_data_fetcher._get", _get)
    kwargs = dict(
        valid_kpi_codes=["KPI_A_IP", "KPI_B_IP"],
        years=[2024],
    )
    serial = fetch_imputed_from_kpi_api(workers=1, **kwargs)
    parallel = fetch_imputed_from_kpi_api(workers=2, **kwargs)
    assert serial == parallel
    assert [row["KPI_code"] for row in serial] == ["KPI_A", "KPI_B"]
    assert all(row["source"] == "I" for row in serial)


def test_imputed_cache_expires(tmp_path, monkeypatch):
    rows = [{"DonCode": "D1", "year": 2024, "KPI_code": "KPI_A", "value": "9", "source": "I"}]
    save_imputed_cache(str(tmp_path), "https://example.test", [2024], rows)
    monkeypatch.setenv("FDRS_IMPUTED_CACHE_TTL_HOURS", "24")
    assert load_imputed_cache(str(tmp_path), "https://example.test", [2024]) == rows

    path = next(tmp_path.glob("imputed_*.json"))
    old = time.time() - (48 * 3600)
    os.utime(path, (old, old))
    assert load_imputed_cache(str(tmp_path), "https://example.test", [2024]) is None


def test_workflow_payload_reuse_follows_minstatus(monkeypatch):
    assert workflow_fetch_reuses_reported_payload(100) is True
    assert workflow_fetch_reuses_reported_payload(0) is True
    assert workflow_fetch_reuses_reported_payload(300) is False

    def _boom(*_args, **_kwargs):
        raise AssertionError("workflow fetch should reuse the supplied payload")

    monkeypatch.setattr("fdrs_assignment_status_sync.urllib.request.urlopen", _boom)
    kpi = fdrs_section_workflow_kpi_codes()[0]
    rows = fetch_section_workflow_rows(
        "https://example.test",
        "key",
        raw_rows=[
            {
                "KPICode": kpi,
                "DonCode": "ABC",
                "Year": 2024,
                "BoolValue": True,
                "State": 300,
            },
            {"KPICode": "KPI_NOT_WORKFLOW", "DonCode": "ABC", "Year": 2024, "BoolValue": True},
        ],
    )
    assert len(rows) == 1
    assert rows[0]["KPI_code"] == kpi
    assert rows[0]["value"] is True


def test_unchanged_document_makes_no_write_and_no_ai_query(db_session):
    from sqlalchemy import event

    from app.extensions import db
    from tests.factories import create_test_assignment_entity_status, create_test_user

    user = create_test_user(db_session)
    aes = create_test_assignment_entity_status(db_session, period_name="2024")
    plan = [
        {
            "fdrs_import_key": "a" * 64,
            "assignment_entity_status_id": aes.id,
            "form_item_id": None,
            "filename": "annual.pdf",
            "source_url": "https://example.test/annual.pdf",
            "thumbnail_url": None,
            "language": "en",
            "document_type": "Annual Report",
            "period": "2024",
            "is_public": True,
            "status": "approved",
            "iso3": "USA",
            "year": "2024",
        }
    ]
    first = upsert_fdrs_document_metadata(plan, uploaded_by_user_id=user.id, download_files=False)
    assert first["inserted"] == 1

    statements = []

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", _before)
    try:
        second = upsert_fdrs_document_metadata(plan, uploaded_by_user_id=user.id, download_files=False)
    finally:
        event.remove(db.engine, "before_cursor_execute", _before)

    assert second["unchanged"] == 1
    assert second["updated"] == 0
    joined = "\n".join(statements).lower()
    assert "ai_document" not in joined
    assert "update submitted_document" not in joined


def test_document_sync_stores_fdrs_uploader_and_fills_existing_rows(db_session):
    from app.models.documents import SubmittedDocument
    from tests.factories import create_test_assignment_entity_status, create_test_user

    user = create_test_user(db_session)
    aes = create_test_assignment_entity_status(db_session, period_name="2024")
    row = {
        "fdrs_import_key": "d" * 64,
        "assignment_entity_status_id": aes.id,
        "form_item_id": None,
        "filename": "plan.pdf",
        "source_url": "https://example.test/plan.pdf",
        "thumbnail_url": None,
        "language": "en",
        "document_type": "Strategic Plan",
        "period": "2024",
        "is_public": True,
        "status": "approved",
        "iso3": "USA",
        "year": "2024",
        "modified_at": "2025-02-01T10:00:00",
    }

    # Older row imported before the uploader was kept: only the sync account is known.
    upsert_fdrs_document_metadata([row], uploaded_by_user_id=user.id, download_files=False)
    stored = SubmittedDocument.query.filter_by(fdrs_import_key="d" * 64).one()
    assert stored.fdrs_created_by is None

    with_uploader = dict(
        row,
        created_at="2025-01-15T08:30:00",
        created_by="Jane Doe",
        modified_by="jane.doe@example.org",
    )
    stats = upsert_fdrs_document_metadata([with_uploader], uploaded_by_user_id=user.id, download_files=False)
    assert stats["updated"] == 1
    db_session.refresh(stored)
    assert stored.fdrs_created_by == "Jane Doe"
    assert stored.fdrs_modified_by == "jane.doe@example.org"
    assert stored.fdrs_created_at.isoformat() == "2025-01-15T08:30:00"
    assert stored.uploaded_by_user_id == user.id

    # A plan without uploader fields (rebuilt from a scan sheet) must not blank the names.
    again = upsert_fdrs_document_metadata([row], uploaded_by_user_id=user.id, download_files=False)
    assert again["updated"] == 0
    db_session.refresh(stored)
    assert stored.fdrs_created_by == "Jane Doe"


def test_download_pending_fetches_only_reachable_rows(db_session, monkeypatch):
    from app.models.documents import SubmittedDocument
    from tests.factories import create_test_assignment_entity_status, create_test_user

    user = create_test_user(db_session)
    aes = create_test_assignment_entity_status(db_session, period_name="2024")
    ok = SubmittedDocument(
        assignment_entity_status_id=aes.id,
        filename="ok.pdf",
        source_url="https://example.test/ok.pdf",
        uploaded_by_user_id=user.id,
        fdrs_import_key="b" * 64,
        file_pending=True,
        is_public=True,
        status="approved",
    )
    missing = SubmittedDocument(
        assignment_entity_status_id=aes.id,
        filename="missing.pdf",
        source_url="https://example.test/missing.pdf",
        uploaded_by_user_id=user.id,
        fdrs_import_key="c" * 64,
        file_pending=True,
        is_public=True,
        status="approved",
    )
    db_session.add_all([ok, missing])
    db_session.commit()

    fetched = []

    def fetch(url, timeout=120, dry_run=False):
        fetched.append(url)
        if url.endswith("ok.pdf"):
            return b"%PDF-1.4", 200
        return None, 404

    monkeypatch.setattr("fdrs_documents_sync.fetch_fdrs_document_bytes", fetch)
    monkeypatch.setattr(
        "fdrs_documents_sync._save_fdrs_document_bytes",
        lambda **_kwargs: "country/1/1/ok.pdf",
    )
    stats = download_pending_documents(
        [ok, missing],
        probe_status={"b" * 64: 200, "c" * 64: 404},
        workers=2,
        verify_files=False,
    )
    assert fetched == ["https://example.test/ok.pdf"]
    assert stats["downloaded"] == 1
    assert stats["url_unreachable"] == 1
    db_session.refresh(ok)
    db_session.refresh(missing)
    assert ok.file_pending is False
    assert ok.storage_path == "country/1/1/ok.pdf"
    assert missing.file_pending is True
    assert missing.source_url_http_status == 404
