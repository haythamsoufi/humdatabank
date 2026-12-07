"""In-process registry of chat turns already accepted by this worker.

A second POST for the same ``client_message_id`` (SSE reconnect, or the mobile
HTTP fallback) must join the run that is already going, not start another agent.
The registry is per process. Callers still treat the database reply as the
source of truth once the owner finishes; this only answers "is a run in flight
right now, and when did it finish?"
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

_LOCK = threading.Lock()
_TURNS: Dict[Tuple[int, str], "InflightTurn"] = {}
_MAX_TURNS = 200


@dataclass
class InflightTurn:
    user_id: int
    client_message_id: str
    conversation_id: Optional[str]
    request_id: str
    done: threading.Event = field(default_factory=threading.Event)
    status: str = "running"  # running, completed, failed, cancelled


def _key(user_id: int, client_message_id: str) -> Tuple[int, str]:
    return (int(user_id), str(client_message_id))


def begin_turn(
    *,
    user_id: int,
    client_message_id: str,
    conversation_id: Optional[str],
    request_id: str,
) -> Tuple[InflightTurn, bool]:
    """Register a turn.

    Returns ``(turn, created)``. ``created`` is False when a run for this
    client message is already in progress; the caller must not start another.
    """
    key = _key(user_id, client_message_id)
    with _LOCK:
        existing = _TURNS.get(key)
        if existing is not None and not existing.done.is_set():
            return existing, False
        turn = InflightTurn(
            user_id=int(user_id),
            client_message_id=str(client_message_id),
            conversation_id=conversation_id,
            request_id=str(request_id),
        )
        _TURNS[key] = turn
        if len(_TURNS) > _MAX_TURNS:
            finished = [k for k, t in _TURNS.items() if t.done.is_set() and k != key]
            for old in finished:
                _TURNS.pop(old, None)
        return turn, True


def get_turn(*, user_id: int, client_message_id: str) -> Optional[InflightTurn]:
    with _LOCK:
        return _TURNS.get(_key(user_id, client_message_id))


def get_running_turn(*, user_id: int, client_message_id: str) -> Optional[InflightTurn]:
    turn = get_turn(user_id=user_id, client_message_id=client_message_id)
    if turn is None or turn.done.is_set():
        return None
    return turn


# --- Worker slots (AI-13): bound concurrently running /chat/stream worker threads -------------
_SLOT_LOCK = threading.Lock()
_SLOTS_BY_KEY: Dict[str, int] = {}
_SLOTS_TOTAL = 0
DEFAULT_MAX_PER_USER = 3
DEFAULT_MAX_PER_ANON = 10
DEFAULT_MAX_GLOBAL = 50


def _slot_key(user_id: Optional[int]) -> str:
    return f"u:{int(user_id)}" if user_id else "anon"


def acquire_worker_slot(
    user_id: Optional[int],
    *,
    max_per_user: int = DEFAULT_MAX_PER_USER,
    max_per_anon: int = DEFAULT_MAX_PER_ANON,
    max_global: int = DEFAULT_MAX_GLOBAL,
) -> bool:
    """Reserve one stream-worker slot. False when the per-caller or global limit is reached.

    Every ``True`` must be paired with :func:`release_worker_slot` (in the worker's ``finally``).
    Per process, like the turn registry above.
    """
    global _SLOTS_TOTAL
    key = _slot_key(user_id)
    per_key_limit = max_per_user if user_id else max_per_anon
    with _SLOT_LOCK:
        if _SLOTS_TOTAL >= max(1, int(max_global)):
            return False
        if _SLOTS_BY_KEY.get(key, 0) >= max(1, int(per_key_limit)):
            return False
        _SLOTS_BY_KEY[key] = _SLOTS_BY_KEY.get(key, 0) + 1
        _SLOTS_TOTAL += 1
        return True


def release_worker_slot(user_id: Optional[int]) -> None:
    """Release a slot taken by :func:`acquire_worker_slot`. Safe if nothing is held."""
    global _SLOTS_TOTAL
    key = _slot_key(user_id)
    with _SLOT_LOCK:
        held = _SLOTS_BY_KEY.get(key, 0)
        if held <= 0:
            return
        if held == 1:
            _SLOTS_BY_KEY.pop(key, None)
        else:
            _SLOTS_BY_KEY[key] = held - 1
        _SLOTS_TOTAL = max(0, _SLOTS_TOTAL - 1)


def worker_slot_counts() -> Tuple[int, Dict[str, int]]:
    """(total, per-key) snapshot for diagnostics/tests."""
    with _SLOT_LOCK:
        return _SLOTS_TOTAL, dict(_SLOTS_BY_KEY)


def finish_turn(*, user_id: int, client_message_id: str, status: str) -> None:
    """Wake anyone waiting on this turn. Safe to call more than once."""
    with _LOCK:
        turn = _TURNS.get(_key(user_id, client_message_id))
        if turn is None:
            return
        if not turn.done.is_set():
            turn.status = status or "failed"
        turn.done.set()
