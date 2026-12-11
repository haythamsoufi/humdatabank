"""Create the disability follow-up questions the FDRS sync writes answers into.

FDRS stores two logical KPIs next to many people-reached indicators:

- ``<base KPI>_ddd``: does the National Society capture data disaggregated by disability?
- ``<base KPI>_wgq``: is that data in line with the Washington Group questions?

``ensure_disability_subquestions`` makes sure every indicator that has them on the
FDRS template carries two yes/no sub-items (order ``parent + 0.1``, ``+ 0.2``). The
Washington Group question gets a relevance rule: it only shows once the disability
question is answered yes. Items are keyed by ``fdrs_sync_constants.fdrs_disability_item_stable_key``
so the sync finds them again in every database and template version.

The legacy "Allow disability questions" box on the parent would ask the same thing
twice, so it is switched off on parents that now have the sub-items.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

from plugins.fdrs.disability_questions import (
    FDRS_DISABILITY_ENTRY_STYLES,
    FDRS_DISABILITY_KIND_DDD,
    FDRS_DISABILITY_KIND_WGQ,
    FDRS_DISABILITY_KINDS,
    FDRS_DISABILITY_LABELS,
    disability_relevance_condition,
    fdrs_disability_item_stable_key,
    fdrs_disability_kpi_code,
)

logger = logging.getLogger(__name__)

# Template versions that can still be edited or are live. Archived versions are history.
_LIVE_VERSION_STATUSES = ("published", "draft")


def _subquestion_config(base_kpi: str, kind: str, parent_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    parent_cfg = parent_config if isinstance(parent_config, dict) else {}
    return {
        "is_required": False,
        "layout_column_width": 12,
        "layout_break_after": False,
        "exclude_from_completion_rate": True,
        "privacy": parent_cfg.get("privacy") or "ifrc_network",
        "entry_style": FDRS_DISABILITY_ENTRY_STYLES[kind],
        "fdrs_kpi_code": fdrs_disability_kpi_code(base_kpi, kind),
        "fdrs_disability_kind": kind,
    }


def _free_orders(parent_order: float, taken: Set[float], count: int, after: Optional[float] = None) -> Optional[List[float]]:
    """Next ``count`` free sub-item orders under ``parent_order`` (``None`` when there is no room).

    Sub-items share the parent's integer part (``5.1``, ``5.2``, ...). Nothing is placed
    when the next free slot would reach the following main item.
    """
    base = float(parent_order or 0)
    cursor = max(base, float(after)) if after is not None else base
    out: List[float] = []
    for _ in range(count):
        cursor = round(cursor + 0.1, 1)
        while cursor in taken:
            cursor = round(cursor + 0.1, 1)
        if int(cursor) != int(base):
            return None
        out.append(cursor)
        taken.add(cursor)
    return out


def ensure_disability_subquestions(
    *,
    template_id: int = 21,
    base_kpis: Iterable[str],
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Create missing ``_ddd`` / ``_wgq`` sub-items under the indicators for ``base_kpis``.

    Runs on the published and draft version of the template. Returns a stats dict and
    never raises for a missing indicator. Nothing is written when ``dry_run``.
    """
    from sqlalchemy import or_

    from app.extensions import db
    from app.models.form_items import FormItem
    from app.models.forms import FormTemplateVersion
    from app.models.indicator_bank import IndicatorBank

    bases = sorted({(b or "").strip() for b in (base_kpis or ()) if (b or "").strip()})
    stats: Dict[str, Any] = {
        "base_kpis": len(bases),
        "parents_found": 0,
        "created": 0,
        "existing": 0,
        "archived_skipped": 0,
        "no_room": [],
        "parents_legacy_flag_cleared": 0,
        "missing_parents": [],
        "dry_run": bool(dry_run),
    }
    if not bases:
        return stats

    parents = (
        db.session.query(FormItem, IndicatorBank.fdrs_kpi_code)
        .join(IndicatorBank, IndicatorBank.id == FormItem.indicator_bank_id)
        .join(FormTemplateVersion, FormTemplateVersion.id == FormItem.version_id)
        .filter(
            FormItem.template_id == int(template_id),
            FormItem.archived.is_(False),
            IndicatorBank.archived.is_(False),
            IndicatorBank.fdrs_kpi_code.in_(bases),
            or_(*[FormTemplateVersion.status == s for s in _LIVE_VERSION_STATUSES]),
        )
        .order_by(FormItem.version_id, FormItem.order, FormItem.id)
        .all()
    )

    found_bases: Set[str] = set()
    seen: Set[tuple] = set()
    taken_by_section: Dict[int, Set[float]] = {}
    changed = False

    for parent, kpi_raw in parents:
        base_kpi = (kpi_raw or "").strip()
        if not base_kpi or (parent.version_id, base_kpi) in seen:
            continue
        seen.add((parent.version_id, base_kpi))
        found_bases.add(base_kpi)
        stats["parents_found"] += 1

        keys = {kind: fdrs_disability_item_stable_key(base_kpi, kind) for kind in FDRS_DISABILITY_KINDS}
        existing = {
            item.stable_key: item
            for item in FormItem.query.filter(
                FormItem.version_id == parent.version_id,
                FormItem.stable_key.in_(list(keys.values())),
            ).all()
        }
        taken = taken_by_section.get(parent.section_id)
        if taken is None:
            taken = {
                round(float(order), 1)
                for (order,) in db.session.query(FormItem.order).filter(FormItem.section_id == parent.section_id)
                if order is not None
            }
            taken_by_section[parent.section_id] = taken

        items: Dict[str, Any] = {kind: existing.get(keys[kind]) for kind in FDRS_DISABILITY_KINDS}
        for kind, item in items.items():
            if item is None:
                continue
            stats["existing"] += 1
            if item.archived:
                stats["archived_skipped"] += 1
                continue
            wanted_style = FDRS_DISABILITY_ENTRY_STYLES[kind]
            cfg = dict(item.config or {}) if isinstance(item.config, dict) else {}
            if cfg.get("entry_style") != wanted_style:
                cfg["entry_style"] = wanted_style
                if not dry_run:
                    item.config = cfg
                    changed = True

        missing = [kind for kind in FDRS_DISABILITY_KINDS if items[kind] is None]
        if missing:
            ddd_item = items[FDRS_DISABILITY_KIND_DDD]
            orders = _free_orders(
                parent.order,
                taken,
                len(missing),
                after=ddd_item.order if ddd_item is not None else None,
            )
            if orders is None:
                stats["no_room"].append({"base_kpi": base_kpi, "version_id": parent.version_id})
                logger.warning(
                    "FDRS disability sub-questions: no free sub-item order under %s (item %s, version %s)",
                    base_kpi,
                    parent.id,
                    parent.version_id,
                )
                continue
            for kind, order in zip(missing, orders):
                stats["created"] += 1
                if dry_run:
                    continue
                item = FormItem(
                    section_id=parent.section_id,
                    version_id=parent.version_id,
                    template_id=parent.template_id,
                    item_type="yesno",
                    type="yesno",
                    stable_key=keys[kind],
                    label=FDRS_DISABILITY_LABELS[kind],
                    order=order,
                    archived=False,
                    config=_subquestion_config(base_kpi, kind, parent.config),
                )
                db.session.add(item)
                db.session.flush()
                items[kind] = item
                changed = True

        if dry_run:
            continue

        ddd_item = items[FDRS_DISABILITY_KIND_DDD]
        wgq_item = items[FDRS_DISABILITY_KIND_WGQ]
        if ddd_item is not None and wgq_item is not None and not wgq_item.archived:
            wanted = disability_relevance_condition(ddd_item.id)
            if (wgq_item.relevance_condition or "").strip() != wanted:
                wgq_item.relevance_condition = wanted
                changed = True

        if ddd_item is not None and not ddd_item.archived and parent.allow_disability_questions:
            # New dict so the JSON column registers the change.
            parent_config = dict(parent.config or {})
            parent_config["allow_disability_questions"] = False
            parent.config = parent_config
            stats["parents_legacy_flag_cleared"] += 1
            changed = True

    stats["missing_parents"] = [b for b in bases if b not in found_bases]
    if stats["missing_parents"]:
        logger.info(
            "FDRS disability sub-questions: no template item for %d base KPI(s): %s",
            len(stats["missing_parents"]),
            stats["missing_parents"][:10],
        )

    if changed:
        db.session.commit()
    return stats
