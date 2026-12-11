"""Which logframe level chip to show beside a section title.

Core asks every active plugin for heading markup and does not know these kinds.
The entry form shows none. The form builder still shows every level.
"""

from __future__ import annotations

from typing import Any, Optional

ENTRY_SURFACE = "entry"
BADGE_KINDS = frozenset({"objective", "outcome", "goal", "cross_cutting", "topic"})


def badge_kind(section: Any, surface: str) -> Optional[str]:
    """Kind to render on ``surface``, or ``None`` when this section gets no chip."""
    if surface == ENTRY_SURFACE:
        return None
    config = getattr(section, "config", None)
    if not isinstance(config, dict):
        return None
    marc = config.get("marc")
    if not isinstance(marc, dict):
        return None
    kind = marc.get("kind") or ""
    if kind not in BADGE_KINDS:
        return None
    return kind
