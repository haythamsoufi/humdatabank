"""JSON read/write for secondary snapshots, through plugin storage.

Snapshots shipped with the plugin (``secondary/data/*.json``) are the starting point. A refresh
or an upload writes the new snapshot to plugin storage (Azure Blob when deployed), so it
survives a deploy; reads prefer the stored copy and fall back to the shipped one. The plugin
folder itself is never written to.

Callers keep passing the logical ``Path`` from ``paths`` (``paths.GLOBAL_FILES[...]``,
``paths.round_file(...)``); this module turns it into a storage path.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.services.platform.plugin_storage import PluginStorage, plugin_storage
from plugins.upr.secondary import paths

PLUGIN_ID = "upr"
STORAGE_FOLDER = "secondary"


def _store() -> PluginStorage:
    return plugin_storage(PLUGIN_ID, folder=STORAGE_FOLDER, seed_dir=paths.DATA_DIR)


def _rel(path: Path) -> Optional[str]:
    """``path`` relative to the data folder, or ``None`` for a file that lives elsewhere (read-only)."""
    try:
        return Path(path).relative_to(paths.DATA_DIR).as_posix()
    except ValueError:
        return None


def exists(path: Path) -> bool:
    rel = _rel(path)
    return _store().exists(rel) if rel else Path(path).is_file()


def modified(path: Path) -> Optional[datetime]:
    rel = _rel(path)
    return _store().modified(rel) if rel else None


def read_json(path: Path, default: Any = None) -> Any:
    rel = _rel(path)
    if rel:
        return _store().read_json(rel, default=default)
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, payload: Any) -> None:
    rel = _rel(path)
    if rel is None:
        raise ValueError(f"{path} is outside the secondary data folder and cannot be written")
    _store().write_json(rel, payload, indent=2)


def delete(path: Path) -> bool:
    """Remove the stored copy of a snapshot. A snapshot shipped with the plugin shows again."""
    rel = _rel(path)
    return bool(rel) and _store().delete(rel)


def list_json(folder: Path) -> list[Path]:
    """The ``*.json`` snapshots directly inside ``folder`` (stored or shipped), as logical paths."""
    rel = _rel(folder)
    if not rel:
        return []
    prefix = rel.rstrip("/") + "/"
    return [
        Path(paths.DATA_DIR) / name
        for name in _store().list(prefix)
        if name.endswith(".json") and "/" not in name[len(prefix):]
    ]
