"""Uploaded NSD workbooks keep the original file name, and live in plugin storage (not on the container)."""
import json
from datetime import datetime, timezone

import pytest
from flask import Flask

from app.services.platform import plugin_storage as core_plugin_storage
from app.services.platform.plugin_storage import InMemoryStorageService
from plugins.nsd_projects import routes

CATEGORY = "plugins/nsd_projects"


@pytest.fixture
def storage(monkeypatch):
    memory = InMemoryStorageService()
    monkeypatch.setattr(core_plugin_storage, "storage_service", memory)
    app = Flask(__name__)
    with app.app_context():
        yield memory


def test_list_disk_files_shows_the_original_name(storage):
    file_id = "a" * 32
    storage.upload(CATEGORY, f"import_uploads/{file_id}.xlsx", b"PK")
    storage.upload(
        CATEGORY,
        f"import_uploads/{file_id}.meta.json",
        json.dumps({
            "filename": "CBF master.xlsx",
            "size": 12,
            "uploaded_at": "2026-11-18T10:15:00+00:00",
        }).encode("utf-8"),
    )
    rows = routes.list_disk_files()
    assert len(rows) == 1
    assert rows[0]["name"] == "CBF master.xlsx"
    assert rows[0]["note"] == "Uploaded master workbook"
    assert rows[0]["file_id"] == file_id
    assert rows[0]["size_label"] == "12 B"
    assert rows[0]["modified_at"] == datetime(2026, 11, 18, 10, 15, tzinfo=timezone.utc)


def test_list_disk_files_hides_the_storage_id_when_the_name_was_not_kept(storage):
    file_id = "b" * 32
    storage.upload(CATEGORY, f"import_uploads/{file_id}.xlsx", b"PK")
    rows = routes.list_disk_files()
    assert rows[0]["name"] == "Uploaded workbook"
    assert file_id not in rows[0]["name"]
    assert "not stored" in rows[0]["note"]
    assert rows[0]["file_id"] == file_id
    assert rows[0]["size_label"] == "2 B"


def test_delete_stored_file_removes_the_workbook_and_its_name(storage):
    file_id = "e" * 32
    storage.upload(CATEGORY, f"import_uploads/{file_id}.xlsx", b"PK")
    storage.upload(
        CATEGORY,
        f"import_uploads/{file_id}.meta.json",
        json.dumps({"filename": "Old master.xlsx", "size": 2}).encode("utf-8"),
    )

    assert routes.delete_stored_file(file_id) is True
    assert routes.list_disk_files() == []
    assert routes._stored_id(file_id) is None
    assert routes.delete_stored_file(file_id) is False
    assert routes.delete_stored_file("../" + file_id) is False
    assert routes.delete_stored_file("") is False


def test_only_stored_workbooks_with_a_valid_id_resolve(storage):
    file_id = "c" * 32
    storage.upload(CATEGORY, f"import_uploads/{file_id}.xlsx", b"PK")
    assert routes._stored_id(file_id) == file_id
    assert routes._stored_id("d" * 32) is None
    assert routes._stored_id("../" + file_id) is None
    assert routes._stored_id("") is None
