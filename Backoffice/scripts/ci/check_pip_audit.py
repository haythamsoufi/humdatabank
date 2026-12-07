#!/usr/bin/env python3
"""Fail when ``pip-audit --format json`` reports fixable vulnerabilities (OPS-10).

pip-audit's JSON has no CVSS severity, so "high" is approximated conservatively: every
vulnerability that already has a published fix (``fix_versions`` non-empty) fails the check, unless
it is listed in an ignore file (one advisory id or alias per line, ``#`` comments allowed).
Vulnerabilities without a fix are reported but do not fail - there is nothing to upgrade to.

Usage::

    pip-audit -r requirements.txt --format json --output pip-audit-results.json || true
    python scripts/ci/check_pip_audit.py pip-audit-results.json [--ignore-file scripts/ci/pip_audit_ignore.txt]

Exit codes: 0 clean / only unfixable or ignored findings, 1 fixable findings, 2 unreadable input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_ignored(path: Path | None) -> set[str]:
    if path is None or not path.is_file():
        return set()
    ignored: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            ignored.add(line.upper())
    return ignored


def evaluate(report: dict, ignored: set[str]) -> tuple[list[str], list[str]]:
    """Return (blocking, informational) message lists."""
    blocking: list[str] = []
    info: list[str] = []
    for dep in report.get("dependencies", []):
        for vuln in dep.get("vulns", []) or []:
            ids = {str(vuln.get("id", "")).upper(), *(str(a).upper() for a in vuln.get("aliases", []) or [])}
            ids.discard("")
            label = f"{dep.get('name')}=={dep.get('version')}: {vuln.get('id')} (fix: {', '.join(vuln.get('fix_versions') or []) or 'none'})"
            if ids & ignored:
                info.append(f"ignored  {label}")
            elif vuln.get("fix_versions"):
                blocking.append(label)
            else:
                info.append(f"no-fix   {label}")
    return blocking, info


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="pip-audit JSON output")
    parser.add_argument("--ignore-file", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"::error::cannot read pip-audit report {args.report}: {exc}", file=sys.stderr)
        return 2

    blocking, info = evaluate(report, load_ignored(args.ignore_file))
    for line in info:
        print(line)
    for line in blocking:
        print(f"::error::fixable vulnerability {line}")
    if blocking:
        print(f"{len(blocking)} fixable vulnerabilities - upgrade, or add the advisory id to the ignore file with a reason.")
        return 1
    print("pip-audit: no fixable vulnerabilities.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
