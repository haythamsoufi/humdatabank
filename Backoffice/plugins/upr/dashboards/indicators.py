"""Indicator-row classification and emergency-appeal assembly."""

from __future__ import annotations

import base64
import binascii
from typing import Any

from app.models.form_items import FormItem
from app.models.forms import FormData
from app.models.forms import DynamicIndicatorData, RepeatGroupInstance
from plugins.upr.dashboards.catalog import OTHER_INDICATORS_SECTION_NAME, OVERALL_ACTION_SECTION_NEEDLE
from plugins.upr.dashboards.formatters import (
    format_count,
    format_percent,
    format_thousands,
    strip_trailing_period,
    to_number,
)
from plugins.upr.dashboards.loaders import _load_dynamic_indicator_rows
from plugins.upr.dashboards.matrix import _area_from_item, _bank_area, _scalar_number
from plugins.upr.dashboards.i18n import localized_form_item_label, localized_indicator_label, t

_PERCENT_TYPES = frozenset({"percentage", "percent", "pct"})
_YESNO_TYPES = frozenset({"yesno", "yes/no", "boolean"})

def _section_is_overall_action(section) -> bool:
    """True when section (or an ancestor) is the T33 Overall Action Indicators block."""
    current = section
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        name = (getattr(current, "name", None) or "").strip().lower()
        if OVERALL_ACTION_SECTION_NEEDLE in name:
            return True
        current = getattr(current, "parent_section", None)
    return False


def _section_is_other_indicators(section) -> bool:
    name = (getattr(section, "name", None) or "").strip().lower()
    stype = (getattr(section, "section_type", None) or "").strip().lower()
    return name == OTHER_INDICATORS_SECTION_NAME and stype == "dynamic_indicators"


def _indicator_visual_row(
    area: str,
    label: str,
    meas: str,
    entry,
    *,
    bars_only: bool,
    round_thousands: bool = False,
) -> dict[str, Any] | None:
    label = strip_trailing_period(label)
    if meas in _YESNO_TYPES:
        if bars_only:
            return None
        flag = _yes_no(entry)
        if flag is None:
            return None
        return {
            "code": area,
            "label": label,
            "value": 1.0 if flag else 0.0,
            "display": t("Yes") if flag else t("No"),
            "kind": "yesno",
        }
    if meas in _PERCENT_TYPES:
        number = _scalar_number(entry)
        if number is None:
            return None
        return {
            "code": area,
            "label": label,
            "value": number,
            "display": format_percent(number),
            "kind": "percent",
        }
    number = _scalar_number(entry)
    if not number:
        return None
    return {
        "code": area,
        "label": label,
        "value": number,
        "display": format_thousands(number) if round_thousands else format_count(number),
        "kind": "number",
    }


def _report_indicator_rows(
    items: list[FormItem],
    by_item: dict[int, FormData],
    areas: tuple[str, ...],
    *,
    bars_only: bool,
    aes_id: int | None = None,
) -> list[dict[str, Any]]:
    """Overall Action core indicators plus Other Indicators dynamics (not Key Data / Funding / EA)."""
    rows: list[dict[str, Any]] = []
    for item in items:
        if not _section_is_overall_action(getattr(item, "form_section", None)):
            continue
        bank = getattr(item, "indicator_bank", None)
        if not bank:
            continue
        area = _area_from_item(item)
        if area not in areas:
            continue
        meas = (getattr(bank, "type", None) or "").strip().lower()
        label = localized_form_item_label(item, fallback=localized_indicator_label(bank))
        row = _indicator_visual_row(
            area,
            label,
            meas,
            by_item.get(item.id),
            bars_only=bars_only,
            round_thousands=True,
        )
        if row:
            rows.append(row)
    if aes_id:
        for dyn in _load_dynamic_indicator_rows(aes_id):
            if dyn.repeat_instance_number:
                continue
            if not _section_is_other_indicators(getattr(dyn, "section", None)):
                continue
            bank = getattr(dyn, "indicator_bank", None)
            if not bank:
                continue
            area = _bank_area(bank)
            if area not in areas:
                continue
            meas = (getattr(bank, "type", None) or "").strip().lower()
            label = (dyn.custom_label or localized_indicator_label(bank) or "").strip()
            row = _indicator_visual_row(
                area, label, meas, dyn, bars_only=bars_only, round_thousands=True
            )
            if row:
                rows.append(row)
    rows.sort(key=lambda row: (areas.index(row["code"]) if row["code"] in areas else 99, -(row.get("value") or 0)))
    return rows


def _yes_no(entry) -> bool | None:
    if entry is None:
        return None
    if getattr(entry, "data_not_available", False) or getattr(entry, "not_applicable", False):
        return None
    getter = getattr(entry, "get_display_value", None)
    raw = getter() if callable(getter) else getattr(entry, "value", None)
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in {"yes", "true", "1", "y"}:
        return True
    if text in {"no", "false", "0", "n"}:
        return False
    number = to_number(raw)
    if number is None:
        return None
    return bool(number)


_OTHER_APPEAL_SENTINELS = frozenset({"__other__", "other (please specify)...", "other"})


