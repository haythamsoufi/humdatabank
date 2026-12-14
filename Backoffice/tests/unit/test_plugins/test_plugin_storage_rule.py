"""The ``storage`` contract rule: plugins use the central file storage, never a folder they pick."""

from __future__ import annotations

import textwrap

import pytest

pytestmark = pytest.mark.unit


def _contract():
    from scripts.ci import check_plugin_contract

    return check_plugin_contract


def _plugin(tmp_path, source: str):
    folder = tmp_path / "demo"
    folder.mkdir()
    (folder / "module.py").write_text(textwrap.dedent(source), encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    "source, what",
    [
        ("from flask import current_app\npath = current_app.instance_path\n", "instance_path"),
        ("def f(app):\n    return app.instance_path\n", "instance_path"),
        ("from flask import current_app\nbase = current_app.config['UPLOAD_FOLDER']\n", "UPLOAD_FOLDER"),
        ("from flask import current_app\nbase = current_app.config.get('TEMP_FOLDER', 'temp')\n", "TEMP_FOLDER"),
        ("from app.utils.files.file_paths import get_plugin_upload_path\n", "get_plugin_upload_path"),
        ("from app.utils.files import file_paths\nroot = file_paths.get_upload_base_path()\n", "get_upload_base_path"),
        ("root = resolve_plugin_file('demo', 'a.txt')\n", "resolve_plugin_file"),
    ],
)
def test_choosing_a_folder_is_flagged(tmp_path, source, what):
    violations = _contract().storage_violations(_plugin(tmp_path, source))
    assert violations and all(what in item for item in violations)
    assert violations[0].startswith("module.py:")


def test_central_helpers_and_plain_text_are_allowed(tmp_path):
    folder = _plugin(
        tmp_path,
        '''
        """Docs may mention instance_path and UPLOAD_FOLDER in prose."""
        from app.services.platform.plugin_storage import plugin_scratch_dir, plugin_storage

        def keep(data):
            plugin_storage("demo").write_bytes("a.bin", data)
            return plugin_scratch_dir("demo", "tmp")
        ''',
    )
    assert _contract().storage_violations(folder) == []


def test_tests_are_not_scanned(tmp_path):
    folder = _plugin(tmp_path, "x = 1\n")
    (folder / "tests").mkdir()
    (folder / "tests" / "test_a.py").write_text("p = app.instance_path\n", encoding="utf-8")
    assert _contract().storage_violations(folder) == []


def test_the_rule_is_part_of_check_plugin(tmp_path):
    contract = _contract()
    folder = _plugin(tmp_path, "p = app.instance_path\n")
    findings = contract.check_plugin(folder)
    assert any(f.rule == "storage" and "plugin_storage" in f.message for f in findings)


def test_no_shipped_plugin_chooses_its_own_folder():
    contract = _contract()
    offenders = {
        plugin_dir.name: contract.storage_violations(plugin_dir)
        for plugin_dir, _starter in contract.discover_plugins()
        if contract.storage_violations(plugin_dir)
    }
    assert offenders == {}
