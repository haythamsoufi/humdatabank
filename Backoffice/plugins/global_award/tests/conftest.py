"""Shared fixtures for the Global Award plugin tests."""

from __future__ import annotations

import pytest

from app.services.platform import plugin_storage as core_plugin_storage
from app.services.platform.plugin_storage import InMemoryStorageService
from plugins.global_award.importer import files


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """``(in-memory storage, repository folder)``: uploads go to storage, repository workbooks to a temp folder."""
    storage = InMemoryStorageService()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(core_plugin_storage, "storage_service", storage)
    monkeypatch.setattr(files, "REPO_ROOT", repo)
    return storage, repo