def _instance_data_entries(inst) -> list[Any]:
    entries = getattr(inst, "data_entries", None)
    if entries is None:
        return []
    if hasattr(entries, "all"):
        try:
            return list(entries.all())
        except Exception:
            return []
    if isinstance(entries, (list, tuple)):
        return list(entries)
    return []


def _is_other_appeal_text(text: str) -> bool:
    return (text or "").strip().lower() in _OTHER_APPEAL_SENTINELS


def _appeal_text_from_entry(entry) -> str:
    item = getattr(entry, "form_item", None)
    lookup = str(getattr(item, "lookup_list_id", "") or "") if item is not None else ""
    is_eo = lookup == "emergency_operations" or getattr(entry, "disagg_type", None) == "emergency_operation"
    if not is_eo:
        return ""
    texts: list[str] = []
    display = _decode_waf_b64_label(str(getattr(entry, "value", None) or ""))
    if display and not _is_other_appeal_text(display):
        texts.append(display)
    meta = getattr(entry, "disagg_data", None)
    if isinstance(meta, dict):
        name = _decode_waf_b64_label(str(meta.get("name") or ""))
        code = str(meta.get("code") or "").strip()
        if _is_other_appeal_text(name):
            name = ""
        if name and code:
            texts.append(f"{name} ({code})")
        elif name:
            texts.append(name)
        elif code:
            texts.append(code)
    for text in texts:
        _name, code = _split_appeal_label(text)
        if code:
            return text
    return texts[0] if texts else ""


def _appeal_label_from_instance(inst) -> str:
    """Prefer the stored emergency-operations choice (Other text + MDR code)."""
    candidates: list[str] = []
    for entry in _instance_data_entries(inst):
        text = _appeal_text_from_entry(entry)
        if text and not _is_other_appeal_text(text):
            candidates.append(text)
    label = _decode_waf_b64_label(inst.instance_label or "")
    if label and not _is_other_appeal_text(label):
        candidates.append(label)
    for text in candidates:
        _name, code = _split_appeal_label(text)
        if code:
            return text
    return candidates[0] if candidates else label


def _report_emergencies(aes_id: int, items: list[FormItem]) -> list[dict[str, Any]]:
    repeat_sections = [
        item.form_section
        for item in items
        if item.form_section and item.form_section.section_type == "repeat"
        and "emergency" in (item.form_section.name or "").lower()
    ]
    if not repeat_sections:
        return []
    section_ids = {sec.id for sec in repeat_sections if sec}
    parent_ids = {sec.id for sec in repeat_sections if sec and not sec.parent_section_id}
    target_ids = parent_ids or section_ids
    instances = (
        RepeatGroupInstance.query.filter(
            RepeatGroupInstance.assignment_entity_status_id == aes_id,
            RepeatGroupInstance.section_id.in_(target_ids),
            RepeatGroupInstance.is_hidden.is_(False),
        )
        .order_by(RepeatGroupInstance.instance_number)
        .all()
    )
    dyn_rows = _load_dynamic_indicator_rows(aes_id)
    by_slot: dict[int, list[DynamicIndicatorData]] = {}
    for row in dyn_rows:
        if row.repeat_instance_number:
            by_slot.setdefault(int(row.repeat_instance_number), []).append(row)

    emergencies = []
    for inst in instances:
        slot = int(inst.instance_number)
        label = _appeal_label_from_instance(inst)
        name, code = _split_appeal_label(label)
        people = None
        indicators = []
        for dyn in by_slot.get(slot, []):
            bank = dyn.indicator_bank
            unit = (getattr(bank, "unit", None) or "").strip().lower() if bank else ""
            label_text = dyn.custom_label or localized_indicator_label(bank)
            meas = (getattr(bank, "type", None) or "").strip().lower() if bank else ""
            area = _bank_area(bank) or ""
            row = _indicator_visual_row(area, label_text, meas, dyn, bars_only=False)
            if not row:
                continue
            indicators.append(row)
            if row.get("kind") != "number":
                continue
            number = row.get("value")
            if people is None and "people" in unit and number is not None:
                people = number
            elif people is None and "people reached" in (label_text or "").lower() and number is not None:
                people = number
        if not name and not code and people is None and not indicators:
            continue
        emergencies.append(
            {
                "slot": slot,
                "name": name or label or t(f"Emergency {slot}"),
                "code": code,
                "people_reached": people,
                "people_display": format_count(people) if people is not None else "",
                "indicators": indicators[:40],
            }
        )
    return emergencies


def _decode_waf_b64_label(label: str) -> str:
    """Unwrap ``b64:`` WAF-safe labels stored on repeat instances.

    Free-text appeal names are base64-wrapped on submit (see
    question-text-waf-encode.js). Older saves stored the wrapped value on
    ``instance_label`` instead of the decoded name.
    """
    text = (label or "").strip()
    if not text.startswith("b64:"):
        return text
    try:
        return base64.b64decode(text[4:]).decode("utf-8").strip() or text
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return text


def _split_appeal_label(label: str) -> tuple[str, str]:
    text = _decode_waf_b64_label(label)
    if text.endswith(")") and "(" in text:
        name, _, rest = text.rpartition("(")
        return name.strip(), rest.rstrip(")").strip()
    return text, ""


