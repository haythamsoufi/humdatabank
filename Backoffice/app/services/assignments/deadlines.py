"""Deadline timezone policy for assignments.

Policy (PL-18)
--------------
* ``AssignedForm.expiry_date`` and ``AssignmentEntityStatus.due_date`` are *calendar
  dates* chosen by an administrator in the **organization timezone** (Geneva,
  ``Europe/Zurich``; see ``org_logging.ORG_TIMEZONE_NAME``). They are NOT UTC instants.
* ``due_date`` is a ``timestamp without time zone`` column; it always holds that
  calendar date at ``00:00`` (naive, no UTC shift). Display uses the stored calendar
  date as-is.
* A deadline is "reached" when the *organization-local* date is later than the
  stored date; the stored day itself is the last open day (inclusive).
* Invalid ``YYYY-MM-DD`` input is rejected with HTTP 400, never silently dropped.
"""

from __future__ import annotations

from datetime import date, datetime

from app.utils.common.datetime_helpers import now_in_org_timezone

DUE_DATE_FORMAT = "%Y-%m-%d"


class InvalidDueDateError(ValueError):
    """Raised when a submitted due date is not a valid ``YYYY-MM-DD`` calendar date."""


def org_today() -> date:
    """Today's calendar date in the organization timezone."""
    return now_in_org_timezone().date()


def parse_due_date(raw, *, as_date: bool = False):
    """Parse a ``YYYY-MM-DD`` string into the stored form.

    Returns ``None`` for empty input. Raises ``InvalidDueDateError`` for anything else
    that is not a valid date. Returns a naive midnight ``datetime`` (``due_date``
    column) unless ``as_date`` is true.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        parsed = raw.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        return parsed.date() if as_date else parsed
    if isinstance(raw, date):
        return raw if as_date else datetime(raw.year, raw.month, raw.day)
    text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = datetime.strptime(text, DUE_DATE_FORMAT)
    except (ValueError, TypeError) as exc:
        raise InvalidDueDateError(f"Invalid due date '{text[:32]}'; expected YYYY-MM-DD.") from exc
    return parsed.date() if as_date else parsed


def format_due_date(value) -> str:
    """Format a stored due date / expiry date as ``YYYY-MM-DD`` (calendar date, no tz shift)."""
    if value is None:
        return ""
    return value.strftime(DUE_DATE_FORMAT)


def is_past_deadline(value, *, today: date | None = None) -> bool:
    """True when the org-local calendar day is after the stored deadline day."""
    if value is None:
        return False
    deadline = value.date() if isinstance(value, datetime) else value
    return (today or org_today()) > deadline
