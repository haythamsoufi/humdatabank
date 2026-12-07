#!/usr/bin/env python
"""Read-only audit before rewriting form_item.item_type to data types.

Run from Backoffice/:

    python scripts/ops/audit_item_types.py
    python scripts/ops/audit_item_types.py --json

Exit code is 1 when a row would abort migration ``data_type_form_items``
(an indicator/question item whose ``type`` is empty or not a known data type).
Other findings are advisory.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_BACKOFFICE_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKOFFICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKOFFICE_ROOT))

from sqlalchemy import text

from app import create_app
from app.extensions import db
from app.models.item_types import MIGRATABLE_TYPE_VALUES


def _rows(sql, params=None):
    result = db.session.execute(text(sql), params or {})
    columns = list(result.keys())
    return [dict(zip(columns, row)) for row in result.fetchall()]


def _sql_list(values) -> str:
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)


def audit_item_types() -> dict:
    known_sql = _sql_list(sorted(MIGRATABLE_TYPE_VALUES))
    distribution = _rows(
        """
        SELECT item_type, type, count(*) AS rows
        FROM form_item
        GROUP BY item_type, type
        ORDER BY item_type, rows DESC
        """
    )
    unknown = _rows(
        f"""
        SELECT id, item_type, type, indicator_bank_id
        FROM form_item
        WHERE item_type IN ('indicator', 'question')
          AND (
                type IS NULL
                OR btrim(type) = ''
                OR lower(btrim(type)) NOT IN ({known_sql})
              )
        ORDER BY id
        LIMIT 100
        """
    )
    legacy_indicators_without_bank = _rows(
        """
        SELECT count(*) AS rows
        FROM form_item
        WHERE item_type = 'indicator' AND indicator_bank_id IS NULL
        """
    )
    bank_type_mismatch = _rows(
        """
        SELECT fi.id, fi.item_type, fi.type AS item_data_type, b.type AS bank_type, fi.indicator_bank_id
        FROM form_item fi
        JOIN indicator_bank b ON b.id = fi.indicator_bank_id
        WHERE lower(btrim(coalesce(fi.type, fi.item_type, ''))) <> ''
          AND lower(btrim(b.type)) <> ''
          AND lower(btrim(coalesce(fi.type, ''))) NOT IN (
                lower(btrim(b.type)),
                CASE lower(btrim(b.type))
                    WHEN 'integer' THEN 'number'
                    WHEN 'boolean' THEN 'yesno'
                    ELSE lower(btrim(b.type))
                END
              )
          AND fi.item_type NOT IN ('matrix', 'document_field', 'image')
          AND fi.item_type NOT LIKE 'plugin_%'
        ORDER BY fi.id
        LIMIT 100
        """
    )
    disagg_outside_indicator_widget = _rows(
        """
        SELECT id, item_type, type, indicator_bank_id,
               config->>'allowed_disaggregation_options' AS disaggregation
        FROM form_item
        WHERE coalesce(config->>'allowed_disaggregation_options', '') LIKE '%sex%'
          AND NOT (
                item_type = 'indicator'
                OR (
                    indicator_bank_id IS NOT NULL
                    AND item_type IN ('number', 'percentage', 'yesno', 'date', 'datetime', 'text', 'textarea')
                )
              )
        ORDER BY id
        LIMIT 100
        """
    )
    blocking = len(unknown)
    return {
        "distribution": distribution,
        "unknown_or_empty_legacy_type": unknown,
        "legacy_indicators_without_bank": int(legacy_indicators_without_bank[0]["rows"]),
        "bank_type_mismatch": bank_type_mismatch,
        "disaggregation_outside_indicator_widget": disagg_outside_indicator_widget,
        "has_blocking_issues": blocking > 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="Print findings as JSON")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        findings = audit_item_types()

    if args.json:
        print(json.dumps(findings, indent=2, default=str))
    else:
        print("Item type distribution:")
        for row in findings["distribution"]:
            print(f"  {row['item_type']!s:24} type={row['type']!s:16} rows={row['rows']}")
        print(
            "Legacy indicator/question rows with unknown or empty type "
            f"(BLOCKING): {len(findings['unknown_or_empty_legacy_type'])}"
        )
        for row in findings["unknown_or_empty_legacy_type"]:
            print(f"  - {row}")
        print(
            "Legacy indicators without a standard-indicator link (advisory): "
            f"{findings['legacy_indicators_without_bank']}"
        )
        print(
            "Linked items whose data type does not match the bank type (advisory): "
            f"{len(findings['bank_type_mismatch'])}"
        )
        for row in findings["bank_type_mismatch"]:
            print(f"  - {row}")
        print(
            "Disaggregation configured outside the indicator widget (advisory): "
            f"{len(findings['disaggregation_outside_indicator_widget'])}"
        )
        for row in findings["disaggregation_outside_indicator_widget"]:
            print(f"  - {row}")
        print("RESULT:", "BLOCKING ISSUES FOUND" if findings["has_blocking_issues"] else "OK")
    return 1 if findings["has_blocking_issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
