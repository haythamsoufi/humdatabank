#!/usr/bin/env python3
"""Offline report of model foreign keys: ON DELETE policy and missing supporting indexes (DB-3 / DB-4 / DB-6).

No database connection (imports ``app.models`` and reads ``db.metadata``). Use the safe env
(SECRET_KEY, FLASK_CONFIG=testing, unreachable DATABASE_URL).

    python scripts/dev/report_model_fk_policy.py --unindexed       # FK columns not covered by an index prefix
    python scripts/dev/report_model_fk_policy.py --to user          # every FK to user.id with ondelete + nullability
    python scripts/dev/report_model_fk_policy.py --no-ondelete      # FKs without an ON DELETE action
"""
from __future__ import annotations

import argparse
import importlib
import os
import pkgutil
import sys
from pathlib import Path

BACKOFFICE_ROOT = Path(__file__).resolve().parents[2]


def load_metadata():
    os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-prod")
    os.environ.setdefault("FLASK_CONFIG", "testing")
    os.environ.setdefault("DATABASE_URL", "postgresql://nobody:nobody@127.0.0.1:1/unreachable_test")
    sys.path.insert(0, str(BACKOFFICE_ROOT))
    import app.models  # noqa: F401

    for mod in pkgutil.iter_modules(app.models.__path__):
        importlib.import_module(f"app.models.{mod.name}")
    from app.extensions import db

    return db.metadata


def covered_leading_columns(table) -> set[str]:
    """Columns that lead some index / unique constraint / primary key."""
    cols: set[str] = set()
    for pk_col in list(table.primary_key.columns)[:1]:
        cols.add(pk_col.name)
    for ix in table.indexes:
        first = list(ix.columns)[:1]
        if first:
            cols.add(first[0].name)
    for con in table.constraints:
        if con.__class__.__name__ == "UniqueConstraint":
            first = list(con.columns)[:1]
            if first:
                cols.add(first[0].name)
    for col in table.columns:
        if col.unique or col.index:
            cols.add(col.name)
    return cols


def iter_fks(metadata):
    for table in metadata.tables.values():
        covered = covered_leading_columns(table)
        for fk in table.foreign_keys:
            col = fk.parent
            yield table, col, fk, col.name in covered


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--unindexed", action="store_true")
    ap.add_argument("--no-ondelete", action="store_true")
    ap.add_argument("--to", default=None, help="only FKs whose target table is this name")
    args = ap.parse_args(argv)
    md = load_metadata()
    rows = []
    for table, col, fk, covered in iter_fks(md):
        target = fk.column.table.name
        if args.to and target != args.to:
            continue
        if args.unindexed and covered:
            continue
        if args.no_ondelete and fk.ondelete:
            continue
        rows.append((table.name, col.name, target, fk.ondelete or "-", "NULL" if col.nullable else "NOT NULL", "idx" if covered else "NO-IDX"))
    for r in sorted(rows):
        print(" | ".join(r))
    print(f"-- {len(rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
