"""Live source msgids for the translation catalog.

``messages.pot`` is the committed membership list. The admin grid and the
delete-removed action also consult the current source, so a stale or reverted
POT cannot mark a string that the code still uses as safe to delete.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from typing import Iterable, Optional, Set

from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

# Keep in sync with scripts/i18n/extract_update_translations.py KEYWORDS.
# The regenerate action writes messages.pot with this extractor, so the live
# source set has to use the same keywords.
EXTRACT_KEYWORDS = (
    "_",
    "gettext",
    "ngettext",
    "lazy_gettext",
    "_gettext",
    "_ngettext",
    "babel_",
    "babel_ngettext",
    "_notification_msgid:1",
    "_g",
)

_SKIP_DIR_NAMES = {
    "node_modules",
    "uploads",
    "logs",
    "instance",
    "__pycache__",
    ".pytest_cache",
    "htmlcov",
    "migrations",
    ".git",
}

_SOURCE_SUFFIXES = {".py", ".html", ".j2"}

_cache_lock = threading.Lock()
_memory_cache: dict = {"fingerprint": None, "msgids": None}


def backoffice_root() -> str:
    if has_app_context():
        return os.path.abspath(os.path.join(current_app.root_path, ".."))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def _cache_path(root: str) -> str:
    instance_dir = os.path.join(root, "instance")
    os.makedirs(instance_dir, exist_ok=True)
    return os.path.join(instance_dir, "translation_source_msgids.json")


def _iter_source_files(root: str) -> Iterable[str]:
    scan_roots = (
        os.path.join(root, "app"),
        os.path.join(root, "plugins"),
    )
    for scan_root in scan_roots:
        if not os.path.isdir(scan_root):
            continue
        for dirpath, dirnames, filenames in os.walk(scan_root):
            dirnames[:] = [name for name in dirnames if name not in _SKIP_DIR_NAMES]
            for filename in filenames:
                ext = os.path.splitext(filename)[1].lower()
                if ext in _SOURCE_SUFFIXES:
                    yield os.path.join(dirpath, filename)


def source_fingerprint(root: Optional[str] = None) -> str:
    """Hash source files and Babel config so a cached extract can be reused."""
    root = root or backoffice_root()
    digest = hashlib.sha256()
    for config_name in ("babel.cfg", ".babelignore"):
        config_path = os.path.join(root, "config", config_name)
        digest.update(config_name.encode("utf-8"))
        if os.path.isfile(config_path):
            with open(config_path, "rb") as handle:
                digest.update(handle.read())
    for keyword in EXTRACT_KEYWORDS:
        digest.update(keyword.encode("utf-8"))
        digest.update(b"\0")
    for path in sorted(_iter_source_files(root)):
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rel = os.path.relpath(path, root).replace("\\", "/")
        digest.update(f"{rel}|{stat.st_mtime_ns}|{stat.st_size}\n".encode("utf-8"))
    return digest.hexdigest()


def _ignore_dirs(root: str) -> str:
    ignore_path = os.path.join(root, "config", ".babelignore")
    if not os.path.isfile(ignore_path):
        return ""
    ignore_dirs = []
    with open(ignore_path, "r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("/**") or line.endswith("/*"):
                dir_pattern = line.rstrip("/*")
            elif line.endswith("/"):
                dir_pattern = line.rstrip("/")
            elif "/" not in line and not line.startswith("*"):
                dir_pattern = line
            else:
                continue
            if dir_pattern.startswith("**/"):
                dir_pattern = dir_pattern[3:]
            if dir_pattern:
                ignore_dirs.append(dir_pattern)
    return " ".join(ignore_dirs)


def extract_source_msgids(root: Optional[str] = None) -> Set[str]:
    """Extract msgids from the current source tree. Raises on extractor failure."""
    import polib

    root = root or backoffice_root()
    babel_cfg = os.path.join(root, "config", "babel.cfg")
    if not os.path.isfile(babel_cfg):
        raise FileNotFoundError(f"Missing Babel config: {babel_cfg}")

    fd, tmp_pot = tempfile.mkstemp(suffix=".pot")
    os.close(fd)
    try:
        cmd = [
            sys.executable,
            "-m",
            "babel.messages.frontend",
            "extract",
            "-F",
            babel_cfg,
            "-o",
            tmp_pot,
            "-c",
            "NOTE:",
            "--sort-output",
        ]
        ignore_dirs = _ignore_dirs(root)
        if ignore_dirs:
            cmd.extend(["--ignore-dirs", ignore_dirs])
        for keyword in EXTRACT_KEYWORDS:
            cmd.extend(["-k", keyword])
        cmd.append(".")
        result = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip() or "no output"
            raise RuntimeError(f"babel extract failed: {detail}")
        catalog = polib.pofile(tmp_pot)
        return {entry.msgid for entry in catalog if entry.msgid and not entry.obsolete}
    finally:
        try:
            os.unlink(tmp_pot)
        except OSError:
            pass


def _read_disk_cache(root: str, fingerprint: str) -> Optional[Set[str]]:
    path = _cache_path(root)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        logger.warning("catalog_source: could not read %s", path, exc_info=True)
        return None
    if not isinstance(payload, dict) or payload.get("fingerprint") != fingerprint:
        return None
    msgids = payload.get("msgids")
    if not isinstance(msgids, list):
        return None
    return {str(msgid) for msgid in msgids if msgid}


def _write_disk_cache(root: str, fingerprint: str, msgids: Set[str]) -> None:
    path = _cache_path(root)
    tmp_path = path + ".tmp"
    payload = {"fingerprint": fingerprint, "msgids": sorted(msgids)}
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_path, path)
    except OSError:
        logger.warning("catalog_source: could not write %s", path, exc_info=True)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def load_source_msgids(*, force: bool = False) -> Optional[Set[str]]:
    """Return current source msgids, or None when extraction fails.

    A failed scan must not be treated as an empty source tree: callers that
    delete catalog rows have to refuse the delete until the scan succeeds.
    """
    root = backoffice_root()
    fingerprint = source_fingerprint(root)
    with _cache_lock:
        if (
            not force
            and _memory_cache.get("fingerprint") == fingerprint
            and isinstance(_memory_cache.get("msgids"), set)
        ):
            return set(_memory_cache["msgids"])
        if not force:
            cached = _read_disk_cache(root, fingerprint)
            if cached is not None:
                _memory_cache["fingerprint"] = fingerprint
                _memory_cache["msgids"] = set(cached)
                return set(cached)
        try:
            msgids = extract_source_msgids(root)
        except Exception:
            logger.exception("catalog_source: source extract failed")
            return None
        _memory_cache["fingerprint"] = fingerprint
        _memory_cache["msgids"] = set(msgids)
        _write_disk_cache(root, fingerprint, msgids)
        return set(msgids)


def msgid_is_known(msgid: str, pot_ids: Optional[Set[str]] = None) -> bool:
    """True when *msgid* is in the POT or in the current source."""
    msgid = msgid or ""
    if not msgid:
        return False
    if pot_ids is None:
        from app.services.translation.catalog_service import load_pot_msgids

        pot_ids, _sources = load_pot_msgids()
    if msgid in pot_ids:
        return True
    source_ids = load_source_msgids()
    if source_ids is None:
        return False
    return msgid in source_ids
