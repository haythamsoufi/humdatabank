"""Central plugin file storage: durable ``plugin_storage`` and throw-away ``plugin_scratch_dir``.

The filesystem provider is exercised against a temp folder, the Azure Blob provider against a
mocked container, and the in-memory stand-in plugins use in their own tests is checked to behave
the same way.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import app.services.platform.storage_service as svc
from app.services.platform import plugin_storage as core
from app.services.platform.plugin_storage import (
    InMemoryStorageService,
    PluginStorage,
    plugin_scratch_dir,
    plugin_storage,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def fs_app(app, tmp_path, monkeypatch):
    """The test app on the filesystem provider, uploads under ``tmp_path/uploads``."""
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setitem(app.config, "UPLOAD_STORAGE_PROVIDER", "filesystem")
    app.instance_path = str(tmp_path / "instance")
    with app.app_context():
        yield app


# ---------------------------------------------------------------------------
# Durable storage on the filesystem provider
# ---------------------------------------------------------------------------


def test_files_are_kept_under_the_plugin_category(fs_app, tmp_path):
    store = plugin_storage("demo")
    assert store.write_bytes("a/b.txt", b"hello") == "a/b.txt"

    assert (tmp_path / "uploads" / "plugins" / "demo" / "a" / "b.txt").read_bytes() == b"hello"
    assert store.exists("a/b.txt") and not store.exists("a/other.txt")
    assert store.read_bytes("a/b.txt") == b"hello"
    assert store.size("a/b.txt") == 5 and store.size("missing") == -1
    assert isinstance(store.modified("a/b.txt"), datetime) and store.modified("missing") is None
    assert not (tmp_path / "instance").exists()  # nothing lands in the container's instance folder


def test_one_plugin_cannot_reach_another_plugins_files(fs_app):
    plugin_storage("demo").write_bytes("secret.txt", b"x")
    assert not plugin_storage("other").exists("secret.txt")
    with pytest.raises(PermissionError):
        plugin_storage("other").exists("../demo/secret.txt")
    with pytest.raises(ValueError):
        plugin_storage("../demo")
    with pytest.raises(ValueError):
        plugin_storage("Demo")


def test_list_returns_sorted_paths_relative_to_the_plugin_folder(fs_app):
    store = plugin_storage("demo")
    for name in ("uploads/b.xlsx", "uploads/a.xlsx", "other/c.json"):
        store.write_bytes(name, b"1")

    assert store.list() == ["other/c.json", "uploads/a.xlsx", "uploads/b.xlsx"]
    assert store.list("uploads/") == ["uploads/a.xlsx", "uploads/b.xlsx"]
    assert plugin_storage("empty").list() == []


def test_folder_scopes_a_view_to_a_sub_folder(fs_app, tmp_path):
    view = plugin_storage("demo", folder="secondary")
    view.write_bytes("x/y.json", b"{}")

    assert (tmp_path / "uploads" / "plugins" / "demo" / "secondary" / "x" / "y.json").is_file()
    assert view.list() == ["x/y.json"]
    assert plugin_storage("demo").list() == ["secondary/x/y.json"]


def test_json_round_trip_and_defaults(fs_app):
    store = plugin_storage("demo")
    store.write_json("cfg.json", {"b": 1, "a": [1, 2]}, indent=2)
    assert store.read_json("cfg.json") == {"a": [1, 2], "b": 1}
    assert store.read_json("missing.json", default={"d": 1}) == {"d": 1}
    store.write_bytes("broken.json", b"{not json")
    assert store.read_json("broken.json", default="fallback") == "fallback"


def test_delete_removes_the_stored_file(fs_app):
    store = plugin_storage("demo")
    store.write_bytes("a.txt", b"1")
    assert store.delete("a.txt") is True
    assert store.delete("a.txt") is False
    assert not store.exists("a.txt")


def test_local_copy_gives_a_path_that_is_removed_afterwards(fs_app):
    store = plugin_storage("demo")
    store.write_bytes("book.xlsx", b"PK-data")
    with store.local_copy("book.xlsx") as path:
        assert path.suffix == ".xlsx" and path.read_bytes() == b"PK-data"
    assert not path.exists()


# ---------------------------------------------------------------------------
# Seed files shipped with the plugin
# ---------------------------------------------------------------------------


def test_seed_files_are_read_until_storage_has_its_own_copy(fs_app, tmp_path):
    seed = tmp_path / "seed"
    (seed / "round").mkdir(parents=True)
    (seed / "round" / "P27.json").write_text(json.dumps({"v": "shipped"}), encoding="utf-8")
    (seed / ".gitkeep").write_text("", encoding="utf-8")
    store = plugin_storage("demo", seed_dir=seed)

    assert store.exists("round/P27.json")
    assert store.read_json("round/P27.json") == {"v": "shipped"}
    assert store.list() == ["round/P27.json"]
    assert store.modified("round/P27.json") is not None

    store.write_json("round/P27.json", {"v": "refreshed"})
    assert store.read_json("round/P27.json") == {"v": "refreshed"}
    assert json.loads((seed / "round" / "P27.json").read_text(encoding="utf-8")) == {"v": "shipped"}
    assert store.list() == ["round/P27.json"]

    # Removing the stored copy shows the shipped one again.
    assert store.delete("round/P27.json") is True
    assert store.read_json("round/P27.json") == {"v": "shipped"}


def test_seed_lookup_cannot_leave_the_seed_folder(fs_app, tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    (tmp_path / "outside.txt").write_text("x", encoding="utf-8")
    store = plugin_storage("demo", seed_dir=seed)
    with pytest.raises(PermissionError):
        store.exists("../outside.txt")


# ---------------------------------------------------------------------------
# Scratch folder
# ---------------------------------------------------------------------------


def test_scratch_dir_is_created_under_the_instance_folder(fs_app, tmp_path):
    folder = plugin_scratch_dir("demo", "jobs", "42")
    assert folder == tmp_path / "instance" / "plugin_scratch" / "demo" / "jobs" / "42"
    assert folder.is_dir()


@pytest.mark.parametrize("part", ["..", "a/b", "a\\b", "", "."])
def test_scratch_dir_rejects_unsafe_parts(fs_app, part):
    with pytest.raises(ValueError):
        plugin_scratch_dir("demo", part)


def test_scratch_dir_accepts_an_app_for_threads_without_context(app, tmp_path):
    app.instance_path = str(tmp_path / "instance")
    assert plugin_scratch_dir("demo", app=app).is_dir()


# ---------------------------------------------------------------------------
# storage_service additions (list_files, get_modified)
# ---------------------------------------------------------------------------


def test_storage_service_lists_local_files_by_prefix(fs_app):
    svc.upload("cat", "x/1.txt", b"1")
    svc.upload("cat", "x/2.txt", b"2")
    svc.upload("cat", "y/3.txt", b"3")
    assert svc.list_files("cat") == ["x/1.txt", "x/2.txt", "y/3.txt"]
    assert svc.list_files("cat", "x/") == ["x/1.txt", "x/2.txt"]
    assert svc.list_files("nothing_here") == []
    assert svc.get_modified("cat", "x/1.txt").tzinfo is not None
    assert svc.get_modified("cat", "missing") is None


def test_storage_service_lists_blobs_with_the_category_stripped(app, monkeypatch):
    monkeypatch.setitem(app.config, "UPLOAD_STORAGE_PROVIDER", "azure_blob")
    blob_a, blob_b = MagicMock(), MagicMock()
    blob_a.name, blob_b.name = "plugins/demo/uploads/a.xlsx", "plugins/demo/uploads/b.xlsx"
    container = MagicMock()
    container.list_blobs.return_value = [blob_b, blob_a]
    with app.app_context(), patch.object(svc, "_get_container_client", return_value=container):
        assert svc.list_files("plugins/demo", "uploads/") == ["uploads/a.xlsx", "uploads/b.xlsx"]
    container.list_blobs.assert_called_once_with(name_starts_with="plugins/demo/uploads/")


def test_storage_service_reports_blob_modified_time(app, monkeypatch):
    monkeypatch.setitem(app.config, "UPLOAD_STORAGE_PROVIDER", "azure_blob")
    naive = datetime(2026, 12, 1, 10, 30)
    container = MagicMock()
    container.get_blob_client.return_value.get_blob_properties.return_value.last_modified = naive
    with app.app_context(), patch.object(svc, "_get_container_client", return_value=container):
        assert svc.get_modified("plugins/demo", "a.txt") == naive.replace(tzinfo=timezone.utc)

    container.get_blob_client.return_value.get_blob_properties.side_effect = RuntimeError("gone")
    with app.app_context(), patch.object(svc, "_get_container_client", return_value=container):
        assert svc.get_modified("plugins/demo", "a.txt") is None


# ---------------------------------------------------------------------------
# The in-memory stand-in behaves like the real thing
# ---------------------------------------------------------------------------


def test_in_memory_stand_in_matches_the_real_provider(monkeypatch):
    memory = InMemoryStorageService()
    monkeypatch.setattr(core, "storage_service", memory)
    store = PluginStorage("demo", folder="f")

    store.write_json("a/one.json", {"n": 1})
    store.write_bytes("a/two.bin", b"22")
    store.write_bytes("b/three.bin", b"333")

    assert store.list() == ["a/one.json", "a/two.bin", "b/three.bin"]
    assert store.list("a/") == ["a/one.json", "a/two.bin"]
    assert store.read_json("a/one.json") == {"n": 1}
    assert store.size("a/two.bin") == 2 and store.size("nope") == -1
    assert store.modified("a/two.bin") is not None
    assert store.delete("a/two.bin") is True and store.delete("a/two.bin") is False
    assert ("plugins/demo", "f/a/one.json") in memory.blobs
    assert Path(".").exists()
