"""Unit tests for the static Alembic single-head checker (no database)."""
from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci import check_alembic_single_head as chk

pytestmark = pytest.mark.unit

BACKOFFICE_ROOT = Path(__file__).resolve().parents[3]


def _write(dir_: Path, name: str, revision: str, down) -> None:
    (dir_ / f"{name}.py").write_text(
        f'"""m"""\nrevision = {revision!r}\ndown_revision = {down!r}\nbranch_labels = None\n',
        encoding="utf-8",
    )


def test_linear_chain_has_single_head(tmp_path):
    _write(tmp_path, "a", "a1", None)
    _write(tmp_path, "b", "b2", "a1")
    _write(tmp_path, "c", "c3", "b2")
    graph = chk.build_graph(tmp_path)
    assert graph.heads == ["c3"] and graph.roots == ["a1"]
    assert chk.problems(graph) == []


def test_two_heads_are_reported(tmp_path):
    _write(tmp_path, "a", "a1", None)
    _write(tmp_path, "b", "b2", "a1")
    _write(tmp_path, "c", "c3", "a1")
    problems = chk.problems(chk.build_graph(tmp_path))
    assert any("exactly 1 Alembic head" in p for p in problems)


def test_merge_revision_with_tuple_parents_closes_the_fork(tmp_path):
    _write(tmp_path, "a", "a1", None)
    _write(tmp_path, "b", "b2", "a1")
    _write(tmp_path, "c", "c3", "a1")
    _write(tmp_path, "m", "m4", ("b2", "c3"))
    assert chk.problems(chk.build_graph(tmp_path)) == []


def test_dangling_down_revision_is_reported(tmp_path):
    _write(tmp_path, "a", "a1", None)
    _write(tmp_path, "b", "b2", "missing")
    problems = chk.problems(chk.build_graph(tmp_path))
    assert any("does not exist" in p for p in problems)


def test_duplicate_revision_ids_are_reported(tmp_path):
    _write(tmp_path, "a", "a1", None)
    _write(tmp_path, "a_copy", "a1", None)
    assert any("duplicate revision id" in p for p in chk.problems(chk.build_graph(tmp_path)))


def test_main_exit_codes(tmp_path, capsys):
    _write(tmp_path, "a", "a1", None)
    assert chk.main(["--versions-dir", str(tmp_path)]) == 0
    _write(tmp_path, "b", "b2", None)
    assert chk.main(["--versions-dir", str(tmp_path)]) == 1
    assert chk.main(["--versions-dir", str(tmp_path / "nope")]) == 2


def test_repository_migrations_have_a_single_head():
    """Guards the real tree: a second head must be merged before it can land."""
    assert chk.main([]) == 0
