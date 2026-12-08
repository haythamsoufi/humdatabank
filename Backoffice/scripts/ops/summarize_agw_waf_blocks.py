#!/usr/bin/env python3
"""Summarise Application Gateway WAF blocks from an exported firewall-log CSV.

Read-only and standard-library only: it never touches the app, a database or Azure.

Why this exists: a WAF 403 never reaches Flask, and browsers cannot always report it
(for example an IP or geo rule also rejects the report). The gateway's firewall log is
the only place that shows *which rule* blocked a request. Export it from the portal
(Application Gateway -> Logs -> run the query below -> Export to CSV) and run this.

Query (resource-specific table; the legacy ``AzureDiagnostics`` export also works)::

  AGWFirewallLogs
  | where TimeGenerated between (datetime(2026-12-08T10:30:00Z) .. datetime(2026-12-08T11:30:00Z))
  | where HostName == "databank.ifrc.org"

Examples::

  python scripts/ops/summarize_agw_waf_blocks.py AGWFirewallLogs.csv
  python scripts/ops/summarize_agw_waf_blocks.py a.csv b.csv --since 2026-12-08T10:50 --until 2026-12-08T11:00
  python scripts/ops/summarize_agw_waf_blocks.py a.csv --client-ip 203.0.113.9 --uri-contains /login
  python scripts/ops/summarize_agw_waf_blocks.py a.csv --json

How the reason is chosen: with OWASP anomaly scoring the row that *blocks* is the generic
"Inbound Anomaly Score Exceeded" rule (949110); the rules that actually matched the
request are logged as separate ``Matched`` rows in the same transaction. This script groups
rows by transaction and reports those matched rules as the reason. A block with no matched
rows (a custom, IP, geo or bot rule) is reported under its own blocking rule.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Rules that only report "the score was exceeded"; the matched rules are the real reason.
SCORING_RULE_IDS = frozenset({"949110", "959100", "980130", "949111", "959101"})
BLOCKED_ACTIONS = frozenset({"blocked"})

# Canonical field -> normalised header names it may appear under.
HEADER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "time": ("timegenerated", "time", "timestamp"),
    "action": ("action",),
    "rule_id": ("ruleid", "rule"),
    "rule_group": ("rulegroup",),
    "message": ("message", "detailmessage", "detailsmessage"),
    "client_ip": ("clientip", "clientaddr"),
    "uri": ("requesturi", "uri"),
    "host": ("hostname", "host", "site"),
    "txn": ("transactionid", "trackingreference", "trackingid"),
    "rule_set": ("rulesettype",),
}

_YEAR_FIRST = re.compile(
    r'^\s*"?(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D+(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d+))?'
)
_MONTH_FIRST = re.compile(
    r"^\s*\"?(\d{1,2})/(\d{1,2})/(\d{4}),?\s+(\d{1,2}):(\d{2}):(\d{2})(?:\.\d+)?\s*([AaPp][Mm])?"
)


def normalize_header(name: str) -> str:
    """``TimeGenerated [UTC]`` / ``clientIp_s`` / ``transactionId_g`` -> ``timegenerated`` / ``clientip`` / ``transactionid``."""
    text = (name or "").strip().lower()
    text = re.sub(r"\[.*?\]", "", text)
    text = re.sub(r"_[sgdbt]$", "", text.strip())
    return re.sub(r"[^a-z0-9]", "", text)


def build_column_map(fieldnames: Iterable[str]) -> Dict[str, str]:
    """Map canonical field -> actual CSV column. Missing optional fields are simply absent."""
    by_norm = {normalize_header(n): n for n in fieldnames if n}
    mapping: Dict[str, str] = {}
    for canonical, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            if alias in by_norm:
                mapping[canonical] = by_norm[alias]
                break
    return mapping


def parse_timestamp(raw: Optional[str], *, day_first: bool = False) -> Optional[datetime]:
    """Parse the export's timestamp to a naive UTC datetime, or None when unrecognised."""
    if not raw:
        return None
    text = str(raw).strip()
    m = _YEAR_FIRST.match(text)
    if m:
        y, mo, d, h, mi, s, frac = m.groups()
        return _build(int(y), int(mo), int(d), int(h), int(mi), int(s), frac)
    m = _MONTH_FIRST.match(text)
    if m:
        a, b, y, h, mi, s, ampm = m.groups()
        month, day = (int(b), int(a)) if day_first else (int(a), int(b))
        hour = int(h)
        if ampm:
            hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
        return _build(int(y), month, day, hour, int(mi), int(s), None)
    return None


