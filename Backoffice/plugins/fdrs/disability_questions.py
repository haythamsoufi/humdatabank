"""Disability follow-up questions on the FDRS template (``_ddd`` / ``_wgq`` KPIs).

FDRS stores two logical KPIs next to many people-reached indicators:

- ``<base KPI>_ddd``: does the National Society capture data disaggregated by disability?
- ``<base KPI>_wgq``: is that data in line with the Washington Group questions?

The sync creates them as yes/no sub-items under the indicator whose ``fdrs_kpi_code``
is the base KPI. The Washington Group question is only relevant when the disability
question is answered yes. This module holds the identifiers shared by the sync scripts and the
data-quality methodology. It imports nothing from the sync scripts so it is
safe to load from plugin code.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Iterable, Optional

# uuid5 so every database (and every template version) gets the same stable_key.
FDRS_DISABILITY_KEY_NAMESPACE = uuid.UUID("5d0b7c3e-2a94-4f61-8e1d-9c6a3b7f4e20")
FDRS_DISABILITY_KIND_DDD = "ddd"
FDRS_DISABILITY_KIND_WGQ = "wgq"
FDRS_DISABILITY_KINDS = (FDRS_DISABILITY_KIND_DDD, FDRS_DISABILITY_KIND_WGQ)
# ``FormItem.config["entry_style"]`` values. Core forwards them as ``data-entry-style``;
# ``plugins/fdrs/static`` tucks the items into the parent indicator. Do not branch on these names in ``app/``.
FDRS_DISABILITY_ENTRY_STYLE = "disability_followup"
FDRS_WASHINGTON_GROUP_ENTRY_STYLE = "washington_group_followup"
FDRS_DISABILITY_ENTRY_STYLES = {
    FDRS_DISABILITY_KIND_DDD: FDRS_DISABILITY_ENTRY_STYLE,
    FDRS_DISABILITY_KIND_WGQ: FDRS_WASHINGTON_GROUP_ENTRY_STYLE,
}
FDRS_DISABILITY_LABELS = {
    FDRS_DISABILITY_KIND_DDD: (
        "Is your National Society capturing disaggregated data based on disability "
        "for this indicator, i.e. the number of persons with disabilities?"
    ),
    FDRS_DISABILITY_KIND_WGQ: (
        "If answered yes, is your disability disaggregated data in accordance to "
        "the Washington Group questions?"
    ),
}


def fdrs_disability_kpi_code(base_kpi: str, kind: str) -> str:
    """FDRS KPI code of one follow-up question, e.g. ``KPI_PeopleVol_ddd``."""
    return f"{(base_kpi or '').strip()}_{kind}"


def fdrs_disability_item_stable_key(base_kpi: str, kind: str) -> str:
    """Form item stable_key for the follow-up question of one base KPI."""
    return str(uuid.uuid5(FDRS_DISABILITY_KEY_NAMESPACE, f"fdrs-disability:{base_kpi}:{kind}"))


def fdrs_disability_stable_keys(base_kpis: Optional[Iterable[str]]) -> frozenset:
    """Every follow-up stable_key for the given base KPIs."""
    return frozenset(
        fdrs_disability_item_stable_key(base, kind)
        for base in (base_kpis or ())
        for kind in FDRS_DISABILITY_KINDS
    )


def disability_item_ids(form_item_rows: Optional[Iterable[Dict[str, Any]]], base_kpis: Optional[Iterable[str]]) -> dict:
    """Map ``base KPI -> {"ddd": item_id, "wgq": item_id}`` using stable_key on the loaded rows.

    A base KPI only appears when the disability question exists. The Washington
    Group key is omitted when that question is missing.
    """
    by_key = {}
    for row in form_item_rows or []:
        key = str((row or {}).get("stable_key") or "").strip()
        item_id = (row or {}).get("item_id")
        if key and item_id is not None:
            by_key[key] = int(item_id)
    out = {}
    for base in base_kpis or ():
        ddd_id = by_key.get(fdrs_disability_item_stable_key(base, FDRS_DISABILITY_KIND_DDD))
        if ddd_id is None:
            continue
        entry = {FDRS_DISABILITY_KIND_DDD: ddd_id}
        wgq_id = by_key.get(fdrs_disability_item_stable_key(base, FDRS_DISABILITY_KIND_WGQ))
        if wgq_id is not None:
            entry[FDRS_DISABILITY_KIND_WGQ] = wgq_id
        out[base] = entry
    return out


def disability_relevance_condition(disability_item_id: int) -> str:
    """Relevance rule: show only when the disability question is answered yes."""
    return json.dumps(
        {
            "logic": "AND",
            "conditions": [
                {"item_id": str(int(disability_item_id)), "condition_type": "is_yes", "value": ""}
            ],
        }
    )
