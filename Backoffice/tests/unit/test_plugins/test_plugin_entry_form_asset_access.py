"""A plugin's entry-form scripts must load for every user who can open the form.

``get_entry_form_assets`` hands core URLs that the browser fetches while a focal point
fills in an assignment. If the plugin serves those files behind a permission such as a
Data Explorer or admin permission, a focal point gets a 403: the form loads without the
plugin's script or stylesheet and the failure is silent.

So the static routes of any plugin that contributes entry-form assets are login-only.
Keep admin-only data behind its own endpoint, never behind the static route.
"""
import ast
import re
from pathlib import Path

import pytest

PLUGINS_DIR = Path(__file__).resolve().parents[3] / "plugins"

_ROUTE_DECORATOR = re.compile(r"\.(route|get)\(")
_STATIC_PATH = re.compile(r"/static/")
_RESTRICTIVE_GUARD = re.compile(
    r"(permission_required|system_manager_required|admin_required|require_api_key|"
    r"plugin_admin_route_wrapper|plugin_route_wrapper|admin_permission_required)"
)


def _plugins_with_entry_form_assets() -> list[Path]:
    found = []
    for plugin_py in PLUGINS_DIR.glob("*/plugin.py"):
        tree = ast.parse(plugin_py.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.FunctionDef) and node.name == "get_entry_form_assets"
            for node in ast.walk(tree)
        ):
            found.append(plugin_py.parent)
    return sorted(found)


def _restricted_static_routes(plugin_dir: Path) -> list[tuple[str, str, str]]:
    problems = []
    for path in plugin_dir.rglob("*.py"):
        rel = path.relative_to(PLUGINS_DIR).as_posix()
        if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decorators = [ast.unparse(d) for d in node.decorator_list]
            if not any(_ROUTE_DECORATOR.search(d) and _STATIC_PATH.search(d) for d in decorators):
                continue
            for guard in decorators:
                if not _ROUTE_DECORATOR.search(guard) and _RESTRICTIVE_GUARD.search(guard):
                    problems.append((rel, node.name, guard))
    return problems


@pytest.mark.unit
def test_plugins_that_add_entry_form_assets_are_found():
    ids = {p.name for p in _plugins_with_entry_form_assets()}
    assert "fdrs" in ids
    assert "global_award" not in ids


@pytest.mark.unit
@pytest.mark.parametrize("plugin_dir", _plugins_with_entry_form_assets(), ids=lambda p: p.name)
def test_entry_form_asset_routes_need_login_only(plugin_dir):
    problems = _restricted_static_routes(plugin_dir)
    assert not problems, (
        "Static routes of a plugin that adds entry-form assets must use login_required, not a "
        f"permission: focal points load these files. Offending routes: {problems}"
    )
