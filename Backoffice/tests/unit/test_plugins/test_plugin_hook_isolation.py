"""PL-1 (raising plugin hooks) and PL-20 (uninstall file removal, import isolation). DB-free."""
import re
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from .test_manager import _make_manager

BROKEN_PLUGIN = """\
from app.plugins.base import BasePlugin


class P(BasePlugin):
    @property
    def plugin_id(self): return "{pid}"
    @property
    def display_name(self): return "{pid}"
    @property
    def version(self): return "1.0.0"
    def get_field_types(self): raise RuntimeError("field types boom")
    def is_admin_feature(self): return {admin}
    def get_blueprint(self): raise RuntimeError("blueprint boom")
    def get_additional_blueprints(self): raise RuntimeError("additional boom")
"""

GOOD_PLUGIN = """\
from flask import Blueprint
from app.plugins.base import BasePlugin


class P(BasePlugin):
    @property
    def plugin_id(self): return "{pid}"
    @property
    def display_name(self): return "{pid}"
    @property
    def version(self): return "1.0.0"
    def get_field_types(self): return []
    def is_admin_feature(self): return {admin}
    def get_blueprint(self):
        bp = Blueprint("{pid}_bp", __name__, url_prefix="/{pid}")

        @bp.route("/ping")
        def ping():
            return "pong"

        return bp
"""


def _write(base: Path, pid: str, source: str, admin=False):
    d = base / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "__init__.py").write_text("")
    (d / "plugin.py").write_text(source.format(pid=pid, admin=admin))


@pytest.mark.unit
class TestRaisingHooks:
    def test_registration_continues_when_a_plugin_hook_raises(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "a_broken", BROKEN_PLUGIN)
        _write(d, "b_good", GOOD_PLUGIN)
        pm.load_plugins()

        pm.register_blueprints()  # must not raise

        assert "b_good_bp" in pm.app.blueprints
        assert "a_broken_bp" not in pm.app.blueprints
        assert {"get_blueprint"} <= set(pm.failed_plugins["a_broken"])

    def test_admin_feature_registration_continues_when_hooks_raise(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "a_broken", BROKEN_PLUGIN, admin=True)
        _write(d, "b_good", GOOD_PLUGIN, admin=True)
        pm.load_plugins()

        pm.register_admin_feature_blueprints()  # must not raise

        assert "b_good_bp" in pm.app.blueprints
        failed = pm.failed_plugins["a_broken"]
        assert "get_blueprint" in failed and "get_additional_blueprints" in failed

    def test_field_type_extraction_survives_a_raising_plugin(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "a_broken", BROKEN_PLUGIN)
        _write(d, "b_good", GOOD_PLUGIN)
        pm.load_plugins()
        pm.active_plugins.update({"a_broken", "b_good"})

        pm._extract_field_types()  # must not raise

        assert pm.failed_plugins["a_broken"]["get_field_types"].startswith("RuntimeError")

    def test_plugin_info_exposes_failed_hooks(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "a_broken", BROKEN_PLUGIN)
        pm.load_plugins()
        pm.register_blueprints()
        info = pm.get_plugin_info("a_broken")
        assert "get_blueprint" in info["failed_hooks"]


@pytest.mark.unit
class TestUninstallFileRemoval:
    def test_uninstall_aborts_and_keeps_plugin_when_removal_fails(self, tmp_path):
        from app.plugins.manager import PluginLifecycleError

        pm, d = _make_manager(tmp_path)
        _write(d, "third_party", GOOD_PLUGIN)
        pm.load_plugins()

        with patch("app.plugins.manager.shutil.rmtree", side_effect=PermissionError("locked")):
            with pytest.raises(PluginLifecycleError, match="Could not remove the files"):
                pm.uninstall_plugin("third_party")

        assert "third_party" in pm.plugins
        assert (d / "third_party").exists()

    def test_remove_plugin_files_reports_failure_and_success(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "third_party", GOOD_PLUGIN)
        pm.load_plugins()

        with patch("app.plugins.manager.shutil.rmtree", side_effect=OSError("busy")):
            assert pm._remove_plugin_files("third_party") is False
        assert pm._remove_plugin_files("third_party") is True
        assert not (d / "third_party").exists()

    def test_remove_refuses_directories_outside_plugin_roots(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        outside = tmp_path / "elsewhere" / "x"
        outside.mkdir(parents=True)
        pm.plugin_dirs["x"] = outside
        assert pm._remove_plugin_files("x") is False
        assert outside.exists()

    def test_successful_uninstall_still_works(self, tmp_path):
        pm, d = _make_manager(tmp_path)
        _write(d, "third_party", GOOD_PLUGIN)
        pm.load_plugins()
        assert pm.uninstall_plugin("third_party") is True
        assert "third_party" not in pm.plugins
        assert not (d / "third_party").exists()


@pytest.mark.unit
class TestLoaderImportIsolation:
    """PL-20: the loader no longer prepends the plugin dir to sys.path, which is only safe while
    no bundled plugin relies on bare top-level imports of its own sibling modules."""

    # ``config`` is deliberately absent: ``from config import Config`` is the *application's* config
    # package (repo root on sys.path), not a plugin-local module.
    _BARE = re.compile(r"^\s*(?:from|import)\s+(routes|services|models|utils|plugin|helpers)\b", re.M)

    def test_bundled_plugins_use_package_relative_or_absolute_imports(self):
        root = Path(__file__).resolve().parents[3] / "plugins"
        offenders = []
        for path in root.rglob("*.py"):
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if self._BARE.search(text):
                offenders.append(str(path.relative_to(root)))
        assert not offenders, f"bare imports would collide across plugins: {offenders}"

    def test_loader_does_not_touch_sys_path(self, tmp_path):
        import sys

        pm, d = _make_manager(tmp_path)
        _write(d, "third_party", GOOD_PLUGIN)
        before = list(sys.path)
        pm.load_plugins()
        assert sys.path == before
