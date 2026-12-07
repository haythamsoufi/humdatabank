"""Every job_type passed to AIJob, BackgroundJob or create_import_job is registered."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.services.platform.background_jobs.registry import ensure_core_job_types, is_registered

pytestmark = [pytest.mark.unit]

_BACKOFFICE = Path(__file__).resolve().parents[3]
_CALLS = {"AIJob", "BackgroundJob", "create_import_job"}
_SKIP = {"migrations", "tests", ".venv", "venv", "__pycache__"}


def _assigned_strings(tree: ast.AST) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            found[target.id] = node.value.value
    return found


def _job_type_literals() -> set[str]:
    literals: set[str] = set()
    for path in _BACKOFFICE.rglob("*.py"):
        if any(part in _SKIP for part in path.parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        names = _assigned_strings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name not in _CALLS:
                continue
            for keyword in node.keywords:
                if keyword.arg != "job_type":
                    continue
                value = keyword.value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    literals.add(value.value)
                elif isinstance(value, ast.Name) and value.id in names:
                    literals.add(names[value.id])
    return literals


def test_every_constructed_job_type_is_registered(app):
    ensure_core_job_types()
    for plugin in app.plugin_manager.plugins.values():
        for spec in plugin.get_background_job_types() or []:
            from app.services.platform.background_jobs.registry import register_job_type

            register_job_type(spec, replace=True)
    missing = sorted(job_type for job_type in _job_type_literals() if not is_registered(job_type))
    assert missing == []
