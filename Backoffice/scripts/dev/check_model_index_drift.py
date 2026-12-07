#!/usr/bin/env python3
"""Offline drift report: indexes created by Alembic migrations vs. indexes declared in models (DB-2).

No database connection is made. Migrations are parsed statically (``ast``): ``op.create_index`` /
``batch_op.create_index`` / ``op.drop_index``, ``sa.Index(...)`` and ``index=True`` inside
``op.create_table``, and ``CREATE [UNIQUE] INDEX ... name ON table (cols)`` / ``DROP INDEX name`` inside
string literals passed to ``op.execute`` (f-strings: constant parts only). Migrations are replayed in
chain order so an index that a later migration drops is not reported.

The model side imports ``app.models`` and reads ``db.metadata`` (SQLAlchemy never connects on import).

Usage (from Backoffice/, with the safe env: SECRET_KEY, FLASK_CONFIG=testing, unreachable DATABASE_URL):
    python scripts/dev/check_model_index_drift.py            # report
    python scripts/dev/check_model_index_drift.py --strict   # exit 1 when a non-allow-listed gap exists

Output sections:
  * MIGRATION-ONLY  - index exists after replaying migrations, but no model declares that name.
  * MODEL-ONLY      - model declares it, no migration creates it (``create_all`` / bootstrap only).
  * DIFFERENT       - same name, different column list.
Allow-list (intentionally migration-only / false positives) lives in ``ALLOW_MIGRATION_ONLY`` below, with a reason.
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from pathlib import Path

BACKOFFICE_ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = BACKOFFICE_ROOT / "migrations" / "versions"

# name -> reason. Keep this list short and justified.
ALLOW_MIGRATION_ONLY: dict[str, str] = {}

_CREATE_RE = re.compile(
    r"CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"\"?(?P<name>[A-Za-z0-9_]+)\"?\s+ON\s+(?:ONLY\s+)?\"?(?P<table>[A-Za-z0-9_.]+)\"?"
    r"\s*(?:USING\s+(?P<using>\w+)\s*)?\((?P<cols>[^;]*?)\)(?:\s+WITH\s*\([^)]*\))?(?P<tail>[^;]*)",
    re.I | re.S,
)
_DROP_RE = re.compile(r"DROP\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+EXISTS\s+)?\"?(?P<name>[A-Za-z0-9_]+)\"?", re.I)


def _lit(node):
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def _str_of(node) -> str | None:
    """String value of a Constant or the constant parts of an f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            parts.append(v.value if isinstance(v, ast.Constant) else "{}")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _str_of(node.left), _str_of(node.right)
        if a is not None and b is not None:
            return a + b
    return None


def _cols(node) -> tuple[str, ...] | None:
    val = _lit(node)
    if isinstance(val, (list, tuple)) and all(isinstance(v, str) for v in val):
        return tuple(val)
    return None


def _norm_cols(raw: str) -> tuple[str, ...]:
    out = []
    for part in raw.split(","):
        part = part.strip().strip('"')
        part = re.sub(r"\s+(ASC|DESC)$", "", part, flags=re.I)
        part = re.sub(r"\s+\w+_ops$", "", part)
        out.append(part.strip('"'))
    return tuple(out)


