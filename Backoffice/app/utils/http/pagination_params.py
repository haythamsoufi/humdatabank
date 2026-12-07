"""Safe parsing of numeric query/body parameters (limit, offset, top_k, ...).

Replaces ad-hoc ``int(request.args.get(...))`` which raises ``ValueError`` (HTTP 500)
on ``?limit=abc`` and happily accepts negative values (``LIMIT -5`` -> DB error).
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


def clamp_int(
    value: Any,
    default: int,
    *,
    minimum: int = 1,
    maximum: Optional[int] = None,
) -> int:
    """Coerce ``value`` to int and clamp it to ``[minimum, maximum]``.

    Anything that cannot be parsed (None, "", "abc", float NaN, bool, list...) yields
    ``default`` (itself clamped). ``True``/``False`` are rejected on purpose so a JSON
    ``true`` is never silently treated as ``1``.
    """
    parsed: Optional[int]
    if isinstance(value, bool) or value is None:
        parsed = None
    else:
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError):
            parsed = None
    if parsed is None:
        parsed = default
    if parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def parse_limit(
    args: Mapping[str, Any],
    name: str = "limit",
    default: int = 50,
    maximum: int = 200,
    minimum: int = 1,
) -> int:
    """Read ``args[name]`` (Flask ``request.args``, a JSON dict, ...) as a bounded int."""
    return clamp_int(args.get(name), default, minimum=minimum, maximum=maximum)


def parse_offset(args: Mapping[str, Any], name: str = "offset", maximum: Optional[int] = None) -> int:
    """Read a non-negative offset; invalid input becomes 0."""
    return clamp_int(args.get(name), 0, minimum=0, maximum=maximum)
