"""Where a plugin keeps files: one durable place, one throw-away place.

A deployed container is rebuilt on every deploy, so anything a plugin writes next to its own
code, under ``instance/`` or under ``UPLOAD_FOLDER`` is gone afterwards (``UPLOAD_FOLDER`` is only
scratch space once uploads go to Azure Blob). Plugins therefore never choose a folder themselves.
They ask this module:

* :func:`plugin_storage` for anything that must survive a deploy: files an admin uploaded,
  snapshots a refresh job produced, settings kept as files. It is ``storage_service`` under
  the category ``plugins/<plugin_id>``, so it is ``UPLOAD_FOLDER`` locally and Azure Blob in
  deployed environments, and a plugin can only reach its own files.
* :func:`plugin_scratch_dir` for work that may vanish: parser temp files, build workspaces,
  job progress, caches that are rebuilt on demand. It is a local folder, private to the
  container, and not shared between app instances.

A plugin that ships starting data (a JSON snapshot committed with its code) passes that folder
as ``seed_dir``. Reads fall back to the shipped file until an admin refresh writes its own copy
to storage; writes never touch the code folder.

``scripts/ci/check_plugin_contract.py`` (rule ``storage``) fails a plugin that reaches for
``instance_path``, ``UPLOAD_FOLDER`` or the raw upload path helpers instead.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

from flask import Flask, current_app

from app.services.platform import storage_service

CATEGORY_PREFIX = "plugins"
SCRATCH_FOLDER = "plugin_scratch"
_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def _checked_plugin_id(plugin_id: str) -> str:
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.match(plugin_id):
        raise ValueError(f"Invalid plugin id: {plugin_id!r}")
    return plugin_id


def _prefix(prefix: str) -> str:
    """A list prefix, keeping a trailing slash: ``uploads/`` is the folder, ``uploads`` any name starting so."""
    cleaned = _clean_rel(prefix)
    return cleaned + "/" if cleaned and (prefix or "").replace("\\", "/").endswith("/") else cleaned


def _clean_rel(rel_path: str) -> str:
    rel = (rel_path or "").replace("\\", "/").strip("/")
    if any(part in (".", "..") for part in rel.split("/")):
        raise PermissionError("A plugin storage path must not contain relative segments")
    return rel


class PluginStorage:
    """Durable files of one plugin. Paths are relative to the plugin's own folder (``a/b.json``).

    ``folder`` scopes the view to a sub folder of the plugin (``rel_path`` is then relative to it).
    ``seed_dir`` is a read-only folder shipped with the plugin code; files there are visible to
    reads until storage holds its own copy of the same path.
    """

    def __init__(self, plugin_id: str, *, folder: str = "", seed_dir: Union[str, Path, None] = None):
        self.plugin_id = _checked_plugin_id(plugin_id)
        self.category = f"{CATEGORY_PREFIX}/{self.plugin_id}"
        self.folder = _clean_rel(folder)
        self.seed_dir = Path(seed_dir) if seed_dir else None

    # -- paths -------------------------------------------------------------

    def _rel(self, rel_path: str) -> str:
        rel = _clean_rel(rel_path)
        return f"{self.folder}/{rel}" if self.folder and rel else (self.folder or rel)

    def _seed_file(self, rel_path: str) -> Optional[Path]:
        if self.seed_dir is None:
            return None
        rel = _clean_rel(rel_path)
        if not rel:
            return None
        candidate = self.seed_dir.joinpath(*rel.split("/"))
        base = self.seed_dir.resolve()
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if base != resolved and base not in resolved.parents:
            return None
        return candidate if candidate.is_file() else None

    # -- files -------------------------------------------------------------

    def _stored(self, rel_path: str) -> bool:
        return storage_service.exists(self.category, self._rel(rel_path))

    def exists(self, rel_path: str) -> bool:
        return self._stored(rel_path) or self._seed_file(rel_path) is not None

    def write_bytes(self, rel_path: str, data: bytes) -> str:
        """Keep ``data`` under ``rel_path`` (replacing what is there) and return the cleaned path."""
        if not _clean_rel(rel_path):
            raise ValueError("rel_path must not be empty")
        storage_service.upload(self.category, self._rel(rel_path), data)
        return _clean_rel(rel_path)

    def read_bytes(self, rel_path: str) -> bytes:
        """The file's bytes. Raises ``FileNotFoundError`` when it does not exist."""
        if self._stored(rel_path):
            return storage_service.download(self.category, self._rel(rel_path))
        seed = self._seed_file(rel_path)
        if seed is not None:
            return seed.read_bytes()
        raise FileNotFoundError(rel_path)

    def delete(self, rel_path: str) -> bool:
        """Remove the stored copy. A file shipped as seed data stays and shows again."""
        return storage_service.delete(self.category, self._rel(rel_path))

    def size(self, rel_path: str) -> int:
        """Size in bytes, or ``-1`` when the file does not exist."""
        if self._stored(rel_path):
            return storage_service.get_size(self.category, self._rel(rel_path))
        seed = self._seed_file(rel_path)
        return seed.stat().st_size if seed is not None else -1

    def modified(self, rel_path: str) -> Optional[datetime]:
        """When the file was last written (UTC), or ``None`` when it does not exist."""
        if self._stored(rel_path):
            return storage_service.get_modified(self.category, self._rel(rel_path))
        seed = self._seed_file(rel_path)
        if seed is not None:
            return datetime.fromtimestamp(seed.stat().st_mtime, tz=timezone.utc)
        return None

    def list(self, prefix: str = "") -> List[str]:
        """Every file whose path starts with ``prefix``, sorted, relative to this folder."""
        wanted = _prefix(prefix)
        base = f"{self.folder}/" if self.folder else ""
        found = {
            name[len(base):]
            for name in storage_service.list_files(self.category, base + wanted)
            if name.startswith(base)
        }
        if self.seed_dir is not None and self.seed_dir.is_dir():
            for path in self.seed_dir.rglob("*"):
                if path.is_file():
                    rel = path.relative_to(self.seed_dir).as_posix()
                    if rel.startswith(wanted) and path.name != ".gitkeep":
                        found.add(rel)
        return sorted(found)

    # -- json --------------------------------------------------------------

    def read_json(self, rel_path: str, default: Any = None) -> Any:
        """The parsed JSON file, or ``default`` when it is missing or cannot be parsed."""
        try:
            return json.loads(self.read_bytes(rel_path).decode("utf-8"))
        except (OSError, ValueError):
            return default

    def write_json(self, rel_path: str, payload: Any, *, indent: Optional[int] = None) -> str:
        raw = json.dumps(payload, ensure_ascii=False, indent=indent, sort_keys=True)
        return self.write_bytes(rel_path, (raw + ("\n" if indent else "")).encode("utf-8"))

    # -- for code that only takes a path ----------------------------------

    @contextmanager
    def local_copy(self, rel_path: str) -> Iterator[Path]:
        """A real file on disk holding the stored bytes, for code that only takes a path.

        The copy is deleted when the block ends, so read from it and do not keep the path.
        """
        suffix = Path(rel_path).suffix
        fd, name = tempfile.mkstemp(prefix="plugin_storage_", suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(self.read_bytes(rel_path))
            yield Path(name)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass


def plugin_storage(
    plugin_id: str, *, folder: str = "", seed_dir: Union[str, Path, None] = None
) -> PluginStorage:
    """Durable storage for ``plugin_id``. Needs an application context (or a test stand-in)."""
    return PluginStorage(plugin_id, folder=folder, seed_dir=seed_dir)


def plugin_scratch_dir(plugin_id: str, *parts: str, app: Optional[Flask] = None) -> Path:
    """A local folder for throw-away files of ``plugin_id``, created if missing.

    It lives in the container, so it is empty again after a deploy and is not shared between
    app instances. Never keep anything here that an admin cannot regenerate. Pass ``app`` when
    called from a thread that has no application context.
    """
    _checked_plugin_id(plugin_id)
    for part in parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part or os.sep in part:
            raise ValueError(f"Invalid scratch path part: {part!r}")
    instance_path = (app if app is not None else current_app).instance_path
    folder = Path(instance_path, SCRATCH_FOLDER, plugin_id, *parts)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class InMemoryStorageService:
    """Stand-in for ``storage_service`` in tests: keeps files in a dict, like a blob container.

    Use ``monkeypatch.setattr(plugin_storage_module, "storage_service", InMemoryStorageService())``
    so no application context or disk is needed.
    """

    def __init__(self) -> None:
        self.blobs: Dict[tuple, bytes] = {}
        self.written: Dict[tuple, datetime] = {}

    @staticmethod
    def _key(category: str, rel_path: str) -> tuple:
        return category, (rel_path or "").replace("\\", "/").strip("/")

    def exists(self, category: str, rel_path: str) -> bool:
        return self._key(category, rel_path) in self.blobs

    def upload(self, category: str, rel_path: str, data: bytes) -> str:
        key = self._key(category, rel_path)
        self.blobs[key] = bytes(data)
        self.written[key] = datetime.now(timezone.utc)
        return key[1]

    def download(self, category: str, rel_path: str) -> bytes:
        return self.blobs[self._key(category, rel_path)]

    def delete(self, category: str, rel_path: str) -> bool:
        key = self._key(category, rel_path)
        self.written.pop(key, None)
        return self.blobs.pop(key, None) is not None

    def get_size(self, category: str, rel_path: str) -> int:
        data = self.blobs.get(self._key(category, rel_path))
        return -1 if data is None else len(data)

    def get_modified(self, category: str, rel_path: str) -> Optional[datetime]:
        return self.written.get(self._key(category, rel_path))

    def list_files(self, category: str, prefix: str = "") -> List[str]:
        wanted = self._key(category, prefix)[1]
        if wanted and (prefix or "").replace("\\", "/").endswith("/"):
            wanted += "/"
        return sorted(rel for cat, rel in self.blobs if cat == category and rel.startswith(wanted))
