"""F22 / SEC-2: every upload handler under ``app/`` must malware-scan before reading or storing. DB-free.

Sibling of ``tests/unit/test_plugins/test_plugin_upload_scanning.py`` (which covers ``plugins/`` and
``app/plugins/``). This one walks the rest of ``app/`` for ``request.files`` and fails when a file
neither calls ``check_upload_safe`` nor is allow-listed with a reason.
"""
import importlib
import inspect
import io
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask
from werkzeug.datastructures import FileStorage

BACKOFFICE = Path(__file__).resolve().parents[3]
APP = BACKOFFICE / "app"
UPLOAD_USE = re.compile(r"\brequest\.files\b")
SKIP_PARTS = {"templates", "static", "plugins", "tests", "__pycache__"}

# Files that read ``request.files`` without calling ``check_upload_safe`` themselves.
# Every entry needs a written reason and a test below that proves the delegate scans.
ALLOWED_WITHOUT_DIRECT_SCAN = {
    "app/routes/admin/ai_management.py": (
        "Guidance upload only hands the FileStorage to save_guidance_document(), which calls "
        "check_upload_safe() before anything is stored (test_delegates_scan)."
    ),
    "app/routes/api/mobile/entity_documents.py": (
        "The multipart 'document' part is only passed to replace_submitted_document_file(), which "
        "scans before the old file is touched (test_delegates_scan)."
    ),
    "app/routes/excel.py": (
        "Assignment Excel import validates through assignment_excel_upload_error(), which ends with "
        "check_upload_safe() (test_delegates_scan, test_assignment_excel_gate_*)."
    ),
    "app/services/imports/structured_excel_routes.py": (
        "UPR/FDRS/PNS structured Excel routes validate through assignment_excel_upload_error(), "
        "which ends with check_upload_safe() (test_delegates_scan)."
    ),
    "app/routes/forms/submission.py": (
        "Public/entry form posts only log request.files keys and sum upload sizes; the files are "
        "stored by FormDataService -> services/forms/processors/document.py, which scans "
        "(test_delegates_scan)."
    ),
    "app/routes/admin/chatgpt_plugin_review.py": (
        "The review walkthrough upload is handed to save_review_demo_upload(), which calls "
        "check_upload_safe() before the file is stored (test_delegates_scan)."
    ),
}

# Flask-WTF FileField forms never mention ``request.files``; their consumers must go through
# ``_save_logo_file`` (scanned) or the content-management resource routes (scanned). A new
# FileField form fails this list so the author has to route it through the scanner.
FILEFIELD_FORMS = {
    "app/forms/content/resource_forms.py": "app/routes/admin/content_management.py",
    "app/forms/organization/forms.py": "app/routes/admin/system_admin/helpers.py",
    "app/forms/system/indicator_bank_forms.py": "app/routes/admin/system_admin/helpers.py",
    "app/forms/system/indicator_spef_forms.py": "app/routes/admin/system_admin/helpers.py",
}


def _rel(path: Path) -> str:
    return path.relative_to(BACKOFFICE).as_posix()


def _read(rel: str) -> str:
    return (BACKOFFICE / rel).read_text(encoding="utf-8")


def _app_sources():
    for path in APP.rglob("*.py"):
        parts = set(path.relative_to(BACKOFFICE).parts)
        if parts & SKIP_PARTS or path.name.startswith("test_"):
            continue
        yield path


def test_every_app_upload_handler_references_check_upload_safe():
    offenders = []
    for path in _app_sources():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if not UPLOAD_USE.search(text) or "check_upload_safe" in text:
            continue
        if _rel(path) in ALLOWED_WITHOUT_DIRECT_SCAN:
            continue
        offenders.append(_rel(path))
    assert not offenders, (
        "These app files read request.files without check_upload_safe "
        f"(app/utils/files/file_scanning.py): {offenders}. Scan before reading/storing, or allow-list with a reason."
    )


def test_allow_list_entries_are_real_and_justified():
    for rel, reason in ALLOWED_WITHOUT_DIRECT_SCAN.items():
        path = BACKOFFICE / rel
        assert path.exists(), f"stale allow-list entry {rel}"
        text = path.read_text(encoding="utf-8")
        assert UPLOAD_USE.search(text), f"{rel} no longer reads request.files; drop it"
        assert "check_upload_safe" not in text, f"{rel} scans directly now; drop it from the allow-list"
        assert len(reason.strip()) > 30


def test_filefield_forms_are_known_and_their_consumer_scans():
    found = set()
    for path in (APP / "forms").rglob("*.py"):
        if re.search(r"\bFileField\(", path.read_text(encoding="utf-8")):
            found.add(_rel(path))
    assert found == set(FILEFIELD_FORMS), (
        f"FileField forms changed: {sorted(found ^ set(FILEFIELD_FORMS))}. Route the upload through "
        "check_upload_safe and register the form here."
    )
    for consumer in set(FILEFIELD_FORMS.values()):
        assert "check_upload_safe(" in _read(consumer), consumer


