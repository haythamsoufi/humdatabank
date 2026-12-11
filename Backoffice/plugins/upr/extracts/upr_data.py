"""Long-form UPR extract for Power BI.

Replaces the Fabric dataflow "UPR Monster" (templates 33, 24, and 23).
Each form item is classified once, then emitted as fact rows. Round comes
from the assignment period (``period_to_round``), not from due dates.
IFRC Secretariat actuals come from the plugin snapshots already used by
the report visuals. SharePoint and the separate planned-funding dataflow
are not queried.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Mapping

from sqlalchemy import and_
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.assignments import AssignedForm, AssignmentEntityStatus
from app.models.core import Country
from app.models.enums import AssignmentEntityStatusValue
from app.models.form_items import FormItem
from app.models.forms import (
    DynamicIndicatorData,
    DynamicSectionContext,
    FormData,
    FormSection,
    RepeatGroupData,
    RepeatGroupInstance,
)
from app.models.indicator_bank import IndicatorBank
from app.models.item_types import (
    bank_type_to_item_type,
    data_type_of,
    family as item_family,
    widget_family_of,
)
from app.models.organization import NationalSociety
from plugins.upr.dashboards.catalog import (
    AREA_LABELS,
    KPI_BANK_IDS,
    PLAN_ITEM_FALLBACKS,
    PLAN_LABEL_NEEDLES,
    PLAN_TEMPLATE_ID,
    PNS_PLAN_LABEL_NEEDLES,
    PNS_PLAN_TEMPLATE_ID,
    PNS_REPORT_LABEL_NEEDLES,
    PNS_REPORT_TEMPLATE_ID,
    REPORT_ITEM_FALLBACKS,
    REPORT_LABEL_NEEDLES,
    REPORT_TEMPLATE_ID,
    section_to_area,
)
from plugins.upr.dashboards.financial import _IFRC_ACTUALS_SNAPSHOTS, _usable_ifrc_actual
from plugins.upr.dashboards.formatters import _year_token, period_to_round, planning_years, strip_trailing_period, to_number
from plugins.upr.dashboards.indicators import _decode_waf_b64_label, _is_other_appeal_text, _split_appeal_label
from plugins.upr.dashboards.matrix import (
    _area_code,
    _funding_column_bucket,
    _funding_entity,
    _iter_matrix_numbers,
)

TEMPLATE_KIND = {
    REPORT_TEMPLATE_ID: "report",
    PLAN_TEMPLATE_ID: "plan",
    PNS_REPORT_TEMPLATE_ID: "pns",
    PNS_PLAN_TEMPLATE_ID: "pns",
}
TEMPLATE_IDS = frozenset(TEMPLATE_KIND)

_NS_LABELS = frozenset({"branches", "local units", "staff", "volunteers"})
_KPI_BANK_ID_SET = frozenset(KPI_BANK_IDS.values())
_PLAN_YEAR_OFFSET = {
    PLAN_ITEM_FALLBACKS["funding_y0"]: 0,
    PLAN_ITEM_FALLBACKS["funding_y1"]: 1,
    PLAN_ITEM_FALLBACKS["funding_y2"]: 2,
}
_PLAN_FUNDING_IDS = frozenset(_PLAN_YEAR_OFFSET)
_REPORT_FUNDING_IDS = frozenset(
    REPORT_ITEM_FALLBACKS[key] for key in ("funding_sources", "expenditure", "sp_breakdown")
)
_MATRIX_ROLES = frozenset(
    {"support", "funding", "activity", "reach", "emergency", "plan_funding", "pns_funding", "pns_plan_funding"}
)
_EA_CODE_RE = re.compile(r"\(([^)]+)\)")
_APPEAL_CODE_RE = re.compile(r"\b(MDR[A-Z0-9]{2,})\b", re.IGNORECASE)
_ID_CHUNK = 2000

_DISAGG_LABELS = {
    "total": "Total",
    "total_direct": "Direct",
    "total_indirect": "Indirect",
    "direct": "Direct",
    "indirect": "Indirect",
    "male": "Total male",
    "female": "Total female",
    "female__5": "Female <5",
    "male__5": "Male <5",
    "male_5_17": "Male 5-17",
    "male_18_49": "Male 18-49",
    "male_50_": "Male 50+",
    "female_5_17": "Female 5-17",
    "female_18_49": "Female 18-49",
    "female_50_": "Female 50+",
    "female_unknown": "Female Unknown age",
    "male_unknown": "Male Unknown age",
    "__5": "Ages <5",
    "5_17": "Ages 5-17",
    "18_49": "Ages 18-49",
    "50_": "Ages 50+",
    "non_binary": "Non-binary",
    "non_binary_18_49": "Non-binary 18-49",
    "unknown": "Other/Unknown",
    "unknown__5": "Other/Unknown <5",
    "unknown_5_17": "Other/Unknown 5-17",
    "unknown_18_49": "Other/Unknown 18-49",
    "unknown_50_": "Other/Unknown 50+",
    "unknown_unknown": "Other/Unknown Unknown age",
}

# Workbook indicatorId values on the UPR Data sheet (not always an IndicatorBank id).
_SHEET_INDICATOR_IDS = {
    "Funding Requirement": 2,
    "Bilateral Support": 3,
    "Transferred": 5,
    "Funding": 733,
    "Expenditure": 734,
}

MASTER_COLUMNS = (
    "Round",
    "ISO3",
    "Country",
    "Year",
    "Source",
    "Data status",
    "Section",
    "SectionB",
    "Entity",
    "NS",
    "Area",
    "Attribute",
    "Breakdown",
    "Indicator",
    "indicatorId",
    "ValueNum",
    "Country Value",
    "PNS Value",
    "Value",
    "UPR Value",
    "EA Code",
    "Applicable/Data not available",
    "PNS reported",
)

FACT_COLUMNS = (
    "submission_id",
    "ISO3",
    "Year",
    "Round",
    "Source",
    "Data status",
    "Region",
    "Country",
    "NS",
    "Section",
    "SectionB",
    "Entity",
    "Attribute",
    "Breakdown",
    "SP/EF",
    "EA Code",
    "Applicable/Data not available",
    "Indicator",
    "Indicator ID",
    "Value",
    "ValueNum",
    "Country Value",
    "PNS Value",
    "PNS reported",
)

# Sex/age/direct-indirect attributes folded into Breakdown JSON on the Total row.
BREAKDOWN_ATTRIBUTES = frozenset(label for key, label in _DISAGG_LABELS.items() if key != "total")
FACT_COLLAPSE_KEY_FIELDS = (
    "submission_id",
    "ISO3",
    "Year",
    "Round",
    "Source",
    "Data status",
    "Region",
    "Country",
    "NS",
    "Section",
    "SectionB",
    "Entity",
    "SP/EF",
    "EA Code",
    "Applicable/Data not available",
    "Indicator",
)

SUBMISSION_COLUMNS = (
    "Round",
    "Country",
    "Region",
    "NS",
    "ISO3",
    "status",
    "fds_validated",
    "submitted_at",
    "due_date",
    "submission_id",
)


@dataclass
class _Entry:
    assignment_entity_status_id: int
    form_item_id: int
    value: Any
    disagg_data: Any
    data_not_available: bool
    not_applicable: bool


@dataclass(frozen=True)
class ItemView:
    id: int
    template_id: int
    item_type: str
    label: str
    section_name: str
    bank_id: int | None
    bank_name: str | None
    bank_area: str | None
    data_type: str | None = None


_YES_NO_DATA_TYPES = frozenset({"yesno", "yes/no", "yes_no", "yes-no", "boolean", "bool"})


def is_yes_no_item(item: ItemView) -> bool:
    """True when the answer is yes/no. ``Value`` is Yes/No and ``ValueNum`` is 1/0."""
    for raw in (item.data_type, item.item_type):
        if (raw or "").strip().lower() in _YES_NO_DATA_TYPES:
            return True
    return False


def is_indicator_item(item: ItemView) -> bool:
    """True for a standard-indicator field.

    ``item_type`` is the data type now (``number``, ``yesno``, ...), and the standard
    indicator is the optional bank link. Legacy rows stored ``item_type='indicator'``.
    Both read the same way here: the entry form's indicator widget.
    """
    return widget_family_of(item.item_type, None, item.bank_id) == "indicator"


def is_question_item(item: ItemView) -> bool:
    """True for a data field that is not a standard indicator (answers, comments, notes)."""
    return item_family(item.item_type) == "field" and not is_indicator_item(item)


def classify_item(item: ItemView) -> str:
    """One role per form item. Matrix roles are emitted as cells; the rest as measures."""
    label = (item.label or "").strip().lower()
    section = (item.section_name or "").strip().lower()
    if is_question_item(item) or "comment" in section:
        return "comment"
    if item.template_id == REPORT_TEMPLATE_ID:
        return _classify_report(item, label)
    if item.template_id == PLAN_TEMPLATE_ID:
        return _classify_plan(item, label)
    if item.template_id == PNS_REPORT_TEMPLATE_ID:
        return _classify_pns(item, label)
    if item.template_id == PNS_PLAN_TEMPLATE_ID:
        return _classify_pns_plan(item, label)
    return "skip"


def _classify_report(item: ItemView, label: str) -> str:
    if _matches(label, REPORT_LABEL_NEEDLES["support"]) or item.id == REPORT_ITEM_FALLBACKS["support"]:
        return "support"
    if item.id in _REPORT_FUNDING_IDS or any(
        _matches(label, REPORT_LABEL_NEEDLES[key]) for key in ("funding_sources", "expenditure", "sp_breakdown")
    ):
        return "funding"
    if _is_ns_expenditure(item):
        return "expenditure"
    if item.bank_id in _KPI_BANK_ID_SET or label in _NS_LABELS:
        return "ns_data"
    if (is_indicator_item(item) or item.bank_id) and "bilateral" not in (item.section_name or "").lower():
        return "core"
    return "skip"


def _classify_plan(item: ItemView, label: str) -> str:
    if _matches(label, PLAN_LABEL_NEEDLES["support"]) or item.id == PLAN_ITEM_FALLBACKS["support"]:
        return "activity"
    if _matches(label, PLAN_LABEL_NEEDLES["reach_emergency"]) or item.id == PLAN_ITEM_FALLBACKS["reach_emergency"]:
        return "emergency"
    if _matches(label, PLAN_LABEL_NEEDLES["reach_longer_term"]) or item.id == PLAN_ITEM_FALLBACKS["reach_longer_term"]:
        return "reach"
    if item.id in _PLAN_FUNDING_IDS or _matches(label, PLAN_LABEL_NEEDLES["funding_y0"]):
        return "plan_funding"
    if item.bank_id in _KPI_BANK_ID_SET or label in _NS_LABELS:
        return "ns_data"
    return "skip"


def _classify_pns(item: ItemView, label: str) -> str:
    if "staff" in label or "delegate" in label:
        return "skip"
    if item.item_type == "matrix" or _matches(label, PNS_REPORT_LABEL_NEEDLES["funding"]):
        return "pns_funding"
    if "fund" in label or "expend" in label:
        return "pns_funding"
    return "skip"


def _classify_pns_plan(item: ItemView, label: str) -> str:
    """T22: a PNS's planned/confirmed funding per host country (row = ``Country.id``)."""
    if "staff" in label or "delegate" in label:
        return "skip"
    if item.item_type == "matrix" or _matches(label, PNS_PLAN_LABEL_NEEDLES["funding"]) or "fund" in label:
        return "pns_plan_funding"
    return "skip"


def _matches(label: str, needles: tuple[str, ...]) -> bool:
    return any(needle in label for needle in needles)


def _is_ns_expenditure(item: ItemView) -> bool:
    for raw in (item.bank_name, item.label):
        text = (raw or "").strip().lower()
        if "total expenditure" in text and "national society" in text:
            return True
    return False


def availability_label(*, data_not_available: bool, not_applicable: bool) -> str:
    if not_applicable:
        return "Not Applicable"
    if data_not_available:
        return "Applicable- data not available"
    return "Applicable"


def attribute_label(key: str) -> str:
    if key in _DISAGG_LABELS:
        return _DISAGG_LABELS[key]
    text = key.replace("__", " <").replace("_", " ").strip()
    if not text:
        return key
    return text[0].upper() + text[1:]


