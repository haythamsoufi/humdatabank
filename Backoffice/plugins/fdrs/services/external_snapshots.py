"""JSON snapshots of external series used by Everyone Counts.

Sources such as the World Bank revise published history. A snapshot is the
copy the analysis reads until someone refreshes it, so a later download does
not move figures that have already been read.

Snapshots live in plugin storage (Azure Blob when deployed), so a refresh survives a deploy.
``SNAPSHOT_DIR`` in the plugin folder is only a local seed: a developer can fill it with
``scripts/build_ecr_snapshots.py``, and reads fall back to it until a refresh is stored.
Pass ``directory`` to read and write plain files in a folder instead (the build script, tests).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.platform.plugin_storage import PluginStorage, plugin_storage

PLUGIN_ID = "fdrs"
STORAGE_FOLDER = "snapshots"
SNAPSHOT_DIR = Path(__file__).resolve().parents[1] / "data" / "snapshots"


def _store() -> PluginStorage:
    return plugin_storage(PLUGIN_ID, folder=STORAGE_FOLDER, seed_dir=SNAPSHOT_DIR)


def _file_name(name: str) -> str:
    safe = "".join(character for character in name if character.isalnum() or character in {"_", "-"})
    if not safe:
        raise ValueError("snapshot name is empty")
    return f"{safe}.json"


def snapshot_path(name: str, directory: Path | None = None) -> Path:
    """The plain file for ``name`` in ``directory`` (the local seed folder when none is given)."""
    return (directory or SNAPSHOT_DIR) / _file_name(name)


def load_snapshot(name: str, directory: Path | None = None) -> dict[str, Any] | None:
    file_name = _file_name(name)
    if directory is None:
        payload = _store().read_json(file_name, default=None)
    else:
        path = Path(directory) / file_name
        if not path.is_file():
            return None
        with path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
    return payload if isinstance(payload, dict) else None


def save_snapshot(name: str, payload: dict[str, Any], directory: Path | None = None) -> Path | str:
    file_name = _file_name(name)
    document = dict(payload)
    document.setdefault("fetched_at", datetime.now(timezone.utc).isoformat())
    if directory is None:
        return _store().write_bytes(
            file_name, (json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        )
    path = Path(directory) / file_name
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    os.replace(temporary, path)
    return path