def _build(y: int, mo: int, d: int, h: int, mi: int, s: int, frac: Optional[str]) -> Optional[datetime]:
    try:
        micro = int((frac or "0")[:6].ljust(6, "0"))
        return datetime(y, mo, d, h, mi, s, micro)
    except ValueError:
        return None


def parse_bound(raw: Optional[str]) -> Optional[datetime]:
    """``--since`` / ``--until``: ISO date or date-time, interpreted as UTC."""
    if not raw:
        return None
    text = raw.strip().rstrip("Zz")
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO date/time: {raw!r}") from exc


@dataclass
class Row:
    time: Optional[datetime]
    action: str
    rule_id: str
    rule_group: str
    message: str
    client_ip: str
    uri: str
    host: str
    txn: str
    rule_set: str


@dataclass
class Transaction:
    key: str
    rows: List[Row] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(r.action.lower() in BLOCKED_ACTIONS for r in self.rows)

    @property
    def first_time(self) -> Optional[datetime]:
        times = [r.time for r in self.rows if r.time]
        return min(times) if times else None

    @property
    def client_ip(self) -> str:
        return next((r.client_ip for r in self.rows if r.client_ip), "")

    @property
    def uri(self) -> str:
        return next((r.uri for r in self.rows if r.uri), "")

    @property
    def host(self) -> str:
        return next((r.host for r in self.rows if r.host), "")

    def blocking_rules(self) -> List[Tuple[str, str]]:
        return [(r.rule_id, r.message) for r in self.rows if r.action.lower() in BLOCKED_ACTIONS]

    def reason_rules(self) -> List[Tuple[str, str]]:
        """Matched rules that explain the block; falls back to the blocking rule itself."""
        matched = [
            (r.rule_id, r.message)
            for r in self.rows
            if r.action.lower() not in BLOCKED_ACTIONS and r.rule_id and r.rule_id not in SCORING_RULE_IDS
        ]
        if matched:
            return _unique(matched)
        return _unique([(rid, msg) for rid, msg in self.blocking_rules() if rid not in SCORING_RULE_IDS]
                       or self.blocking_rules())


def _unique(pairs: Sequence[Tuple[str, str]]) -> List[Tuple[str, str]]:
    seen = set()
    out = []
    for pair in pairs:
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def load_rows(paths: Sequence[Path], *, day_first: bool = False) -> Tuple[List[Row], int]:
    """Read one or more CSV exports. Returns (rows, rows_with_unparseable_time)."""
    rows: List[Row] = []
    unparsed = 0
    for path in paths:
        with Path(path).open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            cols = build_column_map(reader.fieldnames or [])
            if "action" not in cols:
                raise ValueError(f"{path}: no 'Action' column; is this an Application Gateway firewall-log export?")

            def get(rec: Dict[str, Any], canonical: str) -> str:
                col = cols.get(canonical)
                return (rec.get(col) or "").strip() if col else ""

            for rec in reader:
                ts = parse_timestamp(get(rec, "time"), day_first=day_first)
                if ts is None and get(rec, "time"):
                    unparsed += 1
                rows.append(Row(
                    time=ts,
                    action=get(rec, "action"),
                    rule_id=get(rec, "rule_id"),
                    rule_group=get(rec, "rule_group"),
                    message=get(rec, "message"),
                    client_ip=get(rec, "client_ip"),
                    uri=get(rec, "uri"),
                    host=get(rec, "host"),
                    txn=get(rec, "txn"),
                    rule_set=get(rec, "rule_set"),
                ))
    return rows, unparsed


def group_transactions(rows: Iterable[Row]) -> List[Transaction]:
    """Group rows by transaction id; rows without one fall back to client + uri + second."""
    grouped: Dict[str, Transaction] = {}
    for row in rows:
        if row.txn:
            key = f"txn:{row.txn}"
        else:
            stamp = row.time.strftime("%Y%m%d%H%M%S") if row.time else "?"
            key = f"row:{row.client_ip}|{row.uri}|{stamp}"
        grouped.setdefault(key, Transaction(key=key)).rows.append(row)
    return list(grouped.values())


