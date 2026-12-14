"""Everyone Counts snapshots survive a deploy: they live in plugin storage, not next to the code."""

from __future__ import annotations

import json

import pytest

from app.services.platform import plugin_storage as core_plugin_storage
from app.services.platform.plugin_storage import InMemoryStorageService
from plugins.fdrs.services import external_snapshots

pytestmark = pytest.mark.unit


@pytest.fixture
def storage(monkeypatch, tmp_path):
    memory = InMemoryStorageService()
    monkeypatch.setattr(core_plugin_storage, "storage_service", memory)
    monkeypatch.setattr(external_snapshots, "SNAPSHOT_DIR", tmp_path / "shipped")
    return memory


def test_a_refreshed_snapshot_goes_to_plugin_storage(storage, tmp_path):
    external_snapshots.save_snapshot("go_appeals", {"appeals": [1, 2]})

    stored = json.loads(storage.download("plugins/fdrs", "snapshots/go_appeals.json"))
    assert stored["appeals"] == [1, 2] and stored["fetched_at"]
    assert external_snapshots.load_snapshot("go_appeals")["appeals"] == [1, 2]
    assert not (tmp_path / "shipped").exists()  # the plugin folder is never written to


def test_a_local_seed_is_read_until_a_refresh_is_stored(storage, tmp_path):
    shipped = tmp_path / "shipped"
    shipped.mkdir()
    (shipped / "wb.json").write_text(json.dumps({"rows": ["seed"]}), encoding="utf-8")

    assert external_snapshots.load_snapshot("wb") == {"rows": ["seed"]}
    external_snapshots.save_snapshot("wb", {"rows": ["fresh"]})
    assert external_snapshots.load_snapshot("wb")["rows"] == ["fresh"]
    assert json.loads((shipped / "wb.json").read_text(encoding="utf-8")) == {"rows": ["seed"]}


def test_an_explicit_directory_still_reads_and_writes_plain_files(storage, tmp_path):
    folder = tmp_path / "build"
    path = external_snapshots.save_snapshot("wgi", {"rows": [1]}, folder)

    assert path == folder / "wgi.json"
    assert external_snapshots.load_snapshot("wgi", folder)["rows"] == [1]
    assert external_snapshots.load_snapshot("wgi") is None  # storage was not touched
    assert storage.blobs == {}


def test_snapshot_names_cannot_escape_the_folder(storage):
    external_snapshots.save_snapshot("../../evil", {"x": 1})
    assert ("plugins/fdrs", "snapshots/evil.json") in storage.blobs
    with pytest.raises(ValueError):
        external_snapshots.save_snapshot("../..", {"x": 1})
