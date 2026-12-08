"""Unit tests for scripts/ops/summarize_agw_waf_blocks.py (pure CSV parsing, no Azure/DB)."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ops" / "summarize_agw_waf_blocks.py"

HEADER = "TimeGenerated [UTC],ClientIp,RequestUri,RuleId,Message,Action,HostName,TransactionId"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("summarize_agw_waf_blocks", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses (with postponed annotations) look the defining module up in sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _write(tmp_path: Path, *lines: str, header: str = HEADER, name: str = "fw.csv") -> Path:
    path = tmp_path / name
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    return path


# An OWASP anomaly-scoring block: two rules matched, then the generic scoring rule blocks.
SCORING_BLOCK = (
    "2026-12-08T10:55:01.000Z,203.0.113.9,/login,942100,SQL Injection Attack,Matched,databank.ifrc.org,tx1",
    "2026-12-08T10:55:01.000Z,203.0.113.9,/login,941100,XSS Attack Detected,Matched,databank.ifrc.org,tx1",
    "2026-12-08T10:55:01.000Z,203.0.113.9,/login,949110,Inbound Anomaly Score Exceeded,Blocked,databank.ifrc.org,tx1",
)


class TestHeaders:
    def test_portal_export_headers(self, mod):
        cols = mod.build_column_map(HEADER.split(","))
        assert cols["time"] == "TimeGenerated [UTC]"
        assert cols["client_ip"] == "ClientIp"
        assert cols["txn"] == "TransactionId"
        assert cols["rule_id"] == "RuleId"

    def test_legacy_azure_diagnostics_headers(self, mod):
        legacy = ["TimeGenerated [UTC]", "clientIp_s", "requestUri_s", "ruleId_s", "Message", "action_s",
                  "hostname_s", "transactionId_g"]
        cols = mod.build_column_map(legacy)
        assert cols["client_ip"] == "clientIp_s"
        assert cols["uri"] == "requestUri_s"
        assert cols["action"] == "action_s"
        assert cols["txn"] == "transactionId_g"


class TestTimestamps:
    @pytest.mark.parametrize("raw", [
        "2026-12-08T10:55:01.000Z",
        "2026-12-08 10:55:01",
        "2026. 12. 08. 10:55:01.000",
        "2026-12-08-10:55:01.000",
    ])
    def test_year_first_formats(self, mod, raw):
        assert mod.parse_timestamp(raw) == datetime(2026, 12, 8, 10, 55, 1)

    def test_us_style_with_am_pm(self, mod):
        assert mod.parse_timestamp("12/8/2026, 10:55:01 PM") == datetime(2026, 12, 8, 22, 55, 1)
        assert mod.parse_timestamp("12/8/2026, 12:05:00 AM") == datetime(2026, 12, 8, 0, 5, 0)

    def test_day_first_flag_swaps_day_and_month(self, mod):
        assert mod.parse_timestamp("8/12/2026, 10:00:00 AM", day_first=True) == datetime(2026, 12, 8, 10, 0, 0)

    def test_unrecognised_returns_none(self, mod):
        assert mod.parse_timestamp("yesterday") is None
        assert mod.parse_timestamp("") is None
        assert mod.parse_timestamp(None) is None


class TestReasons:
    def test_scoring_block_is_explained_by_the_matched_rules_not_949110(self, mod, tmp_path):
        rows, _ = mod.load_rows([_write(tmp_path, *SCORING_BLOCK)])
        blocked = mod.select_blocked(mod.group_transactions(rows))
        assert len(blocked) == 1
        assert {rid for rid, _ in blocked[0].reason_rules()} == {"942100", "941100"}
        summary = mod.summarize(blocked)
        assert {r["rule_id"] for r in summary["reason_rules"]} == {"942100", "941100"}

    def test_custom_rule_block_reports_its_own_rule(self, mod, tmp_path):
        path = _write(
            tmp_path,
            "2026-12-08T11:00:00Z,198.51.100.4,/,BlockOutsideEU,Geo rule,Blocked,databank.ifrc.org,tx9",
        )
        rows, _ = mod.load_rows([path])
        blocked = mod.select_blocked(mod.group_transactions(rows))
        assert blocked[0].reason_rules() == [("BlockOutsideEU", "Geo rule")]

    def test_matched_only_transactions_are_not_blocks(self, mod, tmp_path):
        path = _write(
            tmp_path,
            "2026-12-08T11:00:00Z,198.51.100.4,/x,942100,SQLi,Matched,databank.ifrc.org,tx5",
        )
        rows, _ = mod.load_rows([path])
        assert mod.select_blocked(mod.group_transactions(rows)) == []

    def test_rows_without_transaction_id_group_by_client_uri_and_second(self, mod, tmp_path):
        path = _write(
            tmp_path,
            "2026-12-08T11:00:00Z,198.51.100.4,/p,942100,SQLi,Matched,h,",
            "2026-12-08T11:00:00Z,198.51.100.4,/p,949110,Score,Blocked,h,",
            "2026-12-08T11:00:05Z,198.51.100.5,/p,949110,Score,Blocked,h,",
        )
        rows, _ = mod.load_rows([path])
        txns = mod.group_transactions(rows)
        assert len(txns) == 2
        blocked = mod.select_blocked(txns)
        assert len(blocked) == 2
        assert {rid for rid, _ in next(t for t in blocked if t.client_ip.endswith(".4")).reason_rules()} == {"942100"}


class TestFilters:
    @pytest.fixture
    def blocked_set(self, mod, tmp_path):
        path = _write(
            tmp_path,
            *SCORING_BLOCK,
            "2026-12-08T11:30:00Z,198.51.100.4,/admin/settings,949110,Score,Blocked,databank-stage.ifrc.org,tx2",
        )
        rows, _ = mod.load_rows([path])
        return mod.group_transactions(rows)

    def test_since_and_until(self, mod, blocked_set):
        assert len(mod.select_blocked(blocked_set, since=datetime(2026, 12, 8, 11, 0))) == 1
        assert len(mod.select_blocked(blocked_set, until=datetime(2026, 12, 8, 11, 0))) == 1
        assert len(mod.select_blocked(blocked_set)) == 2

    def test_client_uri_and_host(self, mod, blocked_set):
        assert len(mod.select_blocked(blocked_set, client_ip="203.0.113.9")) == 1
        assert len(mod.select_blocked(blocked_set, uri_contains="ADMIN")) == 1
        assert len(mod.select_blocked(blocked_set, host="stage")) == 1
        assert mod.select_blocked(blocked_set, client_ip="192.0.2.1") == []


class TestCli:
    def test_report_and_exit_code(self, mod, tmp_path, capsys):
        path = _write(tmp_path, *SCORING_BLOCK)
        assert mod.main([str(path)]) == 0
        out = capsys.readouterr().out
        assert "Blocked transactions: 1 from 1 distinct client(s)" in out
        assert "942100" in out and "941100" in out
        assert "/login" in out

    def test_json_output(self, mod, tmp_path, capsys):
        path = _write(tmp_path, *SCORING_BLOCK)
        assert mod.main([str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["blocked_transactions"] == 1
        assert data["distinct_clients"] == 1

    def test_no_blocks_is_a_clean_empty_report(self, mod, tmp_path, capsys):
        path = _write(tmp_path, *SCORING_BLOCK)
        assert mod.main([str(path), "--client-ip", "192.0.2.1"]) == 0
        assert "No blocked transactions" in capsys.readouterr().out

    def test_non_firewall_csv_exits_2(self, mod, tmp_path, capsys):
        path = tmp_path / "other.csv"
        path.write_text("a,b\n1,2\n", encoding="utf-8")
        assert mod.main([str(path)]) == 2
        assert "no 'Action' column" in capsys.readouterr().err

    def test_missing_file_exits_2(self, mod, tmp_path, capsys):
        assert mod.main([str(tmp_path / "nope.csv")]) == 2

    def test_unparsed_timestamps_are_reported_not_dropped(self, mod, tmp_path, capsys):
        path = _write(tmp_path, "not-a-time,203.0.113.9,/x,949110,Score,Blocked,h,tx3")
        assert mod.main([str(path)]) == 0
        out = capsys.readouterr().out
        assert "unrecognised timestamp: 1" in out
        assert "Blocked transactions: 1" in out