def test_delegates_scan():
    assert "check_upload_safe(file_storage" in _read("app/services/documents/guidance_document_service.py")
    assert "save_guidance_document(" in _read("app/routes/admin/ai_management.py")

    edit = _read("app/services/documents/entity_document_edit.py")
    assert "check_upload_safe(file_storage" in edit
    assert "replace_submitted_document_file(" in _read("app/routes/api/mobile/entity_documents.py")

    access = _read("app/services/imports/assignment_excel_access.py")
    assert "check_upload_safe(excel_file" in access
    assert "assignment_excel_upload_error(" in _read("app/routes/excel.py")
    assert _read("app/services/imports/structured_excel_routes.py").count("assignment_excel_upload_error(") == 2

    assert "check_upload_safe(" in _read("app/services/forms/processors/document.py")
    assert "process_form_submission(" in _read("app/routes/forms/submission.py")

    assert "check_upload_safe(file_storage" in _read("app/services/public/chatgpt_plugin_review.py")
    assert "save_review_demo_upload(" in _read("app/routes/admin/chatgpt_plugin_review.py")


# (file, handler anchor, scan marker, first read/parse/store marker)
ORDERING = [
    ("app/routes/admin/organization/import_export.py", "def import_countries", "check_upload_safe(file", "read_excel_safe(file)"),
    ("app/routes/admin/organization/import_export.py", "def import_national_societies", "check_upload_safe(file", "read_excel_safe(file)"),
    ("app/routes/admin/form_builder/ai_assist.py", "def ai_extract_document", "check_upload_safe(file", "file.save("),
    ("app/routes/admin/form_builder/ai_assist.py", "def ai_extract_image", "check_upload_safe(file", "file.read()"),
    ("app/routes/admin/form_builder/image_assets.py", "def upload_template_image_asset", "check_upload_safe(file", "upload_template_image("),
    ("app/routes/admin/form_builder/kobo.py", "def kobo_data_import_validate", "check_upload_safe(f,", "f.read()"),
    ("app/routes/admin/form_builder/kobo.py", "def kobo_data_import_analyze", "check_upload_safe(f,", "f.read()"),
    ("app/routes/admin/form_builder/templates.py", "def validate_excel_import", "check_upload_safe(excel_file", "validate_import_file("),
    ("app/routes/admin/form_builder/templates.py", "def validate_kobo_import", "check_upload_safe(kobo_file", "validate_kobo_xls("),
    ("app/routes/admin/form_builder/templates.py", "def import_kobo_xls", "check_upload_safe(kobo_file", "KoboXlsImportService.import_kobo_xls("),
    ("app/routes/admin/form_builder/templates.py", "def new_template", "check_upload_safe(excel_file", "TemplateExcelService.import_template("),
    ("app/routes/admin/form_builder/templates.py", "def import_template_excel", "check_upload_safe(excel_file", "TemplateExcelService.import_template("),
    ("app/routes/admin/validation_questions.py", "def validation_questions_import", "check_upload_safe(file", "import_question_updates("),
    ("app/routes/admin/settings.py", "def branding_assets_upload", "check_upload_safe(_upload", "upload_organization_logo(logo_f)"),
    ("app/routes/admin/system_admin/lookups.py", "def import_lookup_list", "check_upload_safe(file", "parse_csv_or_excel_to_rows("),
    ("app/routes/admin/system_admin/lookups.py", "def import_into_lookup_list", "check_upload_safe(file", "parse_csv_or_excel_to_rows("),
    ("app/routes/admin/system_admin/indicator_bank.py", "def import_common_words", "check_upload_safe(file", "read_excel_safe(file)"),
    ("app/routes/admin/system_admin/helpers.py", "def _save_logo_file", "check_upload_safe(file_storage", "save_sector_logo("),
    ("app/routes/admin/utilities/import_export.py", "def preview_indicator_import", "check_upload_safe(file", "file.save("),
    ("app/routes/admin/utilities/translations.py", "def import_translations", "check_upload_safe(file", "import polib"),
    ("app/routes/forms/export.py", "def _import_excel_impl", "check_upload_safe(excel_file", "ExcelService.load_workbook("),
    ("app/routes/excel.py", "assignment_excel_upload_error(excel_file", "assignment_excel_upload_error(excel_file", "ExcelService.load_workbook(excel_file)"),
    ("app/services/imports/structured_excel_routes.py", "def validate_template", "assignment_excel_upload_error(excel_file)", "excel_file.read()"),
    ("app/services/imports/structured_excel_routes.py", "def import_template", "assignment_excel_upload_error(excel_file)", "excel_file.read()"),
]