def spef_label(code: str | None) -> str | None:
    mapped = _area_code(code) or section_to_area(code)
    if not mapped:
        token = (code or "").strip()
        if not token:
            return None
        mapped = token
    if mapped == "CC1":
        return AREA_LABELS["CC1"]
    return mapped


def indicator_name(item: ItemView) -> str:
    return strip_trailing_period(item.bank_name or item.label or "")


def horizon_year(period_name: str | None, label: str | None, item_id: int | None = None) -> int | None:
    years = planning_years(period_name)
    if not years:
        return None
    lower = (label or "").lower()
    if any(token in lower for token in ("+2", "year 3", "y2")):
        return years[min(2, len(years) - 1)]
    if any(token in lower for token in ("+1", "year 2", "y1")):
        return years[min(1, len(years) - 1)]
    for year in years:
        if str(year) in lower:
            return year
    offset = _PLAN_YEAR_OFFSET.get(item_id) if item_id is not None else None
    if offset is not None:
        return years[min(offset, len(years) - 1)]
    return years[0]


def _matrix_row_year(row_key: Any) -> int | None:
    """Calendar year when a reach matrix uses years as row headers (e.g. 2027 × SP1)."""
    text = str(row_key or "").strip()
    if re.fullmatch(r"20\d{2}", text):
        return int(text)
    return None


def ea_code_from_text(text: str | None) -> str | None:
    """Appeal code from an emergency row label.

    The label may be ``Name (MDRXX123)``, a bare ``MDRXX123``, or a WAF-wrapped ``b64:`` value, so
    look for an MDR code first and only then fall back to any parenthesised text.
    """
    decoded = _decode_waf_b64_label(text or "")
    appeal = _APPEAL_CODE_RE.search(decoded)
    if appeal:
        return appeal.group(1).upper()
    match = _EA_CODE_RE.search(decoded)
    if not match:
        return None
    code = match.group(1).strip()
    return code or None


def appeal_code_from_text(text: str | None) -> str | None:
    """MDR appeal code from a stored label, context key, or repeat-field value."""
    decoded = _decode_waf_b64_label(text or "")
    if not decoded or _is_other_appeal_text(decoded):
        return None
    _name, paren = _split_appeal_label(decoded)
    match = _APPEAL_CODE_RE.search(paren or decoded)
    if not match:
        return None
    return match.group(1).upper()


def appeal_code_from_payload(value: Any, disagg: Any) -> str | None:
    if isinstance(disagg, dict):
        for key in ("code", "context_key", "appeal_code"):
            found = appeal_code_from_text(str(disagg.get(key) or ""))
            if found:
                return found
        values = disagg.get("values")
        if isinstance(values, dict):
            for raw in values.values():
                if isinstance(raw, str):
                    found = appeal_code_from_text(raw)
                    if found:
                        return found
                elif isinstance(raw, dict):
                    found = appeal_code_from_text(str(raw.get("code") or ""))
                    if found:
                        return found
    if isinstance(value, str):
        return appeal_code_from_text(value)
    return None


def resolve_emergency_appeal(
    contexts_by_section: dict[tuple[int, int], dict[str, Any]],
    contexts_by_slot: dict[tuple[int, int], str],
    codes_by_instance: dict[tuple[int, int], str],
    *,
    aes_id: int,
    section_id: int,
    instance_number: int | None,
) -> tuple[str | None, int | None]:
    """Appeal code and slot for a dynamic emergency indicator.

    The section title is not an appeal code. Prefer the bound context, then
    the repeat instance that holds the emergency operation.
    """
    ctx = contexts_by_section.get((int(aes_id), int(section_id))) or {}
    slot = ctx.get("slot")
    if slot is None and instance_number is not None:
        slot = int(instance_number)
    code = appeal_code_from_text(str(ctx.get("code") or "")) if ctx else None
    if not code and slot is not None:
        code = contexts_by_slot.get((int(aes_id), int(slot)))
    if not code and instance_number is not None:
        code = codes_by_instance.get((int(aes_id), int(instance_number)))
    return code, (int(slot) if slot is not None else None)


def _is_disagg_meta_key(key: str) -> bool:
    """True for payload meta keys like ``_meta``; age band ``__5`` stays usable."""
    return bool(re.match(r"^_[A-Za-z]", key))


def _iter_nested_disagg_numbers(
    raw: dict[str, Any],
    *,
    yes_no: bool = False,
) -> list[tuple[str, float]]:
    points: list[tuple[str, float]] = []
    for child_key, child_raw in raw.items():
        if not isinstance(child_key, str) or _is_disagg_meta_key(child_key):
            continue
        number = _yes_no_number(child_raw) if yes_no else to_number(child_raw)
        if number is None:
            continue
        points.append((child_key, number))
    return points


def iter_measure_points(
    value: Any,
    disagg: Any,
    *,
    yes_no: bool = False,
) -> Iterator[tuple[str, float]]:
    """Scalar value is attribute Total. Disagg keys are additional attributes.

    Nested ``direct`` / ``indirect`` objects (sex, age, sex_age modes) are flattened
    into their leaf attributes, and Direct/Indirect is also emitted as the nested sum.

    A stored total is skipped when the scalar already supplied Total, so the
    same amount is not emitted twice.
    """
    scalar = _yes_no_number(value) if yes_no else to_number(value)
    if yes_no and _is_yes_no(value):
        if scalar is None:
            scalar_emitted = False
        else:
            yield "Total", scalar
            scalar_emitted = True
    elif scalar is not None:
        yield "Total", scalar
        scalar_emitted = True
    else:
        scalar_emitted = False

    values = _disagg_values(disagg)
    for key, raw in values.items():
        if key == "total" and scalar_emitted:
            continue
        if isinstance(raw, dict):
            nested = _iter_nested_disagg_numbers(raw, yes_no=yes_no)
            for child_key, number in nested:
                yield attribute_label(child_key), number
            if nested and key in {"direct", "indirect", "total_direct", "total_indirect"}:
                container_key = {
                    "direct": "total_direct",
                    "indirect": "total_indirect",
                }.get(key, key)
                yield attribute_label(container_key), sum(number for _, number in nested)
            continue
        number = _yes_no_number(raw) if yes_no else to_number(raw)
        if number is None:
            continue
        yield attribute_label(str(key)), number


def _is_yes_no(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"yes", "no"}


def _yes_no_number(value: Any) -> float | None:
    if _is_yes_no(value):
        return 1.0 if value.strip().lower() == "yes" else 0.0
    return to_number(value)


def _contains_yes_no(value: Any, disagg: Any) -> bool:
    if _is_yes_no(value):
        return True
    for raw in _disagg_values(disagg).values():
        if isinstance(raw, dict):
            if any(_is_yes_no(child) for child in raw.values()):
                return True
        elif _is_yes_no(raw):
            return True
    return False


def _stamp_yes_no_value(row: dict[str, Any], number: float) -> None:
    """Yes/No text in ``Value``, 1 or 0 in ``ValueNum``. Other amounts stay numeric."""
    if number == 1:
        row["Value"] = "Yes"
        row["ValueNum"] = 1
    elif number == 0:
        row["Value"] = "No"
        row["ValueNum"] = 0


def _disagg_values(disagg: Any) -> dict[str, Any]:
    if not isinstance(disagg, dict):
        return {}
    values = disagg.get("values") if "values" in disagg else disagg
    if not isinstance(values, dict):
        return {}
    return {
        str(key): raw
        for key, raw in values.items()
        if isinstance(key, str) and not key.startswith("_") and key not in {"mode", "values"}
    }


def _json_number(number: float) -> int | float:
    if number == int(number):
        return int(number)
    return float(number)


def assignment_year(place: dict[str, Any]) -> int | None:
    """Return an integer year for every supported UPR round."""
    period_year = _year_token(str(place.get("period_name") or ""))
    if period_year is not None:
        return period_year
    match = re.fullmatch(r"(?:P|AR|MYR)(\d{2})", str(place.get("round") or "").strip().upper())
    if not match:
        return None
    return 2000 + int(match.group(1))


def blank_fact(place: dict[str, Any]) -> dict[str, Any]:
    return {
        "Round": place.get("round") or None,
        "ISO3": place.get("iso3"),
        "Country": place.get("country"),
        "NS": place.get("ns"),
        "Region": place.get("region"),
        "Section": None,
        "SectionB": None,
        "Source": place.get("source") or "Country Data",
        "Data status": data_status_label(place.get("status")),
        "Entity": None,
        "Attribute": None,
        "Breakdown": None,
        "SP/EF": None,
        "Applicable/Data not available": "Applicable",
        "Indicator": None,
        "Indicator ID": None,
        "Value": None,
        "ValueNum": None,
        "Country Value": None,
        "PNS Value": None,
        "PNS reported": None,
        "Year": assignment_year(place),
        "EA Code": None,
        "submission_id": place.get("submission_id"),
    }


def data_status_label(status: Any) -> str | None:
    """Display form for assignment status: ``pending`` → ``Pending``, ``in_progress`` → ``In Progress``."""
    text = _status_text(status).strip()
    if not text:
        return None
    return text.replace("_", " ").title()


def _is_emergency_section(section: Any) -> bool:
    text = str(section or "").strip()
    return text == "Emergencies" or text.startswith("Emergency")


def fill_section_b(fact: dict[str, Any]) -> None:
    """``SectionB`` is the appeal code when the row has one; otherwise it repeats ``Section``."""
    section = fact.get("Section")
    ea_code = fact.get("EA Code") or None
    if ea_code:
        fact["SectionB"] = ea_code
        return
    if not section:
        return
    if _is_emergency_section(section):
        fact["SectionB"] = fact.get("SectionB") or section
        return
    fact["SectionB"] = section


def fill_entity(fact: dict[str, Any]) -> None:
    """Blank Entity becomes ``PNS`` for PNS Data rows and ``HNS`` otherwise."""
    if fact.get("Entity") is not None:
        return
    if fact.get("Source") == "PNS Data":
        fact["Entity"] = "PNS"
    else:
        fact["Entity"] = "HNS"


def breakdown_from_disagg(value: Any, disagg: Any, *, yes_no: bool = False) -> dict[str, int | float] | None:
    """Sex/age/direct-indirect leaf amounts for a ``Breakdown`` JSON object."""
    out: dict[str, int | float] = {}
    for attribute, number in iter_measure_points(value, disagg, yes_no=yes_no):
        if attribute in BREAKDOWN_ATTRIBUTES:
            out[attribute] = _json_number(number)
    return out or None


def collapse_breakdowns(
    rows: list[dict[str, Any]],
    *,
    columns: tuple[str, ...],
    key_fields: tuple[str, ...],
    blank_value_fields: tuple[str, ...] = ("Value", "ValueNum"),
) -> list[dict[str, Any]]:
    """Fold Direct / sex-age attributes into ``Breakdown`` JSON on the Total row.

    Funding sources, support ticks, reach SP/EA attributes, and other non-disaggregation
    attributes stay as their own rows.
    """
    grouped: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(tuple(row.get(field) for field in key_fields), []).append(row)

    collapsed: list[dict[str, Any]] = []
    for members in grouped.values():
        breakdown_rows = [row for row in members if row.get("Attribute") in BREAKDOWN_ATTRIBUTES]
        if not breakdown_rows:
            collapsed.extend(members)
            continue

        breakdown = {
            str(row["Attribute"]): row["ValueNum"]
            for row in breakdown_rows
            if row.get("Attribute") is not None and row.get("ValueNum") is not None
        }
        kept = [row for row in members if row.get("Attribute") not in BREAKDOWN_ATTRIBUTES]
        totals = [row for row in kept if row.get("Attribute") == "Total"]

        if totals:
            main = max(
                totals,
                key=lambda row: (row.get("ValueNum") is not None, abs(float(row["ValueNum"] or 0))),
            )
            others = [row for row in kept if row is not main]
        else:
            main = {field: breakdown_rows[0].get(field) for field in columns}
            main["Attribute"] = "Total"
            for field in blank_value_fields:
                main[field] = None
            others = kept

        main["Breakdown"] = breakdown or None
        collapsed.append(main)
        collapsed.extend(others)
    return collapsed


