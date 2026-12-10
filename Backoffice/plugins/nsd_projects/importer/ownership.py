"""Who owns a report's due date, active flag and NSD audience: MOMO, until a Databank admin changes it.

For each report cycle (``AssignedForm`` id) the import remembers the value it last took from MOMO. On the next run a
field is overwritten only when the Databank value still equals that remembered value; otherwise an admin changed it in
the Databank, the change is kept and listed in the import change log. A field the import has never recorded (data
imported before this tracking existed) follows MOMO once, as before, and is tracked from then on.

The remembered values live in ``nsd_import_ownership`` (one row per cycle), written in the same transaction as the
project they belong to, so a failed project leaves no stale record. Only the import writes it, and the import runs
under the NSD import lock.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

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
        from plugins.nsd_projects.models import NsdImportOwnership

        state: Dict[str, dict] = {}
        for row in NsdImportOwnership.query.all():
            record = {}
            if row.due_value:
                record["due"] = row.due_value
            if row.active_value is not None:
                record["active"] = bool(row.active_value)
            if row.audience_value is not None:
                record["audience"] = list(row.audience_value)
            state[str(row.assigned_form_id)] = record
        return cls(state)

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
        from app import db
        from plugins.nsd_projects.models import NsdImportOwnership

        for key, values in changed.items():
            cycle_id = int(key)
            row = NsdImportOwnership.query.filter_by(assigned_form_id=cycle_id).first()
            if row is None:
                row = NsdImportOwnership(assigned_form_id=cycle_id)
                db.session.add(row)
            if "due" in values:
                row.due_value = values["due"]
            if "active" in values:
                row.active_value = values["active"]
            if "audience" in values:
                row.audience_value = list(values["audience"])
        return True

    def committed(self) -> None:
        for key, values in self.pending.items():
            self.state.setdefault(key, {}).update(values)
        self.pending.clear()

    def rolled_back(self) -> None:
        self.pending.clear()
