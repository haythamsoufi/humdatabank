"""Unit tests for CI pytest target selection (no database)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci.select_pytest_targets import (
    WORKFLOW_PATH,
    PytestPlan,
    plan_pytest_run,
)

BACKOFFICE_ROOT = Path(__file__).resolve().parents[3]


class TestPlanPytestRun:
    def test_css_only_skips(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/upr/static/css/upr.css"],
            BACKOFFICE_ROOT,
        )
        assert plan == PytestPlan(
            "skip",
            (),
            "Diff is non-Python (templates/static/docs)",
            False,
        )

    def test_template_only_skips(self):
        plan = plan_pytest_run(
            ["Backoffice/app/templates/admin/users.html"],
            BACKOFFICE_ROOT,
        )
        assert plan.mode == "skip"

    def test_conftest_alone_runs_the_smoke_suite_not_the_full_suite(self):
        plan = plan_pytest_run(["Backoffice/tests/conftest.py"], BACKOFFICE_ROOT)
        assert plan.mode == "smoke"
        assert "tests/unit/test_app/test_app_init.py" in plan.targets
        assert "tests/unit/test_app/test_bootstrap.py" in plan.targets

    def test_workflow_maps_to_selector_tests_only(self):
        plan = plan_pytest_run([WORKFLOW_PATH], BACKOFFICE_ROOT)
        assert plan.mode == "selected"
        assert plan.targets == ("tests/unit/test_scripts/test_select_pytest_targets.py",)
        assert plan.needs_render_libs is False

    def test_requirements_always_run_smoke_including_app_boot(self):
        for changed in ("Backoffice/requirements.txt", "Backoffice/requirements-dev.txt"):
            plan = plan_pytest_run([changed], BACKOFFICE_ROOT)
            assert plan.mode == "smoke", changed
            assert "tests/unit/test_app/test_app_init.py" in plan.targets, changed

    def test_dockerfile_runs_smoke_plus_container_hardening(self):
        plan = plan_pytest_run(["Backoffice/Dockerfile"], BACKOFFICE_ROOT)
        assert plan.mode == "smoke"
        assert "tests/unit/test_app/test_container_hardening.py" in plan.targets

    def test_config_and_shared_fixtures_run_smoke(self):
        for changed in (
            "Backoffice/config/config.py",
            "Backoffice/tests/shared_fixtures.py",
            "Backoffice/conftest.py",
            "Backoffice/pytest.ini",
            "Backoffice/entrypoint.sh",
        ):
            plan = plan_pytest_run([changed], BACKOFFICE_ROOT)
            assert plan.mode == "smoke", changed
            assert plan.targets, changed

    def test_migrations_run_smoke_and_the_alembic_graph_test(self):
        plan = plan_pytest_run(
            ["Backoffice/migrations/versions/abc123_example.py"],
            BACKOFFICE_ROOT,
        )
        assert plan.mode == "smoke"
        assert "tests/unit/test_scripts/test_check_alembic_single_head.py" in plan.targets
        assert "tests/unit/test_app/test_app_init.py" in plan.targets

    def test_changed_test_file_is_selected(self):
        rel = "tests/unit/test_scripts/test_select_pytest_targets.py"
        plan = plan_pytest_run([f"Backoffice/{rel}"], BACKOFFICE_ROOT)
        assert plan.mode == "selected"
        assert plan.targets == (rel,)
        assert plan.needs_render_libs is False

    def test_maps_audit_service_to_matching_unit_test(self):
        plan = plan_pytest_run(
            ["Backoffice/app/services/audit/trail_session_query.py"],
            BACKOFFICE_ROOT,
        )
        assert plan.mode == "selected"
        assert "tests/unit/test_services/test_audit_trail_session_query.py" in plan.targets

    def test_maps_plugin_module_to_plugin_test_file(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/upr/dashboards/raster.py"],
            BACKOFFICE_ROOT,
        )
        assert plan.mode == "selected"
        assert "plugins/upr/tests/test_raster.py" in plan.targets
        assert plan.needs_render_libs is True

    def test_plugin_py_does_not_select_visuals_or_excel_suites(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/ifrc/plugin.py"],
            BACKOFFICE_ROOT,
        )
        assert plan.mode == "selected"
        assert "tests/unit/test_plugins/test_plugin_metadata.py" in plan.targets
        assert "plugins/ifrc/pb_progress/visuals/tests" not in plan.targets
        assert "plugins/ifrc/pb_progress/tests" not in plan.targets
        assert plan.needs_render_libs is False

    def test_upr_plugin_py_maps_to_plugin_unit_tests_not_excel_suite(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/upr/plugin.py"],
            BACKOFFICE_ROOT,
        )
        assert "tests/unit/test_plugins/test_plugin_metadata.py" in plan.targets
        assert "tests/unit/test_plugins/test_upr_plugin.py" in plan.targets
        assert "tests/unit/test_plugins/test_upr_bulk_job.py" not in plan.targets
        assert "plugins/upr/tests" not in plan.targets
        assert plan.needs_render_libs is False

    def test_routes_py_maps_to_metadata_tests_not_visuals(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/ifrc/pb_progress/routes.py"],
            BACKOFFICE_ROOT,
        )
        assert plan.targets == (
            "tests/unit/test_plugins/test_first_party_plugins.py",
            "tests/unit/test_plugins/test_plugin_contract.py",
            "tests/unit/test_plugins/test_plugin_entry_form_asset_access.py",
            "tests/unit/test_plugins/test_plugin_metadata.py",
            "tests/unit/test_plugins/test_plugin_route_access.py",
        )
        assert plan.needs_render_libs is False

    def test_fdrs_routes_do_not_select_upr_or_fdrs_route_suites(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/fdrs/routes.py"],
            BACKOFFICE_ROOT,
        )
        assert "tests/unit/test_plugins/test_plugin_metadata.py" in plan.targets
        assert "tests/unit/test_plugins/test_plugin_contract.py" in plan.targets
        assert "tests/unit/test_plugins/test_fdrs_routes.py" not in plan.targets
        assert "plugins/upr/tests/test_routes.py" not in plan.targets
        assert "tests/unit/test_plugins/test_fdrs_compliance_doc_matching.py" not in plan.targets

    def test_shared_metadata_module_maps_to_metadata_tests(self):
        plan = plan_pytest_run(
            ["Backoffice/plugins/metadata.py"],
            BACKOFFICE_ROOT,
        )
        assert plan == PytestPlan(
            "selected",
            (
                "tests/unit/test_plugins/test_first_party_plugins.py",
                "tests/unit/test_plugins/test_plugin_contract.py",
                "tests/unit/test_plugins/test_plugin_entry_form_asset_access.py",
                "tests/unit/test_plugins/test_plugin_metadata.py",
                "tests/unit/test_plugins/test_plugin_route_access.py",
            ),
            "Mapped changed files to tests",
            False,
        )

    def test_any_plugin_python_change_runs_the_plugin_contract_tests(self):
        for changed in (
            "Backoffice/plugins/brand_new/routes.py",
            "Backoffice/plugins/upr/dashboards/raster.py",
            "Backoffice/app/plugins/manager.py",
            "Backoffice/app/sample_plugin_package/routes.py",
            "Backoffice/scripts/ci/check_plugin_contract.py",
        ):
            plan = plan_pytest_run([changed], BACKOFFICE_ROOT)
            assert "tests/unit/test_plugins/test_plugin_contract.py" in plan.targets, changed

    def test_unmapped_app_python_runs_smoke_instead_of_skipping(self, tmp_path: Path):
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "no_tests_here.py").write_text("# dummy\n", encoding="utf-8")
        smoke = tmp_path / "tests" / "unit" / "test_app"
        smoke.mkdir(parents=True)
        (smoke / "test_app_init.py").write_text("def test_boot():\n    assert True\n", encoding="utf-8")
        plan = plan_pytest_run(["Backoffice/app/no_tests_here.py"], tmp_path)
        assert plan.mode == "smoke"
        assert "no matching tests" in plan.reason
        assert plan.targets == ("tests/unit/test_app/test_app_init.py",)

    def test_unmapped_app_python_without_any_smoke_target_fails_loudly(self, tmp_path: Path):
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / "no_tests_here.py").write_text("# dummy\n", encoding="utf-8")
        (tmp_path / "tests" / "unit").mkdir(parents=True)
        with pytest.raises(SystemExit):
            plan_pytest_run(["Backoffice/app/no_tests_here.py"], tmp_path)

    def test_unmapped_non_app_python_still_skips(self, tmp_path: Path):
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "helper_script.py").write_text("# dummy\n", encoding="utf-8")
        (tmp_path / "tests" / "unit").mkdir(parents=True)
        plan = plan_pytest_run(["Backoffice/tools/helper_script.py"], tmp_path)
        assert plan.mode == "skip"

    def test_loose_stem_match_avoids_smoke_fallback(self, tmp_path: Path):
        tests = tmp_path / "tests" / "unit" / "test_services"
        tests.mkdir(parents=True)
        (tests / "test_thing_extra_cases.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        (tmp_path / "app" / "services").mkdir(parents=True)
        (tmp_path / "app" / "services" / "thing.py").write_text("x = 1\n", encoding="utf-8")
        plan = plan_pytest_run(["Backoffice/app/services/thing.py"], tmp_path)
        assert plan.mode == "selected"
        assert plan.targets == ("tests/unit/test_services/test_thing_extra_cases.py",)

    def test_non_backoffice_paths_are_ignored(self):
        plan = plan_pytest_run(["Website/app/page.tsx"], BACKOFFICE_ROOT)
        assert plan.mode == "skip"
        assert plan.reason == "No Backoffice files in the diff"

    def test_fake_tree_maps_stem_and_ignores_missing(self, tmp_path: Path):
        tests = tmp_path / "tests" / "unit" / "test_services"
        tests.mkdir(parents=True)
        match = tests / "test_foo.py"
        match.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        (tmp_path / "app" / "services").mkdir(parents=True)
        (tmp_path / "app" / "services" / "foo.py").write_text("x = 1\n", encoding="utf-8")
        plan = plan_pytest_run(
            [
                "Backoffice/app/services/foo.py",
                "Backoffice/tests/unit/test_services/test_missing.py",
            ],
            tmp_path,
        )
        assert plan.mode == "selected"
        assert plan.targets == ("tests/unit/test_services/test_foo.py",)


class TestDbFreeGuards:
    def test_listed_guard_files_exist(self):
        from scripts.ci.select_pytest_targets import DB_FREE_GUARD_TESTS

        missing = [t for t in DB_FREE_GUARD_TESTS if not (BACKOFFICE_ROOT / t).is_file()]
        assert not missing, f"DB-free guard tests renamed or removed: {missing}"
        assert len(set(DB_FREE_GUARD_TESTS)) == len(DB_FREE_GUARD_TESTS)

    def test_cli_prints_the_list(self, capsys):
        from scripts.ci.select_pytest_targets import DB_FREE_GUARD_TESTS, main

        assert main(["--print-db-free-guards"]) == 0
        assert capsys.readouterr().out.split() == list(DB_FREE_GUARD_TESTS)
