"""NSD-specific constants on top of core project reporting."""

from app.models.enums import EntityType

# AES / EntityService type — core project entity
ENTITY_TYPE = EntityType.project.value

# Relative CBF clock labels (stored as "<reference> · Y1Q2" on project_cycle assignments)
FINAL_SLOT = "Final"
PROFILE_SLOT = "Project"  # legacy profile period suffix

MAX_QUARTER_YEARS = 3
MAX_QUARTERS_PER_YEAR = 4

QUARTER_TEMPLATE_KEY = "CBF quarter"
FINAL_TEMPLATE_KEY = "CBF final report"
PROFILE_TEMPLATE_KEY = "profile"


def quarter_slot(year: int, quarter: int) -> str:
    return f"Y{int(year)}Q{int(quarter)}"


def all_quarter_slots(max_years: int = MAX_QUARTER_YEARS) -> list:
    return [
        quarter_slot(y, q)
        for y in range(1, max_years + 1)
        for q in range(1, MAX_QUARTERS_PER_YEAR + 1)
    ]


def parse_quarter_slot(period: str):
    """Return (year, quarter) for ``Y1Q2``, else None."""
    import re

    m = re.match(r"^Y(\d+)Q(\d+)$", (period or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


# --- NSIA: quarter reports in Q1 and Q3, the half-year report in Q2, the annual report in Q4, the final report last ---
MAX_NSIA_YEARS = 6


def is_nsia(fund) -> bool:
    return (fund or "").strip().upper() == "NSIA"


def nsia_key_for_slot(slot: str):
    """The NSIA template key (``NSIA quarter`` / ``NSIA half`` / ``NSIA year`` / ``NSIA final report``) of a slot."""
    from plugins.nsd_projects import nsia_labels as nl

    if (slot or "").strip() == FINAL_SLOT:
        return nl.FINAL
    parsed = parse_quarter_slot(slot)
    if not parsed:
        return None
    return {2: nl.SEMI, 4: nl.ANNUAL}.get(parsed[1], nl.QUARTER)


def nsia_slots(max_years: int = MAX_NSIA_YEARS) -> list:
    """(slot, template key) for every quarter slot of an NSIA project, then Final."""
    from plugins.nsd_projects import nsia_labels as nl

    out = [(slot, nsia_key_for_slot(slot)) for slot in all_quarter_slots(max_years)]
    out.append((FINAL_SLOT, nl.FINAL))
    return out


def template_key_for(fund, slot: str):
    """The template key of the report ``slot`` of a project of ``fund`` (CBF unless the fund is NSIA)."""
    if is_nsia(fund):
        return nsia_key_for_slot(slot)
    if (slot or "").strip() == FINAL_SLOT:
        return FINAL_TEMPLATE_KEY
    return QUARTER_TEMPLATE_KEY if parse_quarter_slot(slot) else None


def focal_may_report(fund, slot: str) -> bool:
    """Who fills the report: the final report of a CBF project goes to the National Society focal point and the project
    manager, the other CBF reports to the project manager. NSIA: the quarterly report is the project manager's, the
    half-year, annual and final reports are filled by the focal point together with the project manager."""
    slot = (slot or "").strip()
    if is_nsia(fund):
        return nsia_key_for_slot(slot) not in (None, "NSIA quarter")
    return slot == FINAL_SLOT


def total_years(start, end):
    """The number of project years between two dates (date or ISO string), None when either is missing."""
    import datetime as dt

    def as_date(v):
        if isinstance(v, dt.datetime):
            return v.date()
        if isinstance(v, dt.date):
            return v
        try:
            return dt.date.fromisoformat(str(v)[:10])
        except ValueError:
            return None

    a, b = as_date(start), as_date(end)
    if not a or not b or b < a:
        return None
    return max(1, round((b - a).days / 365.25))
