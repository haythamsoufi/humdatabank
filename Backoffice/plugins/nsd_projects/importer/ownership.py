"""Who owns a report's due date, active flag and NSD audience: MOMO, until a Databank admin changes it.

For each report cycle (``AssignedForm`` id) the import remembers the value it last took from MOMO. On the next run a
field is overwritten only when the Databank value still equals that remembered value; otherwise an admin changed it in
the Databank, the change is kept and listed in the import change log. A field the import has never recorded (data
imported before this tracking existed) follows MOMO once, as before, and is tracked from then on.

The remembered values live in their own ``plugin_data`` document (``STATE_PLUGIN_ID``), apart from the plugin's other
JSON, and are written in the same transaction as the project they belong to, so a failed project leaves no stale record.
Only the import writes it, and the import runs under the NSD import lock.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

STATE_PLUGIN_ID = "nsd_projects.momo_import"
FIELDS = ("due", "active", "audience")


def day(value: Any) -> Optional[str]:
    """A due date as ``YYYY-MM-DD`` (MOMO deadlines are days; the time of day is not compared)."""
    if value is None or value == "":
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()[:10]
    return str(value)[:10]


def _norm(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field == "due":
        return day(value)
    if field == "active":
        return bool(value)
    if field == "audience":
        return sorted({int(v) for v in value})
    return value


class FieldOwnership:
    """Decides per field whether MOMO's value may be written, and keeps the record of what MOMO gave."""

    def __init__(self, state: Optional[Dict[str, dict]] = None):
        self.state: Dict[str, dict] = dict(state or {})
        self.pending: Dict[str, dict] = {}
        self.kept: List[dict] = []
        self.first_tracked = 0

    @classmethod
    def load(cls) -> "FieldOwnership":
        from app.models.plugin_data import PluginData

        row = PluginData.query.filter_by(plugin_id=STATE_PLUGIN_ID).first()
        data = row.data if row is not None and isinstance(row.data, dict) else {}
        cycles = data.get("cycles") if isinstance(data.get("cycles"), dict) else {}
        return cls(cycles)

    def _record(self, key: str) -> dict:
        return {**(self.state.get(key) or {}), **(self.pending.get(key) or {})}

    def remember(self, cycle_id: int, field: str, momo_value: Any) -> None:
        """Note what MOMO gave (a new cycle, or an operator command that set the value on purpose)."""
        value = _norm(field, momo_value)
        if value is None:
            return
        self.pending.setdefault(str(cycle_id), {})[field] = value

    def decide(self, cycle_id: int, field: str, current: Any, momo_value: Any, label: str = "") -> bool:
        """True when MOMO's value should be written over ``current``."""
        key = str(cycle_id)
        momo = _norm(field, momo_value)
        if momo is None:  # MOMO gives nothing (no deadline): leave the Databank value alone
            return False
        cur = _norm(field, current)
        last = _norm(field, self._record(key).get(field))
        self.pending.setdefault(key, {})[field] = momo
        if cur == momo:
            return False
        if last is None:
            self.first_tracked += 1
            return True
        if cur == last:
            return True
        self.kept.append({"cycle": label or key, "field": field, "databank": cur, "momo": momo})
        return False

    def stage(self) -> bool:
        """Put the pending record into the session (same transaction as the project). True when something changed."""
        changed = {
            key: values for key, values in self.pending.items()
            if any((self.state.get(key) or {}).get(f) != v for f, v in values.items())
        }
        if not changed:
            return False
        from sqlalchemy.orm.attributes import flag_modified

        from app import db
        from app.models.plugin_data import PluginData

        row = PluginData.query.filter_by(plugin_id=STATE_PLUGIN_ID).first()
        if row is None:
            row = PluginData(plugin_id=STATE_PLUGIN_ID, data={})
            db.session.add(row)
        merged = {key: dict(values) for key, values in self.state.items()}
        for key, values in changed.items():
            merged.setdefault(key, {}).update(values)
        row.data = {"cycles": merged}
        flag_modified(row, "data")
        return True

    def committed(self) -> None:
        for key, values in self.pending.items():
            self.state.setdefault(key, {}).update(values)
        self.pending.clear()

    def rolled_back(self) -> None:
        self.pending.clear()