def _chain_order(versions_dir: Path):
    revs: dict[str, tuple[Path, tuple[str, ...]]] = {}
    for path in sorted(versions_dir.glob("*.py")):
        if path.name.startswith("__"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rev, down = None, ()
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == "revision":
                    rev = _lit(node.value)
                elif node.targets[0].id == "down_revision":
                    d = _lit(node.value)
                    down = (d,) if isinstance(d, str) else tuple(d or ())
        if rev:
            revs[rev] = (path, down)
    ordered, seen = [], set()

    def visit(r):
        if r in seen or r not in revs:
            return
        seen.add(r)
        for p in revs[r][1]:
            visit(p)
        ordered.append(r)

    for r in sorted(revs):
        visit(r)
    return [(r, revs[r][0]) for r in ordered]


def _upgrade_nodes(tree: ast.Module):
    """Yield call/expr nodes inside ``upgrade`` and helper functions it uses (all non-downgrade functions)."""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name != "downgrade":
            yield from ast.walk(node)


def migration_indexes(versions_dir: Path = VERSIONS_DIR):
    """Replay migrations; return {name: (table, cols, unique, source_file)}."""
    state: dict[str, tuple[str, tuple[str, ...] | None, bool, str]] = {}
    for _rev, path in _chain_order(versions_dir):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in _upgrade_nodes(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                fn = node.func.attr
                if fn == "create_index" and node.args:
                    name = _lit(node.args[0])
                    table = _lit(node.args[1]) if len(node.args) > 1 else None
                    cols = _cols(node.args[2]) if len(node.args) > 2 else None
                    unique = any(k.arg == "unique" and _lit(k.value) is True for k in node.keywords)
                    for k in node.keywords:
                        if k.arg == "table_name":
                            table = _lit(k.value)
                        if k.arg == "columns":
                            cols = _cols(k.value)
                    if isinstance(name, str):
                        state[name] = (table if isinstance(table, str) else "?", cols, unique, path.name)
                elif fn == "drop_index" and node.args:
                    name = _lit(node.args[0])
                    if isinstance(name, str):
                        state.pop(name, None)
                elif fn == "create_table" and node.args:
                    table = _lit(node.args[0])
                    if not isinstance(table, str):
                        continue
                    for arg in node.args[1:]:
                        if isinstance(arg, ast.Call):
                            f = arg.func
                            fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                            if fname == "Index" and arg.args:
                                iname = _lit(arg.args[0])
                                icols = tuple(c for c in (_lit(a) for a in arg.args[1:]) if isinstance(c, str))
                                uq = any(k.arg == "unique" and _lit(k.value) is True for k in arg.keywords)
                                if isinstance(iname, str):
                                    state[iname] = (table, icols, uq, path.name)
                            elif fname == "Column" and arg.args:
                                cname = _lit(arg.args[0])
                                if any(k.arg == "index" and _lit(k.value) is True for k in arg.keywords) and isinstance(cname, str):
                                    uq = any(k.arg == "unique" and _lit(k.value) is True for k in arg.keywords)
                                    state[f"ix_{table}_{cname}"] = (table, (cname,), uq, path.name)
                elif fn == "execute" and node.args:
                    sql = _str_of(node.args[0])
                    if sql:
                        for m in _DROP_RE.finditer(sql):
                            state.pop(m.group("name"), None)
                        for m in _CREATE_RE.finditer(sql):
                            name = m.group("name")
                            if name == "{}":
                                continue
                            state[name] = (
                                m.group("table"),
                                _norm_cols(m.group("cols")),
                                bool(m.group("unique")),
                                path.name,
                            )
    return state


def model_indexes():
    os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-prod")
    os.environ.setdefault("FLASK_CONFIG", "testing")
    os.environ.setdefault("DATABASE_URL", "postgresql://nobody:nobody@127.0.0.1:1/unreachable_test")
    sys.path.insert(0, str(BACKOFFICE_ROOT))
    import app.models  # noqa: F401  (registers all tables)
    from app.extensions import db

    out: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    for table in db.metadata.tables.values():
        for ix in table.indexes:
            cols = tuple(getattr(c, "name", None) or str(c) for c in ix.expressions)
            out[ix.name] = (table.name, cols, bool(ix.unique))
    return out, set(db.metadata.tables)


def compare():
    mig = migration_indexes()
    mod, model_tables = model_indexes()
    migration_only = {
        n: v for n, v in mig.items() if n not in mod and v[0] in model_tables and n not in ALLOW_MIGRATION_ONLY
    }
    no_model_table = {n: v for n, v in mig.items() if v[0] not in model_tables}
    model_only = {n: v for n, v in mod.items() if n not in mig}
    different = {
        n: (mig[n], mod[n])
        for n in mig
        if n in mod and mig[n][1] is not None and tuple(mig[n][1]) != tuple(mod[n][1])
    }
    return migration_only, model_only, different, no_model_table


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--strict", action="store_true", help="exit 1 when MIGRATION-ONLY or DIFFERENT entries exist")
    ap.add_argument("--show-model-only", action="store_true")
    args = ap.parse_args(argv)
    migration_only, model_only, different, no_model_table = compare()

    print(f"MIGRATION-ONLY ({len(migration_only)}): index created by a migration, not declared on a model table")
    for n, (t, c, u, f) in sorted(migration_only.items(), key=lambda kv: (kv[1][0], kv[0])):
        print(f"  {t}.{n} cols={c} unique={u}  [{f}]")
    print(f"\nDIFFERENT COLUMNS ({len(different)})")
    for n, (a, b) in sorted(different.items()):
        print(f"  {n}: migration={a[1]} model={b[1]}")
    print(f"\nMIGRATION INDEXES ON TABLES WITHOUT A MODEL ({len(no_model_table)}) - informational (dropped/legacy/plugin tables)")
    print(f"MODEL-ONLY ({len(model_only)}) - informational{'' if args.show_model_only else ' (use --show-model-only to list)'}")
    if args.show_model_only:
        for n, (t, c, u) in sorted(model_only.items(), key=lambda kv: (kv[1][0], kv[0])):
            print(f"  {t}.{n} cols={c} unique={u}")
    return 1 if args.strict and (migration_only or different) else 0


if __name__ == "__main__":
    sys.exit(main())
