#!/usr/bin/env python3
"""Static Alembic graph check: exactly one head, one root, no duplicate/dangling revisions (OPS-4).

Needs no database and no third-party packages: it parses ``migrations/versions/*.py`` with
``ast`` and reads the ``revision`` / ``down_revision`` module assignments. The authoritative
runtime check (``flask db heads`` + ``flask db upgrade`` on pgvector Postgres) is the
``migrations`` job in ``.github/workflows/backoffice-ci.yml``.

Usage (from Backoffice/):
    python scripts/ci/check_alembic_single_head.py [--versions-dir migrations/versions]

Exit codes: 0 ok, 1 graph problem, 2 usage/parse error.
"""
from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass, field
from pathlib import Path

BACKOFFICE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VERSIONS_DIR = BACKOFFICE_ROOT / "migrations" / "versions"


@dataclass
class Graph:
    revisions: dict[str, Path] = field(default_factory=dict)
    parents: dict[str, tuple[str, ...]] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)

    @property
    def heads(self) -> list[str]:
        referenced = {p for parents in self.parents.values() for p in parents}
        return sorted(r for r in self.revisions if r not in referenced)

    @property
    def roots(self) -> list[str]:
        return sorted(r for r, parents in self.parents.items() if not parents)

    @property
    def dangling(self) -> list[tuple[str, str]]:
        return sorted(
            (rev, parent)
            for rev, parents in self.parents.items()
            for parent in parents
            if parent not in self.revisions
        )


def _literal(node: ast.AST):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


def _as_tuple(value) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(str(v) for v in value if v)
    return ()


def parse_migration(path: Path) -> tuple[str | None, tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    revision: str | None = None
    down: tuple[str, ...] = ()
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target, value = node.target.id, node.value
        if target == "revision":
            lit = _literal(value)
            revision = str(lit) if lit else None
        elif target == "down_revision":
            down = _as_tuple(_literal(value))
    return revision, down


def build_graph(versions_dir: Path) -> Graph:
    graph = Graph()
    for path in sorted(versions_dir.glob("*.py")):
        if path.name.startswith("__"):
            continue
        revision, down = parse_migration(path)
        if not revision:
            raise ValueError(f"{path.name}: no literal `revision = '...'` found")
        if revision in graph.revisions:
            graph.duplicates.append(revision)
        graph.revisions[revision] = path
        graph.parents[revision] = down
    return graph


def problems(graph: Graph) -> list[str]:
    found: list[str] = []
    if not graph.revisions:
        found.append("no migrations found")
        return found
    if len(graph.heads) != 1:
        found.append(
            f"expected exactly 1 Alembic head, found {len(graph.heads)}: "
            + ", ".join(f"{h} ({graph.revisions[h].name})" for h in graph.heads)
            + " - merge them with `flask db merge heads`"
        )
    if len(graph.roots) != 1:
        found.append(f"expected exactly 1 root revision, found {len(graph.roots)}: {', '.join(graph.roots)}")
    for dup in graph.duplicates:
        found.append(f"duplicate revision id {dup}")
    for rev, parent in graph.dangling:
        found.append(f"{rev} has down_revision {parent} which does not exist")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--versions-dir", type=Path, default=DEFAULT_VERSIONS_DIR)
    args = parser.parse_args(argv)
    if not args.versions_dir.is_dir():
        print(f"versions dir not found: {args.versions_dir}", file=sys.stderr)
        return 2
    try:
        graph = build_graph(args.versions_dir)
    except (ValueError, SyntaxError) as exc:
        print(f"could not parse migrations: {exc}", file=sys.stderr)
        return 2
    issues = problems(graph)
    if issues:
        for issue in issues:
            print(f"::error title=Alembic graph::{issue}")
        return 1
    print(f"OK: {len(graph.revisions)} migrations, single head {graph.heads[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
