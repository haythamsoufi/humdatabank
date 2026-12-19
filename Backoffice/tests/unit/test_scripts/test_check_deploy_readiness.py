"""Unit tests for scripts/ops/check_deploy_readiness.py (no live DB or prod dump)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ops" / "check_deploy_readiness.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("check_deploy_readiness", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_deploy_readiness"] = module
    spec.loader.exec_module(module)
    return module


def _table(count, digest, columns):
    return {"count": count, "hash": digest, "columns": columns}


class TestParseDbUrl:
    def test_parses_credentials_and_port(self, mod):
        parts = mod.parse_db_url("postgresql://app:s3cret@127.0.0.1:5432/hum_databank")
        assert parts["user"] == "app"
        assert parts["password"] == "s3cret"
        assert parts["host"] == "127.0.0.1"
        assert parts["database"] == "hum_databank"

    def test_rejects_missing_database(self, mod):
        with pytest.raises(ValueError, match="database name"):
            mod.parse_db_url("postgresql://app:app@127.0.0.1:5432/")


class TestGuards:
    def test_prod_url_cannot_be_loopback(self, mod):
        with pytest.raises(ValueError, match="not production"):
            mod.assert_prod_source({"host": "127.0.0.1"})

    def test_scratch_name_is_fixed(self, mod):
        with pytest.raises(ValueError, match="scratch database"):
            mod.assert_scratch_database("hum_databank")
        mod.assert_scratch_database(mod.SCRATCH_DB)

    def test_quote_ident_rejects_injection(self, mod):
        with pytest.raises(ValueError, match="unsafe SQL"):
            mod.quote_ident('hum_databank"; drop database hum_databank; --')


class TestCompareSnapshots:
    def test_unchanged_submission_tables_pass(self, mod):
        before = {
            "tables": {
                "form_data": _table(2, "abc", ["id", "value"]),
                "repeat_group_data": _table(0, None, ["id"]),
                "repeat_group_instance": _table(1, "r", ["id"]),
                "dynamic_indicator_data": _table(3, "d", ["id"]),
                "dynamic_section_context": _table(0, None, ["id"]),
            }
        }
        findings = mod.compare_snapshots(before, before)
        assert all(item.level != "fail" for item in findings)
        assert any(item.code == "form_data_unchanged" for item in findings)

    def test_submission_hash_change_fails(self, mod):
        before = {
            "tables": {
                "form_data": _table(2, "abc", ["id", "value"]),
                "repeat_group_data": _table(0, None, ["id"]),
                "repeat_group_instance": _table(0, None, ["id"]),
                "dynamic_indicator_data": _table(0, None, ["id"]),
                "dynamic_section_context": _table(0, None, ["id"]),
            }
        }
        after = {
            "tables": {
                **before["tables"],
                "form_data": _table(2, "changed", ["id", "value"]),
            }
        }
        findings = mod.compare_snapshots(before, after)
        assert any(item.code == "form_data_hash" and item.level == "fail" for item in findings)

    def test_row_loss_on_other_table_fails(self, mod):
        before = {
            "tables": {
                "form_data": _table(1, "a", ["id"]),
                "repeat_group_data": _table(0, None, ["id"]),
                "repeat_group_instance": _table(0, None, ["id"]),
                "dynamic_indicator_data": _table(0, None, ["id"]),
                "dynamic_section_context": _table(0, None, ["id"]),
                "country": _table(10, "c", ["id"]),
            }
        }
        after = {
            "tables": {
                **before["tables"],
                "country": _table(9, "c2", ["id"]),
            }
        }
        findings = mod.compare_snapshots(before, after)
        assert any(item.code == "row_loss" and item.level == "fail" for item in findings)

    def test_added_submission_column_rehashes_shared_columns(self, mod):
        before = {
            "tables": {
                "form_data": _table(2, "abc", ["id", "value"]),
                "repeat_group_data": _table(0, None, ["id"]),
                "repeat_group_instance": _table(0, None, ["id"]),
                "dynamic_indicator_data": _table(0, None, ["id"]),
                "dynamic_section_context": _table(0, None, ["id"]),
            }
        }
        after = {
            "tables": {
                **before["tables"],
                "form_data": _table(2, "with-new-col", ["id", "value", "extra"]),
            }
        }
        findings = mod.compare_snapshots(
            before,
            after,
            rehash_after=lambda table, columns: _table(2, "abc", columns),
        )
        assert any(item.code == "form_data_unchanged" for item in findings)
        assert all(item.level != "fail" for item in findings)


class TestReportAndCsrf:
    def test_extract_csrf_from_login_token(self, mod):
        html = '<input type="hidden" id="login_csrf_token" name="csrf_token" value="tok-123">'
        assert mod.extract_csrf(html) == "tok-123"

    def test_ready_with_warnings_verdict(self, mod):
        report = mod.Report()
        report.ok("migrate", "ok")
        report.warn("table_changed", "form_item changed")
        text = mod.render_report(report)
        assert text.startswith("DEPLOY READINESS: READY WITH WARNINGS")

    def test_fail_verdict(self, mod):
        report = mod.Report()
        report.fail("form_data_hash", "changed")
        assert "NOT READY" in mod.render_report(report)

    def test_full_run_requires_a_data_source(self, mod):
        args = mod.parse_args([])
        assert args.quick is False
        assert args.from_prod is False
        assert args.dump is None

    def test_candidate_env_overrides_dev_database_url(self, mod, tmp_path):
        env = mod.load_candidate_process_env(
            "postgresql://app:app@127.0.0.1:5432/hum_databank_deploy_check",
            tmp_path,
        )
        assert env["DATABASE_URL"].endswith("/hum_databank_deploy_check")
        assert env["DEV_DATABASE_URL"] == env["DATABASE_URL"]
        assert env["SESSION_COOKIE_SECURE"] == "false"