def select_blocked(
    transactions: Iterable[Transaction],
    *,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    client_ip: Optional[str] = None,
    uri_contains: Optional[str] = None,
    host: Optional[str] = None,
) -> List[Transaction]:
    out = []
    for txn in transactions:
        if not txn.blocked:
            continue
        when = txn.first_time
        if since and when and when < since:
            continue
        if until and when and when > until:
            continue
        if client_ip and txn.client_ip != client_ip:
            continue
        if uri_contains and uri_contains.lower() not in txn.uri.lower():
            continue
        if host and host.lower() not in txn.host.lower():
            continue
        out.append(txn)
    return out


def summarize(blocked: Sequence[Transaction], top: int = 10) -> Dict[str, Any]:
    reasons: Counter = Counter()
    reason_messages: Dict[str, str] = {}
    for txn in blocked:
        for rule_id, message in txn.reason_rules():
            reasons[rule_id or "(no rule id)"] += 1
            reason_messages.setdefault(rule_id or "(no rule id)", message)
    times = [t.first_time for t in blocked if t.first_time]
    buckets: Counter = Counter()
    for when in times:
        buckets[when.replace(minute=when.minute - when.minute % 10, second=0, microsecond=0).isoformat()] += 1
    return {
        "blocked_transactions": len(blocked),
        "distinct_clients": len({t.client_ip for t in blocked if t.client_ip}),
        "first": min(times).isoformat() if times else None,
        "last": max(times).isoformat() if times else None,
        "reason_rules": [
            {"rule_id": rid, "count": n, "message": reason_messages.get(rid, "")}
            for rid, n in reasons.most_common(top)
        ],
        "top_uris": Counter(t.uri for t in blocked if t.uri).most_common(top),
        "top_clients": Counter(t.client_ip for t in blocked if t.client_ip).most_common(top),
        "hosts": Counter(t.host for t in blocked if t.host).most_common(top),
        "per_10_minutes": sorted(buckets.items()),
    }


def format_report(summary: Dict[str, Any], *, total_rows: int, unparsed: int) -> str:
    lines = [f"Rows read: {total_rows}"]
    if unparsed:
        lines.append(f"Rows with an unrecognised timestamp: {unparsed} (kept, but --since/--until cannot place them)")
    if not summary["blocked_transactions"]:
        lines.append("No blocked transactions in the selected window.")
        return "\n".join(lines)
    lines.append(
        f"Blocked transactions: {summary['blocked_transactions']} "
        f"from {summary['distinct_clients']} distinct client(s), "
        f"{summary['first']} -> {summary['last']} (UTC)"
    )
    lines.append("\nRules that caused the blocks (a block can match several):")
    for item in summary["reason_rules"]:
        lines.append(f"  {item['count']:5d}  {item['rule_id']}  {item['message'][:110]}")
    for title, key in (("Top URIs", "top_uris"), ("Top clients", "top_clients"), ("Hosts", "hosts")):
        lines.append(f"\n{title}:")
        for value, n in summary[key]:
            lines.append(f"  {n:5d}  {value[:140]}")
    lines.append("\nBlocks per 10 minutes (UTC):")
    for bucket, n in summary["per_10_minutes"]:
        lines.append(f"  {bucket}  {n}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("csv", nargs="+", type=Path, help="firewall-log CSV export(s)")
    parser.add_argument("--since", type=parse_bound, help="UTC start, e.g. 2026-12-08T10:50")
    parser.add_argument("--until", type=parse_bound, help="UTC end")
    parser.add_argument("--client-ip", help="only blocks for this client IP")
    parser.add_argument("--uri-contains", help="only blocks whose request URI contains this text")
    parser.add_argument("--host", help="only blocks whose host name contains this text")
    parser.add_argument("--top", type=int, default=10, help="rows per section (default 10)")
    parser.add_argument("--day-first", action="store_true", help="read m/d/yyyy style dates as d/m/yyyy")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = parser.parse_args(argv)

    try:
        rows, unparsed = load_rows(args.csv, day_first=args.day_first)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    blocked = select_blocked(
        group_transactions(rows),
        since=args.since,
        until=args.until,
        client_ip=args.client_ip,
        uri_contains=args.uri_contains,
        host=args.host,
    )
    summary = summarize(blocked, top=max(1, args.top))
    if args.json:
        print(json.dumps({"rows": len(rows), "unparsed_timestamps": unparsed, **summary}, indent=2, default=str))
    else:
        print(format_report(summary, total_rows=len(rows), unparsed=unparsed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
