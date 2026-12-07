"""PL-5 (settings audit), PL-6 (activation permission), PL-21 (login-only route classification). DB-free."""
import ast
from pathlib import Path
from unittest.mock import patch

import pytest

from app.plugins.plugin_utils import audit_plugin_settings_change, summarize_config_changes

BACKOFFICE = Path(__file__).resolve().parents[3]


class TestSummarizeConfigChanges:
    def test_only_changed_keys_are_reported(self):
        before = {"title": "A", "zoom": 3, "nested": {"x": 1, "y": 2}}
        after = {"title": "B", "zoom": 3, "nested": {"x": 1, "y": 5}}
        summary = summarize_config_changes(before, after)
        assert summary["old"] == {"title": "A", "nested.y": 2}
        assert summary["new"] == {"title": "B", "nested.y": 5}

    def test_secret_values_never_appear_in_the_summary(self):
        before = {"api_key": "old-secret", "providers": [{"token": "t-old"}], "label": "x"}
        after = {"api_key": "new-secret", "providers": [{"token": "t-new"}], "label": "x"}
        summary = summarize_config_changes(before, after)
        rendered = str(summary)
        for leaked in ("old-secret", "new-secret", "t-old", "t-new"):
            assert leaked not in rendered
        assert summary["new"]["api_key"] == "***"
        assert summary["new"]["providers.0.token"] == "***"

    def test_declared_secret_paths_are_masked_even_without_a_telling_name(self):
        summary = summarize_config_changes({"cfg": {"opaque": "a"}}, {"cfg": {"opaque": "b"}}, [("cfg", "opaque")])
        assert summary["new"]["cfg.opaque"] == "***"

    def test_long_values_are_truncated_and_key_count_capped(self):
        summary = summarize_config_changes({"t": "a"}, {"t": "b" * 1000})
        assert len(summary["new"]["t"]) < 300
        many_after = {f"k{i}": i for i in range(200)}
        capped = summarize_config_changes({}, many_after)
        assert len(capped["new"]) <= 51


class TestAuditPluginSettingsChange:
    LOG = "app.services.platform.user_analytics_service.log_admin_action"

    def test_nothing_logged_when_nothing_changed(self):
        with patch(self.LOG) as log:
            audit_plugin_settings_change("map", {"a": 1}, {"a": 1})
        log.assert_not_called()

    def test_secret_change_is_high_risk_and_masked(self):
        with patch(self.LOG) as log:
            audit_plugin_settings_change("map", {"api_key": "hunter-1"}, {"api_key": "hunter-2"}, source="api")
        args, kwargs = log.call_args
        assert args[0] == "plugin_settings_update"
        assert kwargs["risk_level"] == "high"
        assert kwargs["target_description"] == "map"
        assert "hunter-1" not in str(kwargs) and "hunter-2" not in str(kwargs)
        assert "via api" in args[1]

    def test_plain_change_is_medium_risk(self):
        with patch(self.LOG) as log:
            audit_plugin_settings_change("map", {"zoom": 1}, {"zoom": 2})
        assert log.call_args.kwargs["risk_level"] == "medium"

    def test_audit_failure_never_breaks_the_save(self):
        with patch(self.LOG, side_effect=RuntimeError("db down")):
            audit_plugin_settings_change("map", {"zoom": 1}, {"zoom": 2})


class TestActivationPermission:
    def test_activate_and_deactivate_require_system_manager(self):
        import importlib

        pm = importlib.import_module("app.routes.admin.plugin_management")

        assert pm.plugin_activation_permission_required is pm.system_manager_required
        for view in (pm.activate_plugin, pm.deactivate_plugin):
            assert getattr(view, "_rbac_system_manager_required", False) is True
            assert "admin.plugins.manage" in (getattr(view, "_rbac_permissions_required", None) or [])


def _route_decorators(path: Path, route: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        names = []
        matches = False
        for deco in node.decorator_list:
            text = ast.unparse(deco)
            names.append(text)
            if f"'{route}'" in text or f'"{route}"' in text:
                matches = True
        if matches:
            found[node.name] = names
    return found


@pytest.mark.parametrize(
    "plugin,route",
    [
        ("interactive_map", "/api/stats"),
        ("emergency_operations", "/api/stats"),
        ("emergency_operations", "/api/data-cache/status"),
    ],
)
def test_aggregate_stats_routes_are_admin_only(plugin, route):
    """PL-21: login-only access would expose cross-entity aggregates to every authenticated user."""
    routes = _route_decorators(BACKOFFICE / "plugins" / plugin / "routes.py", route)
    assert routes, f"{route} not found in {plugin}"
    for name, decorators in routes.items():
        joined = " ".join(decorators)
        assert "plugin_admin_route_wrapper" in joined, f"{plugin}.{name} must use plugin_admin_route_wrapper"
        assert "plugin_route_wrapper" not in joined.replace("plugin_admin_route_wrapper", "")
