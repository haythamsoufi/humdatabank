"""F2 / SEC-2: every plugin upload handler must malware-scan the file before it is read or stored. DB-free."""
import importlib
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask

BACKOFFICE = Path(__file__).resolve().parents[3]
SCAN_ROOTS = (BACKOFFICE / "plugins", BACKOFFICE / "app" / "plugins")
UPLOAD_USE = re.compile(r"\brequest\.files\b")

# Files that read ``request.files`` without calling ``check_upload_safe`` themselves.
# Each entry needs a written reason; ``None`` means "scanned elsewhere" and names the check below.
ALLOWED_WITHOUT_DIRECT_SCAN = {
    "plugins/upr/documents/guidance.py": (
        "The route only passes the FileStorage to save_guidance_document(), which calls "
        "check_upload_safe() before anything is stored (asserted in test_guidance_service_scans)."
    ),
}


def _plugin_sources():
    for root in SCAN_ROOTS:
        for path in root.rglob("*.py"):
            parts = path.relative_to(BACKOFFICE).parts
            if "tests" in parts or "__pycache__" in parts or path.name.startswith("test_"):
                continue
            yield path


def _rel(path: Path) -> str:
    return path.relative_to(BACKOFFICE).as_posix()


def test_every_plugin_upload_handler_references_check_upload_safe():
    offenders = []
    for path in _plugin_sources():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if not UPLOAD_USE.search(text):
            continue
        if "check_upload_safe" in text:
            continue
        if _rel(path) in ALLOWED_WITHOUT_DIRECT_SCAN:
            continue
        offenders.append(_rel(path))
    assert not offenders, (
        "These plugin files read request.files without check_upload_safe "
        f"(app/utils/files/file_scanning.py): {offenders}. Scan before reading/storing, or allow-list with a reason."
    )


def test_allow_list_entries_are_real_and_justified():
    for rel, reason in ALLOWED_WITHOUT_DIRECT_SCAN.items():
        path = BACKOFFICE / rel
        assert path.exists(), f"stale allow-list entry {rel}"
        assert UPLOAD_USE.search(path.read_text(encoding="utf-8")), f"{rel} no longer reads request.files; drop it"
        assert len(reason.strip()) > 30


def test_guidance_service_scans():
    source = (BACKOFFICE / "app" / "services" / "documents" / "guidance_document_service.py").read_text(
        encoding="utf-8"
    )
    assert "check_upload_safe(file_storage" in source
    assert source.index("check_upload_safe(file_storage") < source.index("storage.upload(")


@pytest.mark.parametrize(
    "rel,expected_calls",
    [
        ("plugins/nsd_projects/routes.py", 1),
        ("plugins/global_award/routes.py", 1),
        ("plugins/upr/excel/import_routes.py", 1),
        ("plugins/upr/excel/assignment_routes.py", 1),  # one shared helper covers four routes
        ("plugins/upr/routes.py", 3),
        ("plugins/emergency_operations_monitoring/routes.py", 2),
        ("plugins/ifrc/pb_progress/routes.py", 1),
    ],
)
def test_each_upload_site_scans_before_reading(rel, expected_calls):
    text = (BACKOFFICE / rel).read_text(encoding="utf-8")
    assert len(re.findall(r"check_upload_safe\(", text)) >= expected_calls


def test_scan_runs_before_the_file_is_read_in_every_handler():
    """Within each handler the scan call must come before the first ``.read(`` of the upload."""
    checks = {
        "plugins/nsd_projects/routes.py": ("def upload()", "check_upload_safe(f", "f.read()"),
        "plugins/upr/excel/import_routes.py": ("def upload()", "check_upload_safe(f", "f.read()"),
        "plugins/upr/routes.py": ("def secondary_upload", "check_upload_safe(upload", "upload.read()"),
        "plugins/global_award/routes.py": ("def _run_import", "check_upload_safe(upload", "upload.read()"),
        "plugins/emergency_operations_monitoring/routes.py": ("def excel_route", "check_upload_safe(upload", "upload.read("),
        "plugins/ifrc/pb_progress/routes.py": ("def upload_excel", "check_upload_safe(file", "store_excel("),
    }
    for rel, (anchor, scan, read) in checks.items():
        text = (BACKOFFICE / rel).read_text(encoding="utf-8")
        start = text.index(anchor)
        scan_at = text.index(scan, start)
        read_at = text.index(read, start)
        assert scan_at < read_at, f"{rel}: scan must precede {read}"


class TestUprAssignmentExcelHelper:
    """Behavioural check of the shared helper behind the four UPR assignment import routes."""

    @pytest.fixture
    def module(self):
        return importlib.import_module("plugins.upr.excel.assignment_routes")

    @pytest.fixture
    def flask_app(self):
        app = Flask(__name__)
        app.secret_key = "test"
        app.add_url_rule("/a/<int:aes_id>", endpoint="assignments.view_assignment", view_func=lambda aes_id: "")
        return app

    def _call(self, module, flask_app, scan_result, *, is_ajax):
        upload = type("U", (), {"filename": "book.xlsx"})()
        with flask_app.test_request_context("/x"), \
                patch.object(module, "assignment_excel_upload_error", return_value=None), \
                patch.object(module, "check_upload_safe", return_value=scan_result) as scan:
            result = module._validate_excel_upload(upload, is_ajax=is_ajax, aes_id=5)
        return result, scan

    def test_infected_upload_is_rejected_with_the_scanner_message(self, module, flask_app):
        result, scan = self._call(module, flask_app, "The file was rejected because it may contain malware.", is_ajax=True)
        scan.assert_called_once()
        response = result[0] if isinstance(result, tuple) else result
        assert response.status_code == 400
        assert b"malware" in response.get_data()

    def test_non_ajax_rejection_redirects(self, module, flask_app):
        result, _scan = self._call(module, flask_app, "rejected", is_ajax=False)
        assert result.status_code == 302

    def test_clean_upload_passes(self, module, flask_app):
        result, scan = self._call(module, flask_app, None, is_ajax=True)
        assert result is None
        scan.assert_called_once()

    def test_scan_is_skipped_when_basic_validation_already_failed(self, module, flask_app):
        upload = type("U", (), {"filename": "book.txt"})()
        with flask_app.test_request_context("/x"), \
                patch.object(module, "assignment_excel_upload_error", return_value="Invalid file type."), \
                patch.object(module, "check_upload_safe") as scan:
            module._validate_excel_upload(upload, is_ajax=True, aes_id=5)
        scan.assert_not_called()
