"""Check (and repair) the FDRS form items the sync writes network-support rows into.

The sync keys every network-support matrix cell as ``"<NationalSociety.name>_<column>"``
(see ``build_network_support_matrix_rows``). Those rows only render on the entry form
when the matrix draws its rows from the ``national_society`` system list and shows its
``name`` column. A matrix built by hand against a custom lookup list can point at a list
that is missing (the entry form then gets a 404 from
``/api/forms/lookup-lists/<id>/options`` and shows raw keys), or at a column the sync
never writes.

``ensure_network_support_matrix_config`` finds that drift on the "support given" and
"support received" items and, unless ``dry_run``, points them at ``national_society`` /
``name`` and clears row filters (a leftover Americas filter would hide societies the
sync still writes).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

NATIONAL_SOCIETY_LIST_ID = "national_society"
NATIONAL_SOCIETY_DISPLAY_COLUMN = "name"
_LIST_ROW_MODES = ("list_library", "hybrid")


def _as_filter_list(value: Any) -> List[Any]:
    """Normalise stored filters (JSON list, dumped string, or empty) to a list."""
    if value in (None, "", [], {}):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return [value] if value.strip() else []
    if isinstance(value, list):
        return [row for row in value if row not in (None, "", {})]
    return [value]


def plan_network_support_matrix_fix(
    *,
    lookup_list_id: Any,
    list_display_column: Any,
    matrix_config: Optional[Dict[str, Any]],
    lookup_list_exists: Optional[bool] = None,
    list_filters_json: Any = None,
) -> Dict[str, Any]:
    """Pure check of one matrix item. Returns the problems found and whether to fix.

    ``lookup_list_exists`` is only meaningful for a numeric ``lookup_list_id``
    (``None`` when it was not looked up).
    """
    mc = matrix_config if isinstance(matrix_config, dict) else {}
    # The item columns and the copy inside matrix_config can drift apart; the entry form
    # reads the config copy, the admin API reads the columns. Check both.
    list_ids = {str(v).strip() for v in (lookup_list_id, mc.get("lookup_list_id")) if v not in (None, "")}
    display_cols = {
        str(v).strip() for v in (list_display_column, mc.get("list_display_column")) if v not in (None, "")
    }

    problems: List[str] = []
    row_mode = mc.get("row_mode")
    if row_mode not in _LIST_ROW_MODES:
        problems.append(f"row_mode is {row_mode!r}, expected 'list_library'")

    wrong_ids = sorted(list_ids - {NATIONAL_SOCIETY_LIST_ID})
    if not list_ids:
        problems.append("no lookup list is set")
    elif wrong_ids:
        detail = ""
        if lookup_list_exists is False:
            detail = " (that list does not exist, so the entry form gets a 404)"
        problems.append(f"lookup list is {', '.join(wrong_ids)!r}, expected 'national_society'{detail}")
    if display_cols - {NATIONAL_SOCIETY_DISPLAY_COLUMN} or not display_cols:
        problems.append(
            f"display column is {', '.join(sorted(display_cols)) or 'unset'!r}, "
            f"expected {NATIONAL_SOCIETY_DISPLAY_COLUMN!r}"
        )

    filters = _as_filter_list(mc.get("list_filters")) or _as_filter_list(list_filters_json)
    if filters:
        problems.append(
            "list_filters limit which societies can be picked (the sync writes every society): "
            f"{filters!r}"
        )

    return {"problems": problems, "warnings": [], "needs_fix": bool(problems)}


def _items_to_check(db, FormItem, template_id: int, item_id: int) -> List[Any]:
    """The item plus its copies in other template versions (same stable_key)."""
    item = FormItem.query.filter_by(id=int(item_id), template_id=int(template_id)).first()
    if item is None:
        return []
    items = [item]
    if item.stable_key:
        items = (
            FormItem.query.filter_by(template_id=int(template_id), stable_key=item.stable_key)
            .order_by(FormItem.version_id)
            .all()
        )
    return items


def ensure_network_support_matrix_config(
    *,
    template_id: int = 21,
    items: Optional[Sequence[Tuple[int, str]]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Make the network-support matrices read every national society.

    ``items`` is ``[(item_id, label)]``; it defaults to the FDRS "support given" and
    "support received" items. Returns a stats dict; never raises for a missing item.
    """
    from app.extensions import db
    from app.models import FormItem, LookupList

    if items is None:
        from fdrs_sync_constants import (
            FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID,
            FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID,
        )

        items = (
            (FDRS_NETWORK_SUPPORT_GIVEN_ITEM_ID, "network_support_given"),
            (FDRS_NETWORK_SUPPORT_RECEIVED_ITEM_ID, "network_support_received"),
        )

    stats: Dict[str, Any] = {
        "checked": 0,
        "fixed": 0,
        "missing_items": [],
        "findings": [],
        "dry_run": bool(dry_run),
    }

    changed = False
    for item_id, tag in items:
        found = _items_to_check(db, FormItem, template_id, item_id)
        if not found:
            stats["missing_items"].append(int(item_id))
            logger.warning(
                "FDRS template check: item %s (%s) not found in template %s", item_id, tag, template_id
            )
            continue
        for item in found:
            stats["checked"] += 1
            config = dict(item.config) if isinstance(item.config, dict) else {}
            matrix_config = dict(config.get("matrix_config") or {})

            current_id = item.lookup_list_id or matrix_config.get("lookup_list_id")
            exists: Optional[bool] = None
            if current_id not in (None, "") and str(current_id).isdigit():
                exists = db.session.get(LookupList, int(current_id)) is not None

            plan = plan_network_support_matrix_fix(
                lookup_list_id=item.lookup_list_id,
                list_display_column=item.list_display_column,
                matrix_config=matrix_config,
                lookup_list_exists=exists,
                list_filters_json=item.list_filters_json,
            )
            if not plan["needs_fix"]:
                continue

            finding = {
                "item_id": item.id,
                "version_id": item.version_id,
                "tag": tag,
                "problems": plan["problems"],
                "warnings": plan["warnings"],
                "fixed": False,
            }
            for warning in plan["warnings"]:
                logger.warning("FDRS template check: item %s (%s): %s", item.id, tag, warning)

            if plan["needs_fix"]:
                logger.warning(
                    "FDRS template check: item %s (%s, version %s): %s%s",
                    item.id,
                    tag,
                    item.version_id,
                    "; ".join(plan["problems"]),
                    " [dry run, not changed]" if dry_run else " [fixing]",
                )
                if not dry_run:
                    if matrix_config.get("row_mode") not in _LIST_ROW_MODES:
                        matrix_config["row_mode"] = "list_library"
                    matrix_config["lookup_list_id"] = NATIONAL_SOCIETY_LIST_ID
                    matrix_config["list_display_column"] = NATIONAL_SOCIETY_DISPLAY_COLUMN
                    matrix_config["list_filters"] = []
                    config["matrix_config"] = matrix_config
                    item.config = config  # new dict so the JSON column registers the change
                    item.lookup_list_id = NATIONAL_SOCIETY_LIST_ID
                    item.list_display_column = NATIONAL_SOCIETY_DISPLAY_COLUMN
                    item.list_filters_json = None
                    finding["fixed"] = True
                    stats["fixed"] += 1
                    changed = True
            stats["findings"].append(finding)

    if changed:
        db.session.commit()
    return stats