def finish_fact_rows(
    facts: list[dict[str, Any]],
    *,
    status_by_submission: dict[Any, Any],
    columns: tuple[str, ...] = FACT_COLUMNS,
    key_fields: tuple[str, ...] = FACT_COLLAPSE_KEY_FIELDS,
) -> list[dict[str, Any]]:
    """SectionB / Entity defaults, Breakdown collapse, and column projection for ``/data``."""
    for fact in facts:
        if fact.get("Data status") is None:
            fact["Data status"] = data_status_label(status_by_submission.get(fact.get("submission_id")))
        fill_section_b(fact)
        fill_entity(fact)
        fact.setdefault("Breakdown", None)
        fact.setdefault("Indicator ID", None)
    collapsed = collapse_breakdowns(facts, columns=columns, key_fields=key_fields)
    return [{column: row.get(column) for column in columns} for row in collapsed]


def finish_master_rows(
    rows: list[dict[str, Any]],
    *,
    status_by_submission: dict[Any, Any],
) -> list[dict[str, Any]]:
    """SectionB / Entity defaults and column projection for ``/master``."""
    for row in rows:
        if row.get("Data status") is None:
            row["Data status"] = data_status_label(status_by_submission.get(row.get("submission_id")))
        fill_section_b(row)
        fill_entity(row)
        row.setdefault("Breakdown", None)
    return [{column: row.get(column) for column in MASTER_COLUMNS} for row in rows]


def _with_value(row: dict[str, Any], number: float) -> dict[str, Any]:
    rendered = _json_number(number)
    row["Value"] = rendered
    row["ValueNum"] = rendered
    return row


def measure_facts(
    place: dict[str, Any],
    *,
    table: str,
    indicator: str | None,
    section: str | None,
    spef: str | None,
    year: int | None,
    value: Any,
    disagg: Any,
    data_not_available: bool,
    not_applicable: bool,
    yes_no: bool = False,
    yes_no_field: bool = False,
    ea_code: str | None = None,
) -> list[dict[str, Any]]:
    points = list(iter_measure_points(value, disagg, yes_no=yes_no))
    as_yes_no = yes_no_field or (yes_no and _contains_yes_no(value, disagg))
    status = availability_label(data_not_available=data_not_available, not_applicable=not_applicable)
    if not points:
        if status == "Applicable":
            return []
        row = blank_fact(place)
        row.update(
            {
                "Section": table,
                "SectionB": section,
                "Indicator": indicator,
                "Attribute": "Total",
                "SP/EF": spef,
                "Year": year if year is not None else assignment_year(place),
                "EA Code": ea_code,
                "Applicable/Data not available": status,
            }
        )
        return [row]
    rows = []
    for attribute, number in points:
        row = blank_fact(place)
        row.update(
            {
                "Section": table,
                "SectionB": section,
                "Indicator": indicator,
                "Attribute": attribute,
                "SP/EF": spef,
                "Year": year if year is not None else assignment_year(place),
                "EA Code": ea_code,
                "Applicable/Data not available": status,
            }
        )
        rows.append(_with_value(row, number))
        if as_yes_no:
            _stamp_yes_no_value(rows[-1], number)
    return rows


