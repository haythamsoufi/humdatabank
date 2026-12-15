"""Files the Global Award importer lists, and the before/after text of its change log."""

from __future__ import annotations

import pytest
from flask import Flask

from plugins.global_award.importer import files
from plugins.global_award.importer.apply import _Changes, _shown_change

pytestmark = pytest.mark.unit


def test_uploads_and_repository_workbooks_are_all_listed(folders):
    _uploads, repo = folders
    (repo / "Annex 4_IFRC Global Award Framework.xlsx").write_bytes(b"PK1")
    (repo / "Annex_IFRC MARC_Logframe (work in progress).xlsx").write_bytes(b"PK22")
    (repo / "Service income analysis.xlsx").write_bytes(b"PK")
    first = files.store_upload(b"PK-first", "First upload.xlsx")
    second = files.store_upload(b"PK-second", "Second upload.xlsx")

    rows = files.list_disk_files()

    names = [row["name"] for row in rows]
    assert {"First upload.xlsx", "Second upload.xlsx"} <= set(names)
    assert "Annex 4_IFRC Global Award Framework.xlsx" in names
    assert "Annex_IFRC MARC_Logframe (work in progress).xlsx" in names
    assert "Service income analysis.xlsx" not in names
    assert len(rows) == 4
    refs = {row["ref"] for row in rows}
    assert f"stored:{first}" in refs and f"stored:{second}" in refs


def test_listed_uploads_keep_a_utc_instant_for_the_viewer_clock(folders):
    files.store_upload(b"PK-when", "When.xlsx")

    uploaded = next(row for row in files.list_disk_files() if row["name"] == "When.xlsx")

    instant = uploaded["modified_at"]
    assert instant.tzinfo is not None
    assert instant.utcoffset().total_seconds() == 0
    assert "modified_label" not in uploaded


def test_the_same_upload_is_kept_once(folders):
    storage, _repo = folders
    first = files.store_upload(b"PK-same", "Framework.xlsx")
    again = files.store_upload(b"PK-same", "Framework v2.xlsx")

    assert first == again
    assert len([key for key in storage.blobs if key[1].endswith(".xlsx")]) == 1
    assert files.stored_name(first) == "Framework v2.xlsx"


def test_read_ref_only_returns_listed_files(folders):
    _storage, repo = folders
    (repo / "Global Award annex.xlsx").write_bytes(b"PK")
    (repo / "secret.xlsx").write_bytes(b"PK")
    file_id = files.store_upload(b"PK-upload", "Mine.xlsx")

    assert files.read_ref(f"stored:{file_id}") == (b"PK-upload", "Mine.xlsx")
    assert files.read_ref("repo:Global Award annex.xlsx") == (b"PK", "Global Award annex.xlsx")

    assert files.read_ref("repo:secret.xlsx") is None
    assert files.read_ref("repo:../Global Award annex.xlsx") is None
    assert files.read_ref("stored:../../etc/passwd") is None
    assert files.read_ref("stored:" + "0" * 32) is None
    assert files.read_ref("") is None


def test_uploads_go_to_plugin_storage_and_never_to_the_instance_folder(tmp_path):
    # No in-memory stand-in here: the real storage service on the filesystem provider.
    instance = tmp_path / "instance"
    uploads = tmp_path / "uploads"
    app = Flask(__name__, instance_path=str(instance))
    app.config.update(UPLOAD_FOLDER=str(uploads), UPLOAD_STORAGE_PROVIDER="filesystem")

    with app.app_context():
        file_id = files.store_upload(b"PK-kept", "Kept.xlsx")

    assert not instance.exists()
    assert (uploads / "plugins" / "global_award" / "uploads" / f"{file_id}.xlsx").read_bytes() == b"PK-kept"

    # A new container has an empty instance folder but sees the same storage.
    fresh = Flask(__name__, instance_path=str(tmp_path / "other_instance"))
    fresh.config.update(UPLOAD_FOLDER=str(uploads), UPLOAD_STORAGE_PROVIDER="filesystem")
    with fresh.app_context():
        stored_rows = [row["name"] for row in files.list_disk_files() if row["kind"] == files.REF_STORED]
        assert stored_rows == ["Kept.xlsx"]
        assert files.read_ref(f"stored:{file_id}") == (b"PK-kept", "Kept.xlsx")


def test_unchanged_rows_are_not_logged_and_changes_carry_a_before_value():
    changes = _Changes()
    state = {"Wording": "People reached", "Type": "question · number", "Applies to": "BGD, SYR"}

    changes.diff("items", dict(state), dict(state), label="G-01", kpi="G-01")
    assert changes.rows == []
    assert changes.tally["items"] == {"new": 0, "changed": 0, "unchanged": 1}

    changes.diff(
        "items",
        dict(state),
        {**state, "Wording": "People reached with aid"},
        label="G-01",
        kpi="G-01",
    )
    (row,) = changes.rows
    assert row["op"] == "update"
    assert row["old_value"] == "People reached"
    assert row["new_value"] == "People reached with aid"
    assert row["kpi"] == "G-01"

    changes.diff("items", None, state, label="G-02", kpi="G-02", insert_value="question · number")
    assert changes.rows[-1]["op"] == "insert"
    assert changes.rows[-1]["old_value"] is None


def test_country_list_changes_show_what_was_added_and_removed():
    old, new = _shown_change("Applies to", "BGD, SYR", "BGD, PAN")
    assert old == "2 countries"
    assert new == "2 countries (added PAN; removed SYR)"


def test_long_text_is_cut_around_the_first_difference():
    shared = "word " * 80
    old, new = _shown_change("Definition", shared + "old ending", shared + "new ending")
    assert old != new
    assert "old" in old and "new" in new
    assert len(old) < 200 and len(new) < 200