@pytest.mark.parametrize("rel,anchor,scan,read", ORDERING, ids=[f"{o[0]}::{o[1]}" for o in ORDERING])
def test_scan_runs_before_the_file_is_read_parsed_or_stored(rel, anchor, scan, read):
    text = _read(rel)
    start = text.index(anchor)
    scan_at = text.index(scan, start)
    read_at = text.index(read, start)
    assert scan_at < read_at, f"{rel}: scan must precede {read}"


def test_assignment_excel_gate_scans_after_the_cheap_checks():
    text = _read("app/services/imports/assignment_excel_access.py")
    start = text.index("def assignment_excel_upload_error")
    assert text.index("exceeds the maximum", start) < text.index("check_upload_safe(excel_file", start)


def test_scanner_label_never_carries_file_contents():
    """Every call passes a filename-ish label, never the bytes (no ``.read()`` inside the call)."""
    pattern = re.compile(r"check_upload_safe\(([^)]*)\)")
    for path in _app_sources():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for match in pattern.finditer(text):
            assert ".read(" not in match.group(1), f"{_rel(path)}: {match.group(0)}"


class TestAssignmentExcelGate:
    """Behaviour of the shared validation gate used by routes/excel.py and the structured Excel routes."""

    def _upload(self, name="book.xlsx", payload=b"PK\x03\x04data"):
        return FileStorage(stream=io.BytesIO(payload), filename=name)

    def test_gate_rejects_when_scanner_rejects(self):
        from app.services.imports import assignment_excel_access as mod

        with patch("app.utils.files.file_scanning.check_upload_safe", return_value="blocked by scanner") as scan:
            assert mod.assignment_excel_upload_error(self._upload()) == "blocked by scanner"
        scan.assert_called_once()
        assert scan.call_args.kwargs.get("label") == "book.xlsx"

    def test_gate_passes_when_scanner_accepts(self):
        from app.services.imports import assignment_excel_access as mod

        with patch("app.utils.files.file_scanning.check_upload_safe", return_value=None):
            assert mod.assignment_excel_upload_error(self._upload()) is None

    def test_cheap_checks_run_before_the_scanner(self):
        from app.services.imports import assignment_excel_access as mod

        with patch("app.utils.files.file_scanning.check_upload_safe", return_value=None) as scan:
            assert mod.assignment_excel_upload_error(self._upload("notes.txt"))  # wrong extension
            assert mod.assignment_excel_upload_error(None)
            assert mod.assignment_excel_upload_error(self._upload(payload=b"x" * 20), max_bytes=10)  # too big
        scan.assert_not_called()


class TestSaveLogoFile:
    """The FileField logo/icon choke point scans before saving and reports why it refused."""

    @pytest.fixture
    def helpers(self):
        return importlib.import_module("app.routes.admin.system_admin.helpers")

    @pytest.fixture
    def flask_app(self):
        app = Flask(__name__)
        app.secret_key = "test"
        return app

    def _upload(self):
        return FileStorage(stream=io.BytesIO(b"\x89PNG\r\n"), filename="logo.png")

    def test_infected_logo_is_not_saved_and_user_is_told(self, helpers, flask_app):
        with flask_app.test_request_context("/"):
            with patch.object(helpers, "check_upload_safe", return_value="infected") as scan, patch.object(
                helpers, "save_sector_logo"
            ) as save, patch.object(helpers, "flash") as flash:
                assert helpers._save_logo_file(self._upload(), "Health") is None
        scan.assert_called_once()
        save.assert_not_called()
        flash.assert_called_once_with("infected", "danger")

    def test_clean_logo_is_saved(self, helpers, flask_app):
        with flask_app.test_request_context("/"):
            with patch.object(helpers, "check_upload_safe", return_value=None), patch.object(
                helpers, "save_sector_logo", return_value="health.png"
            ) as save:
                assert helpers._save_logo_file(self._upload(), "Health") == "health.png"
        save.assert_called_once()


class TestFormBuilderImageRoute:
    """JSON error convention for the AI image extraction route when the scanner rejects."""

    def test_ai_extract_image_returns_400_json_and_never_reads_bytes(self):
        module = importlib.import_module("app.routes.admin.form_builder.ai_assist")
        view = inspect.unwrap(module.ai_extract_image)
        flask_app = Flask(__name__)
        flask_app.secret_key = "test"
        upload = FileStorage(stream=io.BytesIO(b"\x89PNG\r\n"), filename="form.png", content_type="image/png")
        with flask_app.test_request_context(
            "/", method="POST", data={"file": upload}, content_type="multipart/form-data"
        ):
            with patch.object(module, "_ai_beta_denied_response", return_value=None), patch.object(
                module, "validate_upload_extension_and_mime", return_value=(True, None, ".png")
            ), patch.object(module, "check_upload_safe", return_value="Upload rejected by scanner"), patch.object(
                module, "_extract_form_image_with_vision"
            ) as vision:
                response = view()
        resp, status = response if isinstance(response, tuple) else (response, response.status_code)
        assert status == 400
        assert b"Upload rejected by scanner" in resp.get_data()
        vision.assert_not_called()
