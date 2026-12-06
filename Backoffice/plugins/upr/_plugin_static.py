"""Static URLs and cache headers for UPR, without ``app.assets``.

Production (0b716a7) does not have ``app.assets.plugin_static``. The token is
still ``<ASSET_VERSION>.<content hash>`` so a changed file is a new URL.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Union

from flask import Response, current_app, request, send_from_directory, url_for

PathLike = Union[str, Path]

_IMMUTABLE = "max-age=31536000, {scope}, immutable"
_REVALIDATE = "max-age=0, {scope}, must-revalidate"
_ONE_HOUR = "max-age=3600, {scope}, must-revalidate"
_NO_STORE = "no-cache, no-store, must-revalidate"
_CODE_SUFFIXES = (".js", ".mjs", ".css")


def plugin_asset_version(static_dir: PathLike, filename: str) -> str:
    rel = str(filename).replace("\\", "/").lstrip("/")
    path = Path(static_dir) / rel
    try:
        token = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        token = ""
    try:
        deploy = current_app.config.get("ASSET_VERSION") or "v1"
    except RuntimeError:
        deploy = "v1"
    return f"{deploy}.{token}" if token else str(deploy)


def plugin_static_url(endpoint: str, static_dir: PathLike, filename: str) -> str:
    return url_for(endpoint, filename=filename, v=plugin_asset_version(static_dir, filename))


def apply_plugin_static_cache(response: Response, *, private: bool = False) -> Response:
    response._skip_cache_override = True
    if response.status_code != 200:
        return response

    scope = "private" if private else "public"
    versioned = bool(request.args.get("v"))
    path = (request.path or "").lower()

    for header in ("Cache-Control", "Pragma", "Expires"):
        response.headers.remove(header)

    if current_app.config.get("DEBUG", False) and not versioned:
        response.headers["Cache-Control"] = _NO_STORE
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    elif versioned:
        response.headers["Cache-Control"] = _IMMUTABLE.format(scope=scope)
    elif path.endswith(_CODE_SUFFIXES):
        response.headers["Cache-Control"] = _REVALIDATE.format(scope=scope)
    else:
        response.headers["Cache-Control"] = _ONE_HOUR.format(scope=scope)
    response.headers["Vary"] = "Accept-Encoding"
    return response


def send_plugin_static(static_dir: PathLike, filename: str, *, private: bool = False) -> Response:
    response = send_from_directory(str(Path(static_dir)), filename)
    return apply_plugin_static_cache(response, private=private)