def facts_for_item(
    item: ItemView,
    role: str,
    place: dict[str, Any],
    *,
    value: Any,
    disagg: Any,
    data_not_available: bool = False,
    not_applicable: bool = False,
    ns_by_id: dict[int, str] | None = None,
    emergency_index: dict[tuple[int, str], int] | None = None,
    country_by_id: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    if role == "comment" or role == "skip":
        return []
    ns_by_id = ns_by_id or {}
    if emergency_index is None:
        emergency_index = {}
    if role in _MATRIX_ROLES:
        rows = _matrix_facts(
            item,
            role,
            place,
            disagg,
            ns_by_id=ns_by_id,
            emergency_index=emergency_index,
            country_by_id=country_by_id or {},
        )
    else:
        table, section, indicator = _scalar_labels(item, role)
        spef = spef_label(item.bank_area) or spef_label(item.section_name)
        if place.get("template") == "plan":
            section = None
        rows = measure_facts(
            place,
            table=table,
            indicator=indicator,
            section=section,
            spef=spef,
            year=None,
            value=value,
            disagg=None if _disagg_mode(disagg) == "matrix" else disagg,
            data_not_available=data_not_available,
            not_applicable=not_applicable,
            yes_no=is_yes_no_item(item),
            yes_no_field=is_yes_no_item(item),
        )
    if item.bank_id is not None:
        bank_id = int(item.bank_id)
        for row in rows:
            if row.get("Indicator ID") is None:
                row["Indicator ID"] = bank_id
    return rows


def _scalar_labels(item: ItemView, role: str) -> tuple[str, str | None, str]:
    if role == "expenditure":
        return "Funding", "Funding", "Expenditure"
    if role == "ns_data":
        return "NS Data", "NS Data", indicator_name(item)
    return "Core indicators", "Core indicators", indicator_name(item)


def _disagg_mode(disagg: Any) -> str | None:
    if isinstance(disagg, dict):
        mode = disagg.get("mode")
        return str(mode) if mode else None
    return None


def _matrix_facts(
    item: ItemView,
    role: str,
    place: dict[str, Any],
    disagg: Any,
    *,
    ns_by_id: dict[int, str],
    emergency_index: dict[tuple[int, str], int],
    country_by_id: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    cells = _matrix_cells_from_disagg(disagg)
    if role == "pns_plan_funding":
        return _pns_plan_funding_facts(place, cells, country_by_id or {})
    if role == "support":
        return _support_facts(place, cells, ns_by_id, table="Support")
    if role == "activity":
        return _support_facts(place, cells, ns_by_id, table="Activities", only_one=True)
    if role == "funding":
        return _report_funding_facts(place, cells)
    if role == "plan_funding":
        return _plan_funding_facts(item, place, cells, ns_by_id)
    if role == "pns_funding":
        return _pns_funding_facts(place, cells, country_by_id or {})
    if role == "reach":
        return _reach_facts(item, place, cells, ns_by_id, emergencies=False, emergency_index=emergency_index)
    if role == "emergency":
        return _reach_facts(item, place, cells, ns_by_id, emergencies=True, emergency_index=emergency_index)
    return []


def _matrix_cells_from_disagg(disagg: Any) -> dict[str, Any]:
    if not isinstance(disagg, dict):
        return {}
    values = disagg.get("values") if "values" in disagg else disagg
    if not isinstance(values, dict):
        return {}
    return {
        str(key): raw
        for key, raw in values.items()
        if isinstance(key, str) and not key.startswith("_") and key not in {"mode", "values"}
    }


def _named_row(row: str, ns_by_id: dict[int, str]) -> tuple[str | None, str | None]:
    """Return ``(entity, ns_name)`` for a matrix row."""
    if not row:
        return None, None
    named = _funding_entity(row)
    if named:
        return named, None
    if row.isdigit():
        return "PNS", ns_by_id.get(int(row))
    return None, None


def _support_facts(
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_by_id: dict[int, str],
    *,
    table: str,
    only_one: bool = False,
) -> list[dict[str, Any]]:
    section = table if place.get("template") != "plan" else None
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        if not row_key or (col or "").strip().lower() == "total":
            continue
        if only_one and number != 1:
            continue
        spef, _, attribute = (col or "").partition(" ")
        _, ns_name = _named_row(row_key, ns_by_id)
        if ns_name is None and not row_key.isdigit():
            ns_name = row_key
        fact = blank_fact(place)
        fact.update(
            {
                "Section": table,
                "SectionB": section,
                "Entity": "PNS",
                "NS": ns_name or place.get("ns"),
                "Attribute": attribute or None,
                "SP/EF": spef_label(spef),
                "Indicator": (
                    "Planned Bilateral Support" if table == "Activities" else "Bilateral Support"
                ),
            }
        )
        rows.append(_with_value(fact, number))
    return rows


def _report_funding_indicator(col: str) -> str | None:
    lower = (col or "").strip().lower()
    if not lower:
        return None
    if "expenditure" in lower:
        return "Expenditure"
    if "funding" in lower or lower in {"ns_fun", "ns fun", "total", "row_total"}:
        return "Funding"
    return None


def _report_funding_facts(place: dict[str, Any], cells: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        indicator = _report_funding_indicator(col)
        if indicator is None:
            continue
        lower_col = (col or "").strip().lower()
        entity, _ns = _named_row(row_key, {})
        if not (row_key or "").strip():
            if "expenditure" in lower_col or "funding" in lower_col:
                continue
            attribute = "Total"
            spef = None
            entity_name = None
        elif entity:
            attribute = "Funding Source"
            spef = None
            entity_name = entity
        else:
            attribute = "SP Breakdown"
            spef = spef_label(row_key)
            entity_name = None
        fact = blank_fact(place)
        fact.update(
            {
                "Section": "Funding",
                "SectionB": "Funding",
                "Source": "Country Data",
                "Entity": entity_name,
                "Attribute": attribute,
                "SP/EF": spef,
                "Indicator": indicator,
            }
        )
        rows.append(_with_value(fact, number))
    return rows


def _header_ea_code(cells: dict[str, Any], col: str | None) -> str | None:
    """Appeal code picked in the matrix's selectable column header (``col_header|EA1``)."""
    raw = cells.get(f"col_header|{(col or '').strip()}")
    if isinstance(raw, dict):
        raw = raw.get("label") or raw.get("value")
    return ea_code_from_text(str(raw)) if raw else None


def _plan_funding_facts(
    item: ItemView,
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_by_id: dict[int, str],
) -> list[dict[str, Any]]:
    year = horizon_year(place.get("period_name"), item.label, item.id)
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        if (col or "").strip().lower() in {"total", "row_total"}:
            attribute = "Total"
            spef = None
        else:
            bucket = _funding_column_bucket(col)
            spef = spef_label(col)
            if bucket == "emergency":
                attribute = "Emergency Operations"
            elif bucket == "longer_term":
                attribute = "Longer-term"
            else:
                attribute = col or None
        entity, ns_name = _named_row(row_key, ns_by_id)
        fact = blank_fact(place)
        fact.update(
            {
                "Section": "Funding",
                "SectionB": None,
                "Entity": entity or (row_key or None),
                # A PNS row names that PNS, so it lines up with the PNS's own T22 report.
                "NS": ns_name or place.get("ns"),
                "Attribute": attribute,
                "SP/EF": spef,
                "Indicator": "Funding Requirement",
                "Indicator ID": _SHEET_INDICATOR_IDS.get("Funding Requirement"),
                "Year": year,
                "EA Code": _header_ea_code(cells, col),
            }
        )
        rows.append(_with_value(fact, number))
    return rows


def _pns_column_indicator(col: str) -> str | None:
    lower = (col or "").strip().lower()
    if not lower or lower in {"total", "row_total"}:
        return None
    if any(token in lower for token in ("staff", "delegate", "funding requirement")):
        return None
    if "expend" in lower:
        return "Expenditure"
    if "transfer" in lower:
        return "Transferred"
    if "fund" in lower:
        return "Funding"
    # On the PNS reporting matrix, SP/EF columns are the expenditure breakdown.
    token = (col or "").strip().split("_", 1)[0].split(" ", 1)[0]
    if _area_code(token) in {"SP1", "SP2", "SP3", "SP4", "SP5", "EFs", "EF1", "EF2", "EF3", "EF4"}:
        return "Expenditure"
    return None


def _pns_funding_facts(
    place: dict[str, Any],
    cells: dict[str, Any],
    country_by_id: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """T23 cells ``{host_country_id}_{Total Funding|...}``.

    Rows are shaped like the host country's own rows: ISO3/Country are the host,
    NS is the reporting PNS (same pattern as T22 plan funding and the master sheet).
    """
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        indicator = _pns_column_indicator(col)
        if indicator is None:
            continue
        host = country_by_id.get(int(row_key)) if row_key.isdigit() else None
        area_token = (col or "").strip().split("_", 1)[0].split(" ", 1)[0]
        fact = blank_fact(place)
        fact.update(
            {
                "ISO3": (host or {}).get("iso3") or place.get("iso3"),
                "Country": (host or {}).get("name") or place.get("country"),
                "Region": (host or {}).get("region") or place.get("region"),
                "Section": "Funding",
                "SectionB": "Funding",
                "Source": "PNS Data",
                "Entity": "PNS",
                "Attribute": "Funding Source",
                "SP/EF": spef_label(area_token),
                "Indicator": indicator,
            }
        )
        fact = _with_value(fact, number)
        fact["PNS Value"] = fact["ValueNum"]
        fact["PNS reported"] = "Yes" if _pns_reported(place) else None
        rows.append(fact)
    return rows


_T22_COLUMN = re.compile(r"^(?P<code>SP[1-5]|EFs|fr_tot|confirmedfn)(?:_(?P<year>\d{4}))?$", re.IGNORECASE)


def _pns_plan_funding_facts(
    place: dict[str, Any],
    cells: dict[str, Any],
    country_by_id: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """T22 cells ``{host_country_id}_{SP1|...|fr_tot|confirmedfn}_{year}`` (legacy: no year suffix).

    Rows are shaped like the host country's own plan rows: ISO3/Country are the host, NS is the
    reporting PNS, so they merge with the T24 PNS rows (see ``_merge_pns_plan_funding``).
    """
    reported = _pns_reported(place)
    first_year = assignment_year(place)
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        col = (col or "").strip()
        match = _T22_COLUMN.match(col)
        if match:
            code = match.group("code")
            year = int(match.group("year")) if match.group("year") else first_year
        elif col.lower() in {"total", "row_total"}:
            code, year = "fr_tot", first_year
        else:
            continue
        lower = code.lower()
        if lower == "fr_tot":
            attribute, spef, indicator = "Total", None, "Funding Requirement"
        elif lower == "confirmedfn":
            attribute, spef, indicator = "Total", None, "Confirmed Funding"
        else:
            attribute, spef, indicator = "Longer-term", spef_label(code), "Funding Requirement"
        host = country_by_id.get(int(row_key)) if row_key.isdigit() else None
        fact = blank_fact(place)
        fact.update(
            {
                "ISO3": (host or {}).get("iso3") or place.get("iso3"),
                "Country": (host or {}).get("name") or place.get("country"),
                "Region": (host or {}).get("region") or place.get("region"),
                "Section": "Funding",
                "SectionB": None,
                "Source": "PNS Data",
                "Entity": "PNS",
                "Attribute": attribute,
                "SP/EF": spef,
                "Indicator": indicator,
                "Indicator ID": (
                    _SHEET_INDICATOR_IDS.get("Funding Requirement")
                    if indicator == "Funding Requirement"
                    else None
                ),
                "Year": year,
                "PNS reported": "Yes" if reported else None,
            }
        )
        fact = _with_value(fact, number)
        fact["PNS Value"] = fact["ValueNum"]
        rows.append(fact)
    return _ensure_pns_plan_fact_totals(rows)


def _is_plan_funding_indicator(indicator: Any) -> bool:
    """Plan / PNS-plan funding requirement (not reporting ``Funding`` / expenditure)."""
    text = str(indicator or "").strip().lower()
    return text in {"funding requirement", "funding requirements", "funding"}


def _ensure_pns_plan_fact_totals(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Emit ``Attribute=Total`` when a PNS has Longer-term/EA cells but no Total.

    Applies to both T22 (PNS Data) and host-plan PNS rows (Country Data). Forms often
    store SP1/SP2/… without a row-total / ``fr_tot`` cell; API consumers still need Total.

    When a reported PNS left the host blank, theme ``ValueNum`` is null but ``Country Value``
    remains — still emit Total so Country Value (and overall UPR Value) has a roll-up row.
    """
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        if not _is_plan_funding_indicator(row.get("Indicator")):
            continue
        if str(row.get("Entity") or "").upper() != "PNS":
            continue
        if not row.get("NS"):
            continue
        key = (row.get("Round"), row.get("ISO3"), row.get("NS"), row.get("Year"))
        groups.setdefault(key, []).append(row)

    extras: list[dict[str, Any]] = []
    for members in groups.values():
        has_total = any(r.get("Attribute") == "Total" and not r.get("SP/EF") for r in members)
        if has_total:
            continue
        theme_rows = [
            r
            for r in members
            if r.get("Attribute") in {"Longer-term", "Emergency Operations"}
            and (r.get("ValueNum") is not None or r.get("Country Value") is not None)
        ]
        if not theme_rows:
            continue
        value_parts = [float(r["ValueNum"]) for r in theme_rows if r.get("ValueNum") is not None]
        country_parts = [
            float(r["Country Value"]) for r in theme_rows if r.get("Country Value") is not None
        ]
        if not country_parts and value_parts and all(r.get("Source") == "Country Data" for r in theme_rows):
            country_parts = list(value_parts)
        pns_parts = [float(r["PNS Value"]) for r in theme_rows if r.get("PNS Value") is not None]
        theme_sum = sum(value_parts) if value_parts else None
        country_sum = sum(country_parts) if country_parts else None
        pns_sum = sum(pns_parts) if pns_parts else None
        if (theme_sum is None or theme_sum == 0) and (country_sum is None or country_sum == 0):
            continue
        template = theme_rows[0]
        fact = dict(template)
        fact.update(
            {
                "Attribute": "Total",
                "SP/EF": None,
                "EA Code": None,
                "Indicator": "Funding Requirement",
                "Indicator ID": _SHEET_INDICATOR_IDS.get("Funding Requirement"),
            }
        )
        if theme_sum is not None:
            fact = _with_value(fact, theme_sum)
        else:
            fact["Value"] = fact["ValueNum"] = None
        fact["Country Value"] = _json_number(country_sum) if country_sum is not None else None
        if fact.get("Source") == "PNS Data":
            fact["PNS Value"] = (
                _json_number(pns_sum) if pns_sum is not None else fact.get("ValueNum")
            )
        elif fact.get("PNS reported") == "Yes":
            fact["PNS Value"] = _json_number(pns_sum) if pns_sum is not None else None
        else:
            fact["PNS Value"] = None
        extras.append(fact)
    if extras:
        rows.extend(extras)
    return rows


def _reach_facts(
    item: ItemView,
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_by_id: dict[int, str],
    *,
    emergencies: bool,
    emergency_index: dict[tuple[int, str], int],
) -> list[dict[str, Any]]:
    default_year = horizon_year(place.get("period_name"), item.label, item.id)
    submission_id = place.get("submission_id")
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        row_year = None if emergencies else _matrix_row_year(row_key)
        if row_year is not None:
            # Longer-term reach matrix: rows are calendar years, columns are SP/EF.
            entity, ns_name = "HNS", None
            label = str(row_key)
            attribute = col or None
            spef = spef_label(col)
            year = row_year
        else:
            entity, ns_name = _named_row(row_key, ns_by_id)
            label = row_key if not row_key.isdigit() else (ns_name or row_key)
            if emergencies:
                # Same layout as plan funding: SP/EF holds EA1..EAn; Attribute is the matrix column.
                attribute = spef_label(col) or col or "Total"
                spef = _emergency_attribute(emergency_index, submission_id, label)
            else:
                attribute = col or None
                spef = spef_label(col)
            year = default_year
        fact = blank_fact(place)
        fact.update(
            {
                # Same section as longer-term reach and the UPR Master sheet; emergency appeals
                # stay identifiable via SP/EF (EA1..) and EA Code.
                "Section": "Reach",
                "SectionB": None,
                "Entity": entity,
                "NS": place.get("ns"),
                "Attribute": attribute,
                "SP/EF": spef,
                "Indicator": "People to be reached",
                "Year": year,
                "EA Code": ea_code_from_text(label) if emergencies else None,
            }
        )
        rows.append(_with_value(fact, number))
    return rows


def _emergency_attribute(index: dict[tuple[int, str], int], submission_id: Any, label: str) -> str:
    """Stable ``EA1``..``EAn`` for an emergency appeal (SP/EF; matches funding columns).

    The slot number is stored in *index*; nothing is persisted to the database.
    """
    key = (int(submission_id or 0), label)
    if key not in index:
        used = sum(1 for sub, _label in index if sub == key[0])
        index[key] = used + 1
    return f"EA{index[key]}"


def dynamic_facts(
    place: dict[str, Any],
    *,
    indicator: str,
    area: str | None,
    value: Any,
    disagg: Any,
    data_not_available: bool,
    not_applicable: bool,
    section_name: str | None,
    appeal_code: str | None,
    slot: int | None,
) -> list[dict[str, Any]]:
    if appeal_code or slot:
        table = f"Emergency {slot}" if slot else "Emergencies"
        section = appeal_code or appeal_code_from_text(section_name)
        ea_code = section
    else:
        table = "Other indicators"
        section = "Other indicators"
        ea_code = None
    return measure_facts(
        place,
        table=table,
        indicator=strip_trailing_period(indicator),
        section=section,
        spef=spef_label(area),
        year=None,
        value=value,
        disagg=disagg,
        data_not_available=data_not_available,
        not_applicable=not_applicable,
        yes_no=True,
        ea_code=ea_code,
    )


def system_facts_from_snapshot(
    payload: dict[str, Any],
    *,
    regions_by_iso3: dict[str, str] | None = None,
    rounds: list[str] | None = None,
) -> list[dict[str, Any]]:
    """One row per country, bucket, metric, and round listed on the snapshot."""
    regions = regions_by_iso3 or {}
    wanted = {code.upper() for code in rounds} if rounds else None
    snapshot_rounds = [str(code) for code in (payload.get("rounds") or []) if code]
    if wanted is not None:
        snapshot_rounds = [code for code in snapshot_rounds if code.upper() in wanted]
    by_iso2 = payload.get("by_iso2") if isinstance(payload.get("by_iso2"), dict) else {}
    year = None
    for period in payload.get("period_names") or []:
        year = _year_token(str(period))
        if year:
            break
    rows: list[dict[str, Any]] = []
    buckets = (("longer_term", "Longer-term"), ("emergency", "Emergency Operations"))
    for code in snapshot_rounds:
        for rec in by_iso2.values():
            if not isinstance(rec, dict):
                continue
            iso3 = str(rec.get("iso3") or "").strip().upper() or None
            country = rec.get("country")
            if _is_testland(country, iso3):
                continue
            for bucket_key, attribute in buckets:
                metrics = rec.get(bucket_key)
                if not isinstance(metrics, dict):
                    continue
                for metric_key, indicator in (("funding", "Funding"), ("expenditure", "Expenditure")):
                    number = _usable_ifrc_actual(metrics.get(metric_key))
                    if number is None:
                        continue
                    fact = blank_fact(
                        {
                            "round": code,
                            "iso3": iso3,
                            "country": country,
                            "ns": "IFRC Secretariat",
                            "region": regions.get(iso3 or ""),
                            "source": "IFRC System",
                            "template": "report",
                        }
                    )
                    fact.update(
                        {
                            "Section": "Funding",
                            "SectionB": "Funding",
                            "Entity": "IFRC Secretariat",
                            "Attribute": attribute,
                            "Indicator": indicator,
                            "Year": year,
                        }
                    )
                    rows.append(_with_value(fact, number))
    return rows


def blank_master(place: dict[str, Any]) -> dict[str, Any]:
    reported = None
    if place.get("template") == "pns" and _status_text(place.get("status")).lower() in {"submitted", "approved"}:
        reported = "Yes"
    return {
        "ISO3": place.get("iso3"),
        "Country": place.get("country"),
        "Round": place.get("round") or None,
        "Year": assignment_year(place),
        "Source": place.get("source") or "Country Data",
        "Data status": data_status_label(place.get("status")),
        "Section": None,
        "SectionB": None,
        "Entity": "HNS",
        "NS": place.get("ns"),
        "Area": "Total",
        "Attribute": "Total",
        "Breakdown": None,
        "Indicator": None,
        "indicatorId": None,
        "ValueNum": None,
        "Country Value": None,
        "PNS Value": None,
        "Value": None,
        "UPR Value": None,
        "EA Code": None,
        "Applicable/Data not available": "Applicable",
        "PNS reported": reported,
    }


def _sheet_indicator_id(item: ItemView, indicator: str | None) -> int | None:
    if item.bank_id:
        return int(item.bank_id)
    return _SHEET_INDICATOR_IDS.get(indicator or "")


def _master_total(value: Any, disagg: Any, *, yes_no: bool = False) -> float | None:
    """One flat amount. Sex/age parts stay out of this sheet."""
    for attribute, number in iter_measure_points(value, disagg, yes_no=yes_no):
        if attribute == "Total":
            return number
    return None


def _put_master_amount(row: dict[str, Any], number: float, *, funding: bool) -> dict[str, Any]:
    rendered = _json_number(number)
    row["ValueNum"] = rendered
    if funding and row.get("Source") == "PNS Data":
        row["PNS Value"] = rendered
    elif funding:
        row["Country Value"] = rendered
    return row


def master_rows_for_item(
    item: ItemView,
    role: str,
    place: dict[str, Any],
    *,
    value: Any,
    disagg: Any,
    data_not_available: bool = False,
    not_applicable: bool = False,
    ns_by_id: dict[int, str] | None = None,
    ns_country_by_id: dict[int, dict[str, Any]] | None = None,
    emergency_index: dict[tuple[int, str], int] | None = None,
    country_by_id: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One UPR Data-sheet row per area, not per disaggregation."""
    if role in {"comment", "skip"}:
        return []
    ns_by_id = ns_by_id or {}
    ns_country_by_id = ns_country_by_id or {}
    if emergency_index is None:
        emergency_index = {}
    if role in _MATRIX_ROLES:
        return _master_matrix_rows(
            item,
            role,
            place,
            disagg,
            ns_by_id=ns_by_id,
            ns_country_by_id=ns_country_by_id,
            emergency_index=emergency_index,
            country_by_id=country_by_id or {},
        )
    measure_disagg = None if _disagg_mode(disagg) == "matrix" else disagg
    yes_no = is_yes_no_item(item)
    total = _master_total(value, measure_disagg, yes_no=yes_no)
    status = availability_label(data_not_available=data_not_available, not_applicable=not_applicable)
    if total is None and status == "Applicable":
        return []
    section, area = _master_scalar_section(item, role)
    row = blank_master(place)
    row.update(
        {
            "Section": section,
            "Area": area,
            "Attribute": "Total",
            "Breakdown": breakdown_from_disagg(value, measure_disagg, yes_no=yes_no),
            "Indicator": "Expenditure" if role == "expenditure" else indicator_name(item),
            "indicatorId": _sheet_indicator_id(item, "Expenditure" if role == "expenditure" else indicator_name(item)),
            "Applicable/Data not available": status,
            "Year": (
                horizon_year(place.get("period_name"), item.label, item.id)
                if place.get("template") == "plan"
                else assignment_year(place)
            ),
        }
    )
    if total is None:
        return [row]
    written = _put_master_amount(row, total, funding=role == "expenditure")
    if yes_no:
        _stamp_yes_no_value(written, total)
    return [written]


def _master_scalar_section(item: ItemView, role: str) -> tuple[str, str]:
    if role == "expenditure":
        return "Funding", "Total"
    if role == "ns_data":
        return "NS Data", "Total"
    return "Core indicators", spef_label(item.bank_area) or spef_label(item.section_name) or "Total"


def _master_matrix_rows(
    item: ItemView,
    role: str,
    place: dict[str, Any],
    disagg: Any,
    *,
    ns_by_id: dict[int, str],
    ns_country_by_id: dict[int, dict[str, Any]],
    emergency_index: dict[tuple[int, str], int],
    country_by_id: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    cells = _matrix_cells_from_disagg(disagg)
    if role == "pns_plan_funding":
        return _master_pns_plan_funding_rows(place, cells, country_by_id or {})
    if role in {"support", "activity"}:
        return _master_support_rows(item, place, cells, ns_by_id, planned=role == "activity")
    if role == "funding":
        return _master_report_funding_rows(place, cells)
    if role == "plan_funding":
        return _master_plan_funding_rows(item, place, cells, ns_by_id)
    if role == "pns_funding":
        return _master_pns_funding_rows(place, cells, ns_country_by_id)
    if role in {"reach", "emergency"}:
        return _master_reach_rows(item, place, cells, emergencies=role == "emergency", emergency_index=emergency_index)
    return []


def _master_support_rows(
    item: ItemView,
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_by_id: dict[int, str],
    *,
    planned: bool,
) -> list[dict[str, Any]]:
    indicator = "Bilateral Support" if planned else "Received support"
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        if not row_key or (col or "").strip().lower() == "total":
            continue
        if planned and number != 1:
            continue
        area, _, attribute = (col or "").partition(" ")
        _, ns_name = _named_row(row_key, ns_by_id)
        if ns_name is None and not row_key.isdigit():
            ns_name = row_key
        row = blank_master(place)
        row.update(
            {
                "Section": "Support",
                "Entity": "PNS",
                "NS": ns_name or place.get("ns"),
                "Area": spef_label(area) or "Total",
                "Attribute": attribute or "Total",
                "Indicator": indicator,
                "indicatorId": _sheet_indicator_id(item, indicator),
            }
        )
        rows.append(_put_master_amount(row, number, funding=False))
    return rows


def _master_report_funding_rows(place: dict[str, Any], cells: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        indicator = _report_funding_indicator(col)
        if indicator is None:
            continue
        lower_col = (col or "").strip().lower()
        entity, _ns = _named_row(row_key, {})
        if not (row_key or "").strip():
            if "expenditure" in lower_col or "funding" in lower_col:
                continue
            attribute = "Total"
            area = "Total"
            entity_name = "HNS"
        elif entity:
            attribute = "Funding Source"
            area = "Total"
            entity_name = entity
        else:
            attribute = "SP Breakdown"
            area = spef_label(row_key) or "Total"
            entity_name = "HNS"
        row = blank_master(place)
        row.update(
            {
                "Section": "Funding",
                "Entity": entity_name,
                "Area": area,
                "Attribute": attribute,
                "Indicator": indicator,
                "indicatorId": _SHEET_INDICATOR_IDS.get(indicator),
            }
        )
        rows.append(_put_master_amount(row, number, funding=True))
    return rows


def _master_plan_funding_rows(
    item: ItemView,
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_by_id: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    year = horizon_year(place.get("period_name"), item.label, item.id)
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        entity, ns_name = _named_row(row_key, ns_by_id or {})
        lower_col = (col or "").strip().lower()
        area = "Total" if lower_col in {"total", "row_total"} else (spef_label(col) or col or "Total")
        row = blank_master(place)
        row.update(
            {
                "Section": "Funding",
                "Entity": entity or "HNS",
                # A PNS row names that PNS so it lines up with the PNS's own T22 report.
                "NS": ns_name or place.get("ns"),
                "Area": area,
                "Attribute": "Total",
                "Indicator": "Funding Requirement",
                "EA Code": _header_ea_code(cells, col),
                "_sub": place.get("submission_id"),
                "indicatorId": _SHEET_INDICATOR_IDS["Funding Requirement"],
                "Year": year,
            }
        )
        rows.append(_put_master_amount(row, number, funding=True))
    return rows


def _master_pns_plan_funding_rows(
    place: dict[str, Any],
    cells: dict[str, Any],
    country_by_id: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """T22 rows shaped like the host plan's PNS rows: ISO3/Country are the host, NS the PNS."""
    first_year = assignment_year(place)
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        col = (col or "").strip()
        match = _T22_COLUMN.match(col)
        if match:
            code = match.group("code")
            year = int(match.group("year")) if match.group("year") else first_year
        elif col.lower() in {"total", "row_total"}:
            code, year = "fr_tot", first_year
        else:
            continue
        lower = code.lower()
        if lower == "fr_tot":
            area, indicator = "Total", "Funding Requirement"
        elif lower == "confirmedfn":
            area, indicator = "Total", "Confirmed Funding"
        else:
            area, indicator = spef_label(code) or code, "Funding Requirement"
        host = country_by_id.get(int(row_key)) if row_key.isdigit() else None
        row = blank_master(place)
        row.update(
            {
                "ISO3": (host or {}).get("iso3") or place.get("iso3"),
                "Country": (host or {}).get("name") or place.get("country"),
                "Section": "Funding",
                "Entity": "PNS",
                "Source": "PNS Data",
                "Area": area,
                "Attribute": "Total",
                "Indicator": indicator,
                "indicatorId": _SHEET_INDICATOR_IDS.get(indicator),
                "Year": year,
                "_submission_id": place.get("submission_id"),
            }
        )
        rows.append(_put_master_amount(row, number, funding=True))
    return _ensure_master_pns_plan_totals(rows)


def _ensure_master_pns_plan_totals(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Emit ``Area=Total`` when a PNS only entered SP/EF cells (no ``fr_tot``)."""
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("Indicator") != "Funding Requirement":
            continue
        key = (row.get("Round"), row.get("ISO3"), row.get("NS"), row.get("Year"))
        groups.setdefault(key, []).append(row)

    extras: list[dict[str, Any]] = []
    for members in groups.values():
        has_total = any(str(r.get("Area") or "") == "Total" for r in members)
        if has_total:
            continue
        theme_rows = [
            r
            for r in members
            if str(r.get("Area") or "") in {"SP1", "SP2", "SP3", "SP4", "SP5", "EFs"}
            or str(r.get("Area") or "").upper().startswith("EA")
        ]
        theme_sum = sum(float(r.get("ValueNum") or 0) for r in theme_rows)
        if not theme_rows or theme_sum == 0:
            continue
        template = theme_rows[0]
        row = dict(template)
        row["Area"] = "Total"
        row["Attribute"] = "Total"
        extras.append(_put_master_amount(row, theme_sum, funding=True))
    if extras:
        rows.extend(extras)
    return rows


def _master_funding_key(row: dict[str, Any]) -> tuple:
    return (
        row.get("Round"),
        row.get("ISO3"),
        row.get("NS"),
        row.get("Indicator"),
        row.get("Year"),
        row.get("Area"),
        row.get("Attribute"),
    )


def _merge_master_pns_plan_funding(
    rows: list[dict[str, Any]],
    all_places: list[dict[str, Any]],
    extra_places: list[dict[str, Any]],
    *,
    hosts: set[Any],
) -> list[dict[str, Any]]:
    """Merge each PNS's own T22 figure into the host plan's PNS row; a reporting PNS wins.

    ``PNS reported`` is ``Yes`` once that PNS submitted or approved its plan; ``ValueNum`` then
    follows ``PNS Value``, which is null when the PNS left that host blank. T22 rows for hosts
    with no Unified Plan are kept (``hosts`` is accepted for call-site compatibility).
    """
    del extra_places, hosts  # merge no longer drops T22 by host membership
    reported = {
        (p.get("round"), p.get("ns"))
        for p in all_places
        if p.get("template_id") == PNS_PLAN_TEMPLATE_ID and _pns_reported(p)
    }
    host_rows: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        if (
            row.get("Section") == "Funding"
            and row.get("Source") == "Country Data"
            and row.get("Entity") == "PNS"
            and row.get("Indicator") == "Funding Requirement"
        ):
            host_rows[_master_funding_key(row)] = row

    merged: list[dict[str, Any]] = []
    for row in rows:
        submission_id = row.pop("_submission_id", None)
        if submission_id is None:
            merged.append(row)
            continue
        if (row.get("Round"), row.get("NS")) not in reported:
            continue
        target = host_rows.get(_master_funding_key(row))
        if target is not None:
            target["PNS Value"] = row.get("PNS Value")
        else:
            merged.append(row)
    for row in host_rows.values():
        if (row.get("Round"), row.get("NS")) in reported:
            row["PNS reported"] = "Yes"
            if row.get("PNS Value") is not None:
                row["ValueNum"] = row.get("PNS Value")
            else:
                # Blank theme cells win; Total is rebuilt from PNS SP/EF when present.
                row["ValueNum"] = None
    _backfill_reported_pns_master_totals(host_rows.values())
    return merged


def _backfill_reported_pns_master_totals(rows: Iterable[dict[str, Any]]) -> None:
    """When a reported PNS left ``fr_tot`` blank, set Area=Total from SP/EF sums."""
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("PNS reported") != "Yes" or row.get("Indicator") != "Funding Requirement":
            continue
        key = (row.get("Round"), row.get("ISO3"), row.get("NS"), row.get("Year"))
        groups.setdefault(key, []).append(row)
    for members in groups.values():
        total_rows = [r for r in members if str(r.get("Area") or "") == "Total"]
        theme_sum = sum(
            float(r.get("ValueNum") or 0)
            for r in members
            if str(r.get("Area") or "") != "Total" and r.get("ValueNum") is not None
        )
        if theme_sum == 0:
            continue
        for total in total_rows:
            if total.get("ValueNum") is None and total.get("PNS Value") is None:
                total["ValueNum"] = theme_sum
                total["PNS Value"] = theme_sum
                if "Value" in total:
                    total["Value"] = theme_sum


def _master_pns_funding_rows(
    place: dict[str, Any],
    cells: dict[str, Any],
    ns_country_by_id: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        indicator = _pns_column_indicator(col)
        if indicator is None:
            continue
        host = ns_country_by_id.get(int(row_key)) if row_key.isdigit() else None
        area_token = (col or "").strip().split("_", 1)[0].split(" ", 1)[0]
        row = blank_master(place)
        row.update(
            {
                "ISO3": (host or {}).get("iso3") or place.get("iso3"),
                "Country": (host or {}).get("country") or place.get("country"),
                "Section": "Funding",
                "Entity": "PNS",
                "NS": place.get("ns"),
                "Source": "PNS Data",
                "Area": spef_label(area_token) or "Total",
                "Attribute": "Total",
                "Indicator": indicator,
                "indicatorId": _SHEET_INDICATOR_IDS.get(indicator),
            }
        )
        rows.append(_put_master_amount(row, number, funding=True))
    return rows


def _master_reach_rows(
    item: ItemView,
    place: dict[str, Any],
    cells: dict[str, Any],
    *,
    emergencies: bool,
    emergency_index: dict[tuple[int, str], int],
) -> list[dict[str, Any]]:
    default_year = horizon_year(place.get("period_name"), item.label, item.id)
    rows = []
    for row_key, col, number in _iter_matrix_numbers(cells):
        row_year = None if emergencies else _matrix_row_year(row_key)
        _entity, ns_name = (None, None) if row_year is not None else _named_row(row_key, {})
        label = row_key if not str(row_key).isdigit() else (ns_name or row_key)
        if emergencies:
            area = _emergency_attribute(emergency_index, place.get("submission_id"), label)
            ea_code = ea_code_from_text(label)
            year = default_year
        else:
            area = spef_label(col) or (col or "Total")
            ea_code = None
            # Prefer the year encoded on the matrix row (Longer term programmes: 2027×SP1).
            year = row_year if row_year is not None else default_year
        row = blank_master(place)
        row.update(
            {
                "Section": "Reach",
                "Area": area,
                "Attribute": "Total",
                "Indicator": "People to be reached",
                "indicatorId": _sheet_indicator_id(item, "People to be reached"),
                "Year": year,
                "EA Code": ea_code,
            }
        )
        rows.append(_put_master_amount(row, number, funding=False))
    return rows


def master_dynamic_rows(
    place: dict[str, Any],
    *,
    indicator: str,
    indicator_id: int | None,
    area: str | None,
    value: Any,
    disagg: Any,
    data_not_available: bool,
    not_applicable: bool,
    appeal_code: str | None,
    slot: int | None,
) -> list[dict[str, Any]]:
    total = _master_total(value, disagg, yes_no=True)
    status = availability_label(data_not_available=data_not_available, not_applicable=not_applicable)
    if total is None and status == "Applicable":
        return []
    if appeal_code or slot:
        section = f"Emergency {slot}" if slot else "Emergencies"
        section_b = appeal_code
        ea_code = appeal_code
    else:
        section = "Other indicators"
        section_b = None
        ea_code = None
    row = blank_master(place)
    row.update(
        {
            "Section": section,
            "SectionB": section_b,
            "Area": spef_label(area) or "Total",
            "Attribute": "Total",
            "Breakdown": breakdown_from_disagg(value, disagg, yes_no=True),
            "Indicator": strip_trailing_period(indicator),
            "indicatorId": indicator_id,
            "EA Code": ea_code,
            "Applicable/Data not available": status,
        }
    )
    if total is None:
        return [row]
    written = _put_master_amount(row, total, funding=False)
    if _contains_yes_no(value, disagg):
        _stamp_yes_no_value(written, total)
    return [written]


def master_comment_row(place: dict[str, Any], item: ItemView, text: str) -> dict[str, Any]:
    row = blank_master(place)
    row.update(
        {
            "Section": "Comments",
            "Area": "Total",
            "Attribute": "Total",
            "Indicator": indicator_name(item) or None,
            "indicatorId": item.bank_id,
            "Value": text,
            "UPR Value": text,
        }
    )
    return row


def submission_row(place: dict[str, Any], *, status: str, submitted_at: Any, due_date: Any) -> dict[str, Any]:
    validated = "Validated" if (status or "").lower() == AssignmentEntityStatusValue.approved.value else None
    return {
        "Round": place.get("round") or None,
        "Country": place.get("country"),
        "Region": place.get("region"),
        "NS": place.get("ns"),
        "ISO3": place.get("iso3"),
        "status": status or None,
        "fds_validated": validated,
        "submitted_at": _iso(submitted_at),
        "due_date": _iso(due_date),
        "submission_id": place.get("submission_id"),
    }


def comment_fact(place: dict[str, Any], item: ItemView, text: str) -> dict[str, Any]:
    """A comment is one fact row: Section Comments, Indicator is the question."""
    row = blank_fact(place)
    row.update(
        {
            "Section": "Comments",
            "Attribute": "Total",
            "Indicator": indicator_name(item) or "Comments",
            "Value": text,
        }
    )
    return row


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    iso = getattr(value, "isoformat", None)
    return iso() if callable(iso) else str(value)


def _is_testland(country: Any, iso3: Any) -> bool:
    if str(iso3 or "").strip().upper() == "TST":
        return True
    return str(country or "").strip().lower() == "testland"


def build_upr_data(
    *,
    template: str | None = None,
    round_code: str | None = None,
    iso3: str | None = None,
    table: str | None = None,
    scope: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Load UPR assignments and return facts and submissions."""
    template_ids = _template_ids(template)
    # PNS forms are assigned to the PNS country; matrix rows are remapped to the host.
    # Apply ``iso3`` to facts after build, not when loading those places.
    pns_only = template_ids and template_ids <= {PNS_REPORT_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID}
    place_iso3 = None if (iso3 and pns_only) else iso3
    places = _load_places(template_ids, iso3=place_iso3, round_code=round_code, scope=scope)
    # Submitted PNS plans (T22) for the same rounds, so the host plan's PNS rows can be merged
    # with what the PNS itself reported even when the request is scoped to the host submission.
    extra_places = _supplementary_pns_plan_places(places)
    all_places = places + extra_places
    ns_by_id, ns_by_country, _ns_country = _load_national_societies()
    for place in all_places:
        if not place.get("ns") and place.get("country_id"):
            place["ns"] = ns_by_country.get(place["country_id"])

    fact_places = _places_visible_in_country_data(all_places)
    aes_ids = [place["submission_id"] for place in fact_places]
    entries = _load_form_data(aes_ids)
    if scope and scope.get("item_id") is not None:
        entries = [entry for entry in entries if entry.form_item_id == int(scope["item_id"])]
    items = _load_items({entry.form_item_id for entry in entries})
    emergency_index: dict[tuple[int, str], int] = {}
    country_by_id = (
        _country_lookup()
        if any(i.template_id in (PNS_PLAN_TEMPLATE_ID, PNS_REPORT_TEMPLATE_ID) for i in items.values())
        else {}
    )
    facts: list[dict[str, Any]] = []
    by_submission = {place["submission_id"]: place for place in all_places}

    for entry in entries:
        place = by_submission.get(entry.assignment_entity_status_id)
        item = items.get(entry.form_item_id)
        if place is None or item is None:
            continue
        role = classify_item(item)
        if role == "comment":
            text = (entry.value or "").strip()
            if text:
                facts.append(comment_fact(place, item, text))
            continue
        facts.extend(
            facts_for_item(
                item,
                role,
                place,
                value=entry.value,
                disagg=entry.disagg_data,
                data_not_available=bool(entry.data_not_available),
                not_applicable=bool(entry.not_applicable),
                ns_by_id=ns_by_id,
                emergency_index=emergency_index,
                country_by_id=country_by_id,
            )
        )

    _fill_funding_ea_codes(facts, emergency_index, area_key="SP/EF")
    facts = _merge_pns_plan_funding(facts, by_submission, extra_places, hosts={p["iso3"] for p in places})
    # After merge: host Country Data PNS rows often have Longer-term only (no Total column).
    facts = _ensure_pns_plan_fact_totals(facts)

    item_scoped = bool(scope and scope.get("item_id") is not None)
    if not item_scoped:
        facts.extend(_dynamic_facts(fact_places, by_submission))
    assignment_scoped = bool(
        scope and any(scope.get(key) is not None for key in ("submission_id", "assignment_ids", "template_id", "period_name"))
    )
    if not item_scoped and not assignment_scoped and template in (None, "report"):
        facts.extend(_system_facts(round_code=round_code, iso3=iso3))

    if table:
        wanted = table.strip().lower()
        facts = [row for row in facts if str(row.get("Section") or "").strip().lower() == wanted]
    if iso3:
        code = iso3.strip().upper()
        facts = [row for row in facts if str(row.get("ISO3") or "").upper() == code]

    status_by_submission = {place["submission_id"]: place.get("status") for place in all_places}
    facts = finish_fact_rows(facts, status_by_submission=status_by_submission)

    submissions = [
        submission_row(
            place,
            status=_status_text(place.get("status")),
            submitted_at=place.get("submitted_at"),
            due_date=place.get("due_date"),
        )
        for place in places
    ]
    return {"data": facts, "submissions": submissions}


def _fill_funding_ea_codes(
    rows: list[dict[str, Any]],
    emergency_index: dict[tuple[int, str], int],
    *,
    area_key: str,
) -> None:
    """Give plan funding columns ``EA1``..``EAn`` the appeal code of the matching emergency slot.

    The emergency reach matrix numbers each appeal ``EA1``..``EAn`` in the order it is listed;
    funding column ``EAn`` belongs to the same slot. Slot numbers live only in memory
    (``emergency_index``); the form stores appeal labels / ``col_header|EA*``, not ``E1``.
    """
    code_by_slot: dict[tuple[int, int], str] = {}
    for (submission_id, label), slot in emergency_index.items():
        code = ea_code_from_text(label)
        if code:
            code_by_slot[(submission_id, slot)] = code
    for row in rows:
        sub = row.pop("_sub", None)
        if not code_by_slot or row.get("Section") != "Funding" or row.get("EA Code"):
            continue
        area = str(row.get(area_key) or "")
        if not (area.startswith("EA") and area[2:].isdigit()):
            continue
        code = code_by_slot.get((int(row.get("submission_id") or sub or 0), int(area[2:])))
        if code:
            row["EA Code"] = code


def _country_lookup() -> dict[int, dict[str, Any]]:
    return {
        int(cid): {"name": name, "iso3": code, "region": region}
        for cid, name, code, region in db.session.query(Country.id, Country.name, Country.iso3, Country.region).all()
    }


_REPORTED_STATUSES = {"submitted", "approved"}


def _pns_reported(place: dict[str, Any]) -> bool:
    """A PNS has reported once its form is submitted or approved."""
    return _status_text(place.get("status")).lower() in _REPORTED_STATUSES


def _places_visible_in_country_data(places: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop PNS plan/report assignments that are still saved or in progress.

    Host country assignments stay, whatever their status. A PNS figure is country
    data only after that PNS submits or is approved.
    """
    visible: list[dict[str, Any]] = []
    for place in places:
        if place.get("template_id") in (PNS_PLAN_TEMPLATE_ID, PNS_REPORT_TEMPLATE_ID) and not _pns_reported(place):
            continue
        visible.append(place)
    return visible


def _supplementary_pns_plan_places(places: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reported T22 places for the rounds of the loaded T24 places that are not already loaded."""
    plan_rounds = {p["round"] for p in places if p.get("template_id") == PLAN_TEMPLATE_ID and p.get("round")}
    if not plan_rounds:
        return []
    loaded = {p["submission_id"] for p in places}
    extra = _load_places({PNS_PLAN_TEMPLATE_ID}, iso3=None, round_code=",".join(sorted(plan_rounds)))
    return [p for p in extra if p["submission_id"] not in loaded and _pns_reported(p)]


def _funding_key(row: dict[str, Any]) -> tuple:
    return (
        row.get("Round"),
        row.get("ISO3"),
        row.get("NS"),
        row.get("Indicator"),
        row.get("Year"),
        row.get("Attribute"),
        row.get("SP/EF"),
    )


def _pns_host_group_key(row: Mapping[str, Any]) -> tuple:
    return (row.get("Round"), row.get("ISO3"), row.get("NS"), row.get("Year"))


def _merge_pns_plan_funding(
    facts: list[dict[str, Any]],
    by_submission: dict[int, dict[str, Any]],
    extra_places: list[dict[str, Any]],
    *,
    hosts: set[Any],
) -> list[dict[str, Any]]:
    """Fill Country/PNS Value columns; a reporting PNS wins the host-year whole.

    Same idea as ``/overall`` FDRS-vs-UR: one source owns ``Value`` / ``ValueNum`` for the
    matched cell set. Host plan (T24) Country Data keeps ``Country Value``; when that PNS has
    submitted its own plan (T22), ``PNS reported`` is ``Yes``, ``PNS Value`` holds its figure
    (null when it left the host blank), and ``Value`` follows ``PNS Value``. Theme rows the
    host listed but the PNS omitted are dropped so consumers do not mix Country and PNS
    disaggregations for the same host-year. T22 funding for hosts with no Unified Plan is kept.
    """
    del extra_places, hosts  # merge no longer drops T22 by host membership
    reported = {
        (p.get("round"), p.get("ns"))
        for p in by_submission.values()
        if p.get("template_id") == PNS_PLAN_TEMPLATE_ID and _pns_reported(p)
    }

    passthrough: list[dict[str, Any]] = []
    host_groups: dict[tuple, list[dict[str, Any]]] = {}
    pns_groups: dict[tuple, list[dict[str, Any]]] = {}

    for row in facts:
        place = by_submission.get(row.get("submission_id")) or {}
        if row.get("Section") == "Funding" and row.get("Source") == "Country Data":
            row["Country Value"] = row.get("ValueNum")

        if place.get("template_id") == PNS_PLAN_TEMPLATE_ID:
            # Keep T22 rows even when the host has no Unified Plan (e.g. Norwegian→UKR/PSE).
            # Callers that scope to one host ISO3 still filter facts after merge.
            if row.get("Section") == "Funding" and row.get("Entity") == "PNS":
                pns_groups.setdefault(_pns_host_group_key(row), []).append(row)
            else:
                passthrough.append(row)
            continue

        if (
            row.get("Section") == "Funding"
            and row.get("Source") == "Country Data"
            and row.get("Entity") == "PNS"
            and place.get("template_id") == PLAN_TEMPLATE_ID
        ):
            host_groups.setdefault(_pns_host_group_key(row), []).append(row)
            continue

        passthrough.append(row)

    merged_funding: list[dict[str, Any]] = []
    superseded: set[tuple] = set()

    for gkey, pns_members in pns_groups.items():
        host_members = host_groups.get(gkey, [])
        country_by_key = {_funding_key(r): r for r in host_members}
        round_code, _iso3, ns, _year = gkey
        is_reported = (round_code, ns) in reported

        if is_reported:
            superseded.add(gkey)
            # Host often enters SP/EF only (no Total). Keep the country roll-up on the
            # PNS Total row so Country Value / overall UPR Value is not left blank or equal to PNS.
            host_theme_total = _json_number(
                sum(
                    float(r.get("Country Value") or 0)
                    for r in host_members
                    if r.get("Attribute") in {"Longer-term", "Emergency Operations"}
                    and r.get("Country Value") is not None
                )
            )
            host_total = next(
                (
                    r
                    for r in host_members
                    if r.get("Attribute") == "Total" and not r.get("SP/EF") and r.get("Country Value") is not None
                ),
                None,
            )
            country_total = (
                host_total.get("Country Value") if host_total is not None else host_theme_total
            )
            if country_total == 0:
                country_total = None
            for row in pns_members:
                host = country_by_key.get(_funding_key(row))
                if host is not None:
                    row["Country Value"] = host.get("Country Value")
                elif (
                    row.get("Attribute") == "Total"
                    and not row.get("SP/EF")
                    and row.get("Country Value") is None
                    and country_total is not None
                ):
                    row["Country Value"] = country_total
                row["PNS reported"] = "Yes"
                if row.get("PNS Value") is None:
                    row["PNS Value"] = row.get("ValueNum")
                row["Value"] = row["ValueNum"] = row.get("PNS Value")
                row["Source"] = "PNS Data"
                merged_funding.append(row)
            continue

        # Saved or in-progress PNS figures are not country data. The host's own rows stay.

    for gkey, host_members in host_groups.items():
        if gkey in superseded:
            continue
        round_code, _iso3, ns, _year = gkey
        if (round_code, ns) in reported:
            # PNS reported but left this host blank — Country Value stays, Value clears.
            for row in host_members:
                row["PNS reported"] = "Yes"
                row["PNS Value"] = None
                row["Value"] = row["ValueNum"] = None
                merged_funding.append(row)
        else:
            merged_funding.extend(host_members)

    _backfill_reported_pns_fact_totals(merged_funding)

    for row in passthrough:
        if row.get("Section") == "Funding" and row.get("Source") == "PNS Data" and row.get("PNS Value") is None:
            place = by_submission.get(row.get("submission_id")) or {}
            if place.get("template_id") == PNS_REPORT_TEMPLATE_ID:
                row["PNS Value"] = row.get("ValueNum")
                row["PNS reported"] = "Yes" if _pns_reported(place) else None

    return passthrough + merged_funding


def _backfill_reported_pns_fact_totals(rows: Iterable[dict[str, Any]]) -> None:
    """When a reported PNS left ``fr_tot`` blank, set Total from Longer-term SP/EF sums."""
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("PNS reported") != "Yes" or not _is_plan_funding_indicator(row.get("Indicator")):
            continue
        key = (row.get("Round"), row.get("ISO3"), row.get("NS"), row.get("Year"))
        groups.setdefault(key, []).append(row)
    for members in groups.values():
        total_rows = [r for r in members if r.get("Attribute") == "Total" and not r.get("SP/EF")]
        theme_sum = sum(
            float(r.get("ValueNum") or 0)
            for r in members
            if r.get("Attribute") == "Longer-term" and r.get("SP/EF") and r.get("ValueNum") is not None
        )
        if theme_sum == 0:
            continue
        for total in total_rows:
            if total.get("ValueNum") is None and total.get("PNS Value") is None:
                total["Value"] = total["ValueNum"] = theme_sum
                total["PNS Value"] = theme_sum


def build_upr_submissions(
    *,
    template: str | None = None,
    round_code: str | None = None,
    iso3: str | None = None,
    scope: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Return country assignment statuses across all matching UPR rounds."""
    places = _load_places(_template_ids(template), iso3=iso3, round_code=round_code, scope=scope)
    _ns_by_id, ns_by_country, _ns_country = _load_national_societies()
    for place in places:
        if not place.get("ns") and place.get("country_id"):
            place["ns"] = ns_by_country.get(place["country_id"])

    rows = [
        submission_row(
            place,
            status=_status_text(place.get("status")),
            submitted_at=place.get("submitted_at"),
            due_date=place.get("due_date"),
        )
        for place in places
    ]
    rows.sort(
        key=lambda row: (
            str(row.get("Round") or ""),
            str(row.get("ISO3") or ""),
            int(row.get("submission_id") or 0),
        )
    )
    return {"data": rows}


def build_upr_master(
    *,
    template: str | None = None,
    round_code: str | None = None,
    iso3: str | None = None,
    section: str | None = None,
    scope: dict[str, Any] | None = None,
    layout: str = "long",
) -> dict[str, Any]:
    """UPR master extract.

    ``layout="long"`` (default): planning only — identity columns plus Attribute / Value,
    where Attribute already names the measure (e.g. ``HNS 2027 SP1``) for Excel pivots.

    ``layout="wide"``: planning only — one row per country and round with those measures
    as columns.

    ``layout="detail"``: UPR Data sheet rows (Section, Area, Entity, …) for any template.
    """
    excel = layout in {"long", "wide"}
    if excel:
        if template and template != "plan":
            raise ValueError(f"{layout} layout covers planning only; use layout=detail for other templates")
        template = "plan"
    template_ids = _template_ids(template)
    places = _load_places(template_ids, iso3=iso3, round_code=round_code, scope=scope)
    extra_places = _supplementary_pns_plan_places(places)
    all_places = places + extra_places
    ns_by_id, ns_by_country, ns_country_by_id = _load_national_societies()
    for place in all_places:
        if not place.get("ns") and place.get("country_id"):
            place["ns"] = ns_by_country.get(place["country_id"])

    fact_places = _places_visible_in_country_data(all_places)
    aes_ids = [place["submission_id"] for place in fact_places]
    entries = _load_form_data(aes_ids)
    if scope and scope.get("item_id") is not None:
        entries = [entry for entry in entries if entry.form_item_id == int(scope["item_id"])]
    items = _load_items({entry.form_item_id for entry in entries})
    emergency_index: dict[tuple[int, str], int] = {}
    country_by_id = _country_lookup() if any(i.template_id == PNS_PLAN_TEMPLATE_ID for i in items.values()) else {}
    rows: list[dict[str, Any]] = []
    by_submission = {place["submission_id"]: place for place in all_places}

    for entry in entries:
        place = by_submission.get(entry.assignment_entity_status_id)
        item = items.get(entry.form_item_id)
        if place is None or item is None:
            continue
        role = classify_item(item)
        if role == "comment":
            text = (entry.value or "").strip()
            if text:
                rows.append(master_comment_row(place, item, text))
            continue
        rows.extend(
            master_rows_for_item(
                item,
                role,
                place,
                value=entry.value,
                disagg=entry.disagg_data,
                data_not_available=bool(entry.data_not_available),
                not_applicable=bool(entry.not_applicable),
                ns_by_id=ns_by_id,
                ns_country_by_id=ns_country_by_id,
                emergency_index=emergency_index,
                country_by_id=country_by_id,
            )
        )

    _fill_funding_ea_codes(rows, emergency_index, area_key="Area")
    rows = _merge_master_pns_plan_funding(rows, all_places, extra_places, hosts={p["iso3"] for p in places})
    rows.extend(_dynamic_facts(fact_places, by_submission, master=True))
    if section and not excel:
        wanted = section.strip().lower()
        rows = [row for row in rows if str(row.get("Section") or "").strip().lower() == wanted]
    if iso3:
        code = iso3.strip().upper()
        rows = [row for row in rows if str(row.get("ISO3") or "").upper() == code]
    rows = finish_master_rows(rows, status_by_submission={})
    if excel:
        from plugins.upr.extracts.master_wide import build_master_context, melt_master_long, pivot_master_wide

        # Only countries with a country plan assignment get a row. A PNS's own plan rows
        # (ISO3 = the PNS's home country, e.g. Austria) are kept only as PNS attributes of
        # the host countries they name.
        hosts = {p["iso3"] for p in places if p.get("iso3")}
        rows = [row for row in rows if row.get("ISO3") in hosts]
        region_by_iso = {p["iso3"]: p.get("region") for p in places if p.get("iso3")}
        context = build_master_context({str(p.get("round") or "") for p in places if p.get("round")})
        if layout == "wide":
            columns, out_rows = pivot_master_wide(rows, region_by_iso=region_by_iso, context=context)
        else:
            columns, out_rows = melt_master_long(rows, region_by_iso=region_by_iso, context=context)
        return {"data": out_rows, "columns": columns}
    return {"data": rows, "columns": list(MASTER_COLUMNS)}


def _template_ids(template: str | None) -> set[int]:
    if not template:
        return set(TEMPLATE_IDS)
    kind = template.strip().lower()
    return {template_id for template_id, name in TEMPLATE_KIND.items() if name == kind}


def _status_text(status: Any) -> str:
    value = getattr(status, "value", status)
    return "" if value is None else str(value)


def parse_round_codes(value: str | None) -> tuple[str, ...]:
    """Unique uppercase round codes from a comma-separated filter, sorted for a stable cache key."""
    if not value:
        return ()
    codes = {part.strip().upper() for part in str(value).split(",") if part.strip()}
    return tuple(sorted(codes))


def _load_places(
    template_ids: set[int],
    *,
    iso3: str | None,
    round_code: str | None,
    scope: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Load assignment places. *scope* mirrors ``/api/v1/data`` filters where they apply.

    Keys: ``template_id``, ``assignment_ids`` (AssignedForm ids), ``submission_id``
    (AssignmentEntityStatus id), ``country_id``, ``iso2``, ``period_name``.
    """
    scope = scope or {}
    if scope.get("template_id") is not None:
        template_ids = {tid for tid in template_ids if tid == int(scope["template_id"])}
    if not template_ids:
        return []
    rows = (
        db.session.query(
            AssignmentEntityStatus.id,
            AssignmentEntityStatus.assigned_form_id,
            AssignmentEntityStatus.entity_type,
            AssignmentEntityStatus.entity_id,
            AssignmentEntityStatus.status,
            AssignmentEntityStatus.submitted_at,
            AssignmentEntityStatus.due_date,
            AssignedForm.template_id,
            AssignedForm.period_name,
            Country.id,
            Country.name,
            Country.iso3,
            Country.iso2,
            Country.region,
        )
        .join(AssignedForm, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
        .outerjoin(
            Country,
            and_(
                AssignmentEntityStatus.entity_type == "country",
                Country.id == AssignmentEntityStatus.entity_id,
            ),
        )
        .filter(AssignedForm.template_id.in_(template_ids))
        .filter(AssignmentEntityStatus.entity_type == "country")
    )
    if scope.get("assignment_ids"):
        rows = rows.filter(AssignmentEntityStatus.assigned_form_id.in_(list(scope["assignment_ids"])))
    if scope.get("submission_id") is not None:
        rows = rows.filter(AssignmentEntityStatus.id == int(scope["submission_id"]))
    if scope.get("country_id") is not None:
        rows = rows.filter(AssignmentEntityStatus.entity_id == int(scope["country_id"]))
    if scope.get("iso2"):
        rows = rows.filter(Country.iso2 == str(scope["iso2"]).upper())
    if scope.get("period_name"):
        rows = rows.filter(AssignedForm.period_name == scope["period_name"])
    rows = rows.all()
    wanted_rounds = set(parse_round_codes(round_code))
    wanted_iso = (iso3 or "").strip().upper()
    places = []
    for row in rows:
        country_name = row[10]
        country_iso3 = row[11]
        if _is_testland(country_name, country_iso3):
            continue
        if wanted_iso and str(country_iso3 or "").upper() != wanted_iso:
            continue
        template_id = int(row[7])
        kind = "plan" if template_id in (PLAN_TEMPLATE_ID, PNS_PLAN_TEMPLATE_ID) else "report"
        code = period_to_round(row[8], kind)
        if wanted_rounds and code.upper() not in wanted_rounds:
            continue
        feed = TEMPLATE_KIND.get(template_id, "report")
        places.append(
            {
                "submission_id": row[0],
                "assigned_form_id": row[1],
                "template_id": template_id,
                "status": row[4],
                "submitted_at": row[5],
                "due_date": row[6],
                "period_name": row[8],
                "country_id": row[9],
                "country": country_name,
                "iso3": country_iso3,
                "iso2": row[12],
                "region": row[13],
                "round": code,
                "template": feed,
                "source": "PNS Data" if feed == "pns" else "Country Data",
                "ns": None,
            }
        )
    return places


def _load_national_societies() -> tuple[dict[int, str], dict[int, str], dict[int, dict[str, Any]]]:
    rows = (
        db.session.query(
            NationalSociety.id,
            NationalSociety.country_id,
            NationalSociety.name,
            Country.iso3,
            Country.name,
        )
        .outerjoin(Country, NationalSociety.country_id == Country.id)
        .filter(NationalSociety.is_active.is_(True))
        .order_by(NationalSociety.display_order.asc().nullslast(), NationalSociety.id.asc())
        .all()
    )
    by_id: dict[int, str] = {}
    by_country: dict[int, str] = {}
    country_by_ns: dict[int, dict[str, Any]] = {}
    for ns_id, country_id, name, iso3, country_name in rows:
        by_id[int(ns_id)] = name
        if country_id is not None:
            by_country.setdefault(int(country_id), name)
        country_by_ns[int(ns_id)] = {"iso3": iso3, "country": country_name, "ns": name}
    return by_id, by_country, country_by_ns


def _chunks(ids: list[int] | set[int]) -> Iterator[list[int]]:
    ordered = list(ids)
    for start in range(0, len(ordered), _ID_CHUNK):
        yield ordered[start : start + _ID_CHUNK]


def _load_form_data(aes_ids: list[int]) -> list[_Entry]:
    if not aes_ids:
        return []
    found: list[_Entry] = []
    columns = (
        FormData.assignment_entity_status_id,
        FormData.form_item_id,
        FormData.value,
        FormData.disagg_data,
        FormData.data_not_available,
        FormData.not_applicable,
    )
    for chunk in _chunks(aes_ids):
        for row in db.session.query(*columns).filter(FormData.assignment_entity_status_id.in_(chunk)).all():
            found.append(_Entry(*row))
    return found


def _stored_data_type(item: FormItem, bank: Any) -> str | None:
    """Field data type, including legacy ``item_type='indicator'`` rows and the bank type."""
    data_type = data_type_of(item.item_type, item.type)
    if data_type:
        return data_type
    for raw in (
        getattr(bank, "type", None) if bank is not None else None,
        item.type,
        item.item_type,
    ):
        mapped = bank_type_to_item_type(raw)
        if mapped:
            return mapped
    return None


def _load_items(item_ids: set[int]) -> dict[int, ItemView]:
    if not item_ids:
        return {}
    views: dict[int, ItemView] = {}
    for chunk in _chunks(item_ids):
        items = (
            FormItem.query.options(joinedload(FormItem.form_section), joinedload(FormItem.indicator_bank))
            .filter(FormItem.id.in_(chunk))
            .all()
        )
        for item in items:
            bank = item.indicator_bank
            section = item.form_section
            views[item.id] = ItemView(
                id=item.id,
                template_id=int(item.template_id or 0),
                item_type=item.item_type or "",
                label=item.label or "",
                section_name=(section.name if section else "") or "",
                bank_id=item.indicator_bank_id,
                bank_name=(bank.name if bank else None),
                bank_area=(bank.area if bank else None),
                data_type=_stored_data_type(item, bank),
            )
    return views


def _dynamic_facts(
    places: list[dict[str, Any]],
    by_submission: dict[int, dict[str, Any]],
    *,
    master: bool = False,
    tag_bank_id: bool = False,
) -> list[dict[str, Any]]:
    report_ids = [place["submission_id"] for place in places if place.get("template") == "report"]
    if not report_ids:
        return []
    contexts, contexts_by_slot = _load_contexts(report_ids)
    appeal_codes = _load_repeat_appeal_codes(report_ids)
    section_ids: set[int] = set()
    raw_rows = []
    for chunk in _chunks(report_ids):
        raw_rows.extend(
            db.session.query(
                DynamicIndicatorData.assignment_entity_status_id,
                DynamicIndicatorData.section_id,
                DynamicIndicatorData.repeat_instance_number,
                DynamicIndicatorData.value,
                DynamicIndicatorData.disagg_data,
                DynamicIndicatorData.data_not_available,
                DynamicIndicatorData.not_applicable,
                IndicatorBank.name,
                IndicatorBank.area,
                DynamicIndicatorData.indicator_bank_id,
            )
            .join(IndicatorBank, DynamicIndicatorData.indicator_bank_id == IndicatorBank.id)
            .filter(DynamicIndicatorData.assignment_entity_status_id.in_(chunk))
            .all()
        )
        for row in raw_rows:
            section_ids.add(int(row[1]))
    section_names = _section_names(section_ids)
    facts = []
    for row in raw_rows:
        place = by_submission.get(row[0])
        if place is None:
            continue
        appeal, slot = resolve_emergency_appeal(
            contexts,
            contexts_by_slot,
            appeal_codes,
            aes_id=int(row[0]),
            section_id=int(row[1]),
            instance_number=row[2],
        )
        if master:
            facts.extend(
                master_dynamic_rows(
                    place,
                    indicator=row[7] or "",
                    indicator_id=int(row[9]) if row[9] is not None else None,
                    area=row[8],
                    value=row[3],
                    disagg=row[4],
                    data_not_available=bool(row[5]),
                    not_applicable=bool(row[6]),
                    appeal_code=appeal,
                    slot=slot,
                )
            )
            continue
        built = dynamic_facts(
            place,
            indicator=row[7] or "",
            area=row[8],
            value=row[3],
            disagg=row[4],
            data_not_available=bool(row[5]),
            not_applicable=bool(row[6]),
            section_name=section_names.get(int(row[1])),
            appeal_code=appeal,
            slot=slot,
        )
        if tag_bank_id and row[9] is not None:
            for fact in built:
                fact["_indicator_id"] = int(row[9])
                # Only country-level "Other indicators" can match FDRS. Emergency rows belong to one appeal.
                if fact.get("Section") == "Other indicators":
                    fact["_bank_id"] = int(row[9])
        facts.extend(built)
    return facts


def _load_contexts(
    aes_ids: list[int],
) -> tuple[dict[tuple[int, int], dict[str, Any]], dict[tuple[int, int], str]]:
    found: dict[tuple[int, int], dict[str, Any]] = {}
    by_slot: dict[tuple[int, int], str] = {}
    for chunk in _chunks(aes_ids):
        rows = (
            db.session.query(
                DynamicSectionContext.assignment_entity_status_id,
                DynamicSectionContext.section_id,
                DynamicSectionContext.slot,
                DynamicSectionContext.context_key,
                DynamicSectionContext.provider_id,
            )
            .filter(DynamicSectionContext.assignment_entity_status_id.in_(chunk))
            .filter(DynamicSectionContext.status == "active")
            .all()
        )
        for aes_id, section_id, slot, context_key, provider_id in rows:
            key = (int(aes_id), int(section_id))
            current = found.get(key)
            if current and current.get("provider") == "emergency_operations" and provider_id != "emergency_operations":
                continue
            code = appeal_code_from_text(context_key)
            found[key] = {"slot": slot, "code": code or context_key, "provider": provider_id}
            if code and slot is not None:
                by_slot[(int(aes_id), int(slot))] = code
    return found, by_slot


def _load_repeat_appeal_codes(aes_ids: list[int]) -> dict[tuple[int, int], str]:
    """Appeal code stored on the emergency repeat instance, keyed by slot."""
    found: dict[tuple[int, int], str] = {}
    if not aes_ids:
        return found
    for chunk in _chunks(aes_ids):
        rows = (
            db.session.query(
                RepeatGroupInstance.assignment_entity_status_id,
                RepeatGroupInstance.instance_number,
                RepeatGroupInstance.instance_label,
                RepeatGroupData.value,
                RepeatGroupData.disagg_data,
            )
            .outerjoin(RepeatGroupData, RepeatGroupData.repeat_instance_id == RepeatGroupInstance.id)
            .filter(RepeatGroupInstance.assignment_entity_status_id.in_(chunk))
            .filter(RepeatGroupInstance.is_hidden.is_(False))
            .all()
        )
        for aes_id, number, label, value, disagg in rows:
            key = (int(aes_id), int(number))
            from_field = appeal_code_from_payload(value, disagg)
            if from_field:
                found[key] = from_field
                continue
            if key not in found:
                from_label = appeal_code_from_text(label)
                if from_label:
                    found[key] = from_label
    return found


def _section_names(section_ids: set[int]) -> dict[int, str]:
    if not section_ids:
        return {}
    names: dict[int, str] = {}
    for chunk in _chunks(section_ids):
        for section_id, name in db.session.query(FormSection.id, FormSection.name).filter(FormSection.id.in_(chunk)):
            names[int(section_id)] = name or ""
    return names


def _system_facts(*, round_code: str | None, iso3: str | None) -> list[dict[str, Any]]:
    wanted = list(parse_round_codes(round_code)) or None
    seen_paths: set[str] = set()
    facts: list[dict[str, Any]] = []
    iso3s: set[str] = set()
    payloads = []
    for _round, (_slug, path) in _IFRC_ACTUALS_SNAPSHOTS.items():
        key = str(path)
        if key in seen_paths or not path.is_file():
            continue
        seen_paths.add(key)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
            by_iso2 = payload.get("by_iso2") if isinstance(payload.get("by_iso2"), dict) else {}
            for rec in by_iso2.values():
                if isinstance(rec, dict) and rec.get("iso3"):
                    iso3s.add(str(rec["iso3"]).strip().upper())
    regions = _regions_for_iso3(iso3s)
    for payload in payloads:
        facts.extend(system_facts_from_snapshot(payload, regions_by_iso3=regions, rounds=wanted))
    if iso3:
        code = iso3.strip().upper()
        facts = [row for row in facts if str(row.get("ISO3") or "").upper() == code]
    return facts


def _regions_for_iso3(iso3s: set[str]) -> dict[str, str]:
    if not iso3s:
        return {}
    rows = db.session.query(Country.iso3, Country.region).filter(Country.iso3.in_(list(iso3s))).all()
    return {str(code).upper(): region for code, region in rows if code}
