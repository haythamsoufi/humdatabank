"""Pooled HTTP client for the public GO API.

One process shares a session so each call does not open a new TLS connection.
Connect failures are retried twice. A slow or failed read is not retried.
"""

from __future__ import annotations

from threading import Lock

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = "IFRC-Network-Databank/emergency-operations"

_session: requests.Session | None = None
_lock = Lock()


def session() -> requests.Session:
    """The shared session. Safe for the parallel reads the sync makes."""
    global _session
    with _lock:
        if _session is None:
            pooled = requests.Session()
            retry = Retry(total=2, connect=2, read=0, status=0, backoff_factor=0.2)
            adapter = HTTPAdapter(pool_connections=24, pool_maxsize=24, max_retries=retry)
            pooled.mount("https://", adapter)
            pooled.mount("http://", adapter)
            pooled.headers["User-Agent"] = USER_AGENT
            _session = pooled
        return _session


def get_json(url: str, params=None, timeout=20):
    """GET a JSON document. ``timeout`` is passed to requests (a number or a connect/read pair)."""
    response = session().get(
        url,
        params=params,
        timeout=timeout,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    return response.json()
