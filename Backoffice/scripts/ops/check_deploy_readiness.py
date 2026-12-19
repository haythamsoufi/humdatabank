#!/usr/bin/env python
"""Rehearse a production deploy on a scratch database and flag blockers.

The check never writes to production. A full run:

1. dumps production read-only, or copies a dump / the local database
2. restores that copy into ``hum_databank_deploy_check``
3. snapshots submission tables
4. applies the candidate revision's migrations
5. fails if submission rows changed or disappeared
6. boots the candidate app and opens real assignment pages

Run from ``Backoffice/``:

    python scripts/ops/check_deploy_readiness.py --quick --candidate origin/main
    python scripts/ops/check_deploy_readiness.py --from-prod --candidate origin/main
    python scripts/ops/check_deploy_readiness.py --dump ..\\prod_dump-postgres-YYYYMMDDHHMM-noai.sql
    python scripts/ops/check_deploy_readiness.py --from-local --candidate HEAD

Exit code 0 means READY (warnings allowed). Exit code 1 means NOT READY.
``--strict`` treats warnings as blockers. ``--candidate`` uses the committed
git tree, not uncommitted working-tree edits.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlparse

_SCRIPTS = Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from _bootstrap import setup_cli_paths

BACKOFFICE_ROOT, _ = setup_cli_paths(__file__)
REPO_ROOT = BACKOFFICE_ROOT.parent

SCRATCH_DB = "hum_databank_deploy_check"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
AI_DATA_TABLES = (
    "ai_document_chunks",
    "ai_embeddings",
    "indicator_bank_embeddings",
    "ai_term_concept_embeddings",
    "embed_content",
)
SUBMISSION_TABLES = (
    "form_data",
    "repeat_group_data",
    "repeat_group_instance",
    "dynamic_indicator_data",
    "dynamic_section_context",
)
CSRF_RE = re.compile(
    r'id=["\']login_csrf_token["\'][^>]*value=["\']([^"\']+)["\']'
    r'|name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)["\']'
    r'|value=["\']([^"\']+)["\'][^>]*name=["\']csrf_token["\']',
    re.IGNORECASE,
)
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class Finding:
    level: str
    code: str
    message: str
    detail: Any = None


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def add(self, level: str, code: str, message: str, detail: Any = None) -> None:
        self.findings.append(Finding(level, code, message, detail))

    def fail(self, code: str, message: str, detail: Any = None) -> None:
        self.add("fail", code, message, detail)

    def warn(self, code: str, message: str, detail: Any = None) -> None:
        self.add("warn", code, message, detail)

    def ok(self, code: str, message: str, detail: Any = None) -> None:
        self.add("pass", code, message, detail)

    def info(self, code: str, message: str, detail: Any = None) -> None:
        self.add("info", code, message, detail)

    @property
    def failed(self) -> bool:
        return any(item.level == "fail" for item in self.findings)

    @property
    def warned(self) -> bool:
        return any(item.level == "warn" for item in self.findings)


def parse_db_url(url: str) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in {"postgresql", "postgres", "postgresql+psycopg2"}:
        raise ValueError(f"Unsupported database URL scheme: {parsed.scheme}")
    database = (parsed.path or "").lstrip("/")
    if not database:
        raise ValueError("Database URL is missing a database name")
    return {
        "host": parsed.hostname or "",
        "port": parsed.port or 5432,
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "database": database,
    }


def build_db_url(parts: dict[str, Any], database: str | None = None) -> str:
    user = quote(parts["user"], safe="")
    password = quote(parts["password"], safe="")
    auth = f"{user}:{password}@" if user else ""
    db_name = database or parts["database"]
    return f"postgresql://{auth}{parts['host']}:{parts['port']}/{db_name}"


def read_dotenv_map(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key] = value
    return values


def env_or_dotenv(name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    return read_dotenv_map(BACKOFFICE_ROOT / ".env").get(name)


def is_loopback_host(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def assert_scratch_database(name: str) -> None:
    if name != SCRATCH_DB:
        raise ValueError(f"Refusing to use {name!r}; scratch database must be {SCRATCH_DB}")


def assert_prod_source(parts: dict[str, Any]) -> None:
    host = parts["host"].strip().lower()
    if is_loopback_host(host) or host == "db":
        raise ValueError(
            f"PROD_DATABASE_URL points at {parts['host']}, which is not production."
        )


def quote_ident(name: str) -> str:
    if not IDENT_RE.match(name):
        raise ValueError(f"Refusing unsafe SQL identifier: {name!r}")
    return f'"{name}"'


def find_pg_tool(name: str) -> str:
    exe = f"{name}.exe" if os.name == "nt" else name
    for version in ("17", "16", "15"):
        candidate = Path(rf"C:\Program Files\PostgreSQL\{version}\bin") / exe
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name) or shutil.which(exe)
    if found:
        return found
    raise FileNotFoundError(
        f"{name} not found. Install the PostgreSQL client tools and retry."
    )


def dump_is_custom_format(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(5) == b"PGDMP"


def run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    log_path: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        env=merged,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if log_path:
        log_path.write_text(
            (result.stdout or "") + (result.stderr or ""),
            encoding="utf-8",
        )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"{Path(args[0]).name} failed with exit {result.returncode}"
            + (f": {detail[-800:]}" if detail else "")
        )
    return result


def git_output(args: list[str]) -> str:
    result = run_cmd(["git", *args], cwd=REPO_ROOT)
    return (result.stdout or "").strip()


def resolve_candidate(ref: str) -> tuple[str, str]:
    sha = git_output(["rev-parse", "--verify", ref])
    return ref, sha


def connect(parts: dict[str, Any], database: str | None = None):
    import psycopg2

    return psycopg2.connect(
        host=parts["host"],
        port=parts["port"],
        dbname=database or parts["database"],
        user=parts["user"],
        password=parts["password"],
    )


def recreate_scratch_database(local_parts: dict[str, Any]) -> None:
    assert_scratch_database(SCRATCH_DB)
    if not is_loopback_host(local_parts["host"]):
        raise ValueError("Scratch restore is limited to a loopback PostgreSQL server.")
    admin = connect(local_parts, "postgres")
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (SCRATCH_DB,),
            )
            cur.execute(f"DROP DATABASE IF EXISTS {quote_ident(SCRATCH_DB)}")
            cur.execute(
                f"CREATE DATABASE {quote_ident(SCRATCH_DB)} OWNER {quote_ident(local_parts['user'])}"
            )
    finally:
        admin.close()


def drop_scratch_database(local_parts: dict[str, Any]) -> None:
    assert_scratch_database(SCRATCH_DB)
    admin = connect(local_parts, "postgres")
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (SCRATCH_DB,),
            )
            cur.execute(f"DROP DATABASE IF EXISTS {quote_ident(SCRATCH_DB)}")
    finally:
        admin.close()


def dump_database(
    parts: dict[str, Any],
    dest: Path,
    *,
    exclude_ai_data: bool,
    ssl: bool,
) -> None:
    pg_dump = find_pg_tool("pg_dump")
    args = [
        pg_dump,
        f"--host={parts['host']}",
        f"--port={parts['port']}",
        f"--username={parts['user']}",
        f"--dbname={parts['database']}",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        f"--file={dest}",
    ]
    if exclude_ai_data:
        for table in AI_DATA_TABLES:
            args.append(f"--exclude-table-data=public.{table}")
    env = {"PGPASSWORD": parts["password"]}
    if ssl:
        env["PGSSLMODE"] = "require"
    run_cmd(args, env=env)


def restore_dump(local_parts: dict[str, Any], dump_path: Path) -> None:
    env = {"PGPASSWORD": local_parts["password"]}
    if dump_is_custom_format(dump_path):
        pg_restore = find_pg_tool("pg_restore")
        result = run_cmd(
            [
                pg_restore,
                f"--host={local_parts['host']}",
                f"--port={local_parts['port']}",
                f"--username={local_parts['user']}",
                f"--dbname={SCRATCH_DB}",
                "--no-owner",
                "--no-privileges",
                str(dump_path),
            ],
            env=env,
            check=False,
        )
        # pg_restore returns 1 for warnings such as already-existing comments.
        if result.returncode not in (0, 1):
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"pg_restore failed with exit {result.returncode}: {detail[-800:]}"
            )
        return
    psql = find_pg_tool("psql")
    run_cmd(
        [
            psql,
            f"--host={local_parts['host']}",
            f"--port={local_parts['port']}",
            f"--username={local_parts['user']}",
            f"--dbname={SCRATCH_DB}",
            "--set=ON_ERROR_STOP=1",
            f"--file={dump_path}",
        ],
        env=env,
    )


def table_columns(cur, table: str) -> list[str]:
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = %s
        ORDER BY ordinal_position
        """,
        (table,),
    )
    return [row[0] for row in cur.fetchall()]


def list_public_tables(cur) -> list[str]:
    cur.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
        ORDER BY table_name
        """
    )
    return [row[0] for row in cur.fetchall()]


def hash_table(conn, table: str, columns: list[str]) -> dict[str, Any]:
    from psycopg2 import sql

    if not columns:
        return {"count": 0, "hash": None, "columns": []}
    order_col = "id" if "id" in columns else columns[0]
    query = sql.SQL("SELECT {fields} FROM {table} ORDER BY {order_col}").format(
        fields=sql.SQL(", ").join(sql.Identifier(col) for col in columns),
        table=sql.Identifier(table),
        order_col=sql.Identifier(order_col),
    )
    digest = hashlib.md5()
    count = 0
    cursor_name = "deploy_hash_" + hashlib.md5(table.encode("utf-8")).hexdigest()[:16]
    with conn.cursor(name=cursor_name) as cur:
        cur.itersize = 1000
        cur.execute(query)
        for row in cur:
            count += 1
            encoded = "\x1e".join("\\N" if value is None else str(value) for value in row)
            digest.update(encoded.encode("utf-8", errors="replace"))
            digest.update(b"\x1f")
    return {
        "count": count,
        "hash": digest.hexdigest() if count else None,
        "columns": columns,
    }


def snapshot_database(parts: dict[str, Any]) -> dict[str, Any]:
    conn = connect(parts, SCRATCH_DB)
    try:
        with conn.cursor() as cur:
            table_names = list_public_tables(cur)
            columns_by_table = {table: table_columns(cur, table) for table in table_names}
            cur.execute("SELECT version_num FROM alembic_version")
            heads = [row[0] for row in cur.fetchall()]
        tables = {
            table: hash_table(conn, table, columns_by_table[table])
            for table in table_names
        }
        return {"alembic_heads": heads, "tables": tables}
    finally:
        conn.close()


def hash_table_columns(parts: dict[str, Any], table: str, columns: list[str]) -> dict[str, Any]:
    conn = connect(parts, SCRATCH_DB)
    try:
        return hash_table(conn, table, columns)
    finally:
        conn.close()


def compare_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    rehash_after=None,
) -> list[Finding]:
    findings: list[Finding] = []
    before_tables = before.get("tables") or {}
    after_tables = after.get("tables") or {}

    for table in SUBMISSION_TABLES:
        left = before_tables.get(table)
        right = after_tables.get(table)
        if left is None and right is None:
            findings.append(Finding("info", f"{table}_absent", f"{table} is absent on both sides"))
            continue
        if left is None or right is None:
            findings.append(
                Finding("fail", f"{table}_missing", f"{table} disappeared or appeared during upgrade")
            )
            continue
        dropped_cols = [col for col in left["columns"] if col not in set(right["columns"])]
        if dropped_cols:
            findings.append(
                Finding(
                    "fail",
                    f"{table}_columns_dropped",
                    f"{table} dropped columns: {', '.join(dropped_cols)}",
                )
            )
            continue
        if left["count"] != right["count"]:
            findings.append(
                Finding(
                    "fail",
                    f"{table}_count",
                    f"{table} row count changed {left['count']} -> {right['count']}",
                )
            )
            continue
        if left["columns"] == right["columns"]:
            if left["hash"] != right["hash"]:
                findings.append(
                    Finding("fail", f"{table}_hash", f"{table} row content changed")
                )
            else:
                findings.append(
                    Finding("pass", f"{table}_unchanged", f"{table} unchanged ({left['count']} rows)")
                )
            continue
        if rehash_after is None:
            findings.append(
                Finding(
                    "fail",
                    f"{table}_columns",
                    f"{table} columns changed and shared-column content could not be rechecked",
                )
            )
            continue
        shared = list(left["columns"])
        rehashed = rehash_after(table, shared)
        if rehashed["count"] != left["count"] or rehashed["hash"] != left["hash"]:
            findings.append(
                Finding(
                    "fail",
                    f"{table}_hash",
                    f"{table} shared-column content changed after new columns were added",
                )
            )
        else:
            findings.append(
                Finding(
                    "pass",
                    f"{table}_unchanged",
                    f"{table} shared columns unchanged ({left['count']} rows); new columns added",
                )
            )

    dropped = sorted(set(before_tables) - set(after_tables))
    added = sorted(set(after_tables) - set(before_tables))
    for table in dropped:
        count = before_tables[table]["count"]
        if table in SUBMISSION_TABLES:
            continue
        if count:
            findings.append(
                Finding("fail", "table_dropped_with_rows", f"Dropped {table} which had {count} rows")
            )
        else:
            findings.append(Finding("warn", "empty_table_dropped", f"Dropped empty table {table}"))
    for table in added:
        findings.append(
            Finding(
                "info",
                "table_added",
                f"Added table {table} ({after_tables[table]['count']} rows)",
            )
        )

    for table, left in before_tables.items():
        right = after_tables.get(table)
        if right is None or table in SUBMISSION_TABLES:
            continue
        if right["count"] < left["count"]:
            findings.append(
                Finding(
                    "fail",
                    "row_loss",
                    f"{table} lost rows {left['count']} -> {right['count']}",
                )
            )
        elif left["hash"] != right["hash"] or left["columns"] != right["columns"]:
            findings.append(
                Finding(
                    "warn",
                    "table_changed",
                    f"{table} changed ({left['count']} -> {right['count']} rows)",
                )
            )
    return findings


def load_candidate_process_env(database_url: str, candidate_backoffice: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key, value in read_dotenv_map(BACKOFFICE_ROOT / ".env").items():
        env.setdefault(key, value)
    env.update(
        {
            "DATABASE_URL": database_url,
            # DevelopmentConfig prefers DEV_DATABASE_URL when it is set.
            "DEV_DATABASE_URL": database_url,
            "FLASK_APP": "run.py",
            "FLASK_CONFIG": "development",
            "FLASK_USE_RELOADER": "false",
            "DEBUG": "true",
            "SESSION_COOKIE_SECURE": "false",
            "PYTHONPATH": str(candidate_backoffice),
        }
    )
    return env


def run_candidate_python(
    candidate_backoffice: Path,
    args: list[str],
    *,
    database_url: str,
    log_path: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return run_cmd(
        [sys.executable, *args],
        cwd=candidate_backoffice,
        env=load_candidate_process_env(database_url, candidate_backoffice),
        log_path=log_path,
        check=check,
    )


def add_worktree(sha: str, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    run_cmd(["git", "worktree", "add", "--detach", str(dest), sha], cwd=REPO_ROOT)


def remove_worktree(dest: Path) -> None:
    run_cmd(["git", "worktree", "remove", "--force", str(dest)], cwd=REPO_ROOT, check=False)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)


def pick_assignment_ids(parts: dict[str, Any], limit: int = 6) -> list[int]:
    conn = connect(parts, SCRATCH_DB)
    ids: list[int] = []
    try:
        with conn.cursor() as cur:
            queries = [
                """
                SELECT aes.id
                FROM assignment_entity_status aes
                WHERE EXISTS (
                    SELECT 1 FROM form_data fd
                    WHERE fd.assignment_entity_status_id = aes.id
                )
                ORDER BY aes.id DESC
                LIMIT 3
                """,
                """
                SELECT assignment_entity_status_id
                FROM repeat_group_instance
                WHERE assignment_entity_status_id IS NOT NULL
                ORDER BY assignment_entity_status_id DESC
                LIMIT 1
                """,
                """
                SELECT assignment_entity_status_id
                FROM dynamic_indicator_data
                WHERE assignment_entity_status_id IS NOT NULL
                ORDER BY assignment_entity_status_id DESC
                LIMIT 1
                """,
                """
                SELECT aes.id
                FROM assignment_entity_status aes
                JOIN assigned_form af ON af.id = aes.assigned_form_id
                WHERE af.template_id = 21
                  AND EXISTS (
                    SELECT 1 FROM form_data fd
                    WHERE fd.assignment_entity_status_id = aes.id
                  )
                ORDER BY aes.id DESC
                LIMIT 1
                """,
            ]
            for sql in queries:
                try:
                    cur.execute(sql)
                except Exception:
                    conn.rollback()
                    continue
                for (aes_id,) in cur.fetchall():
                    if aes_id and int(aes_id) not in ids:
                        ids.append(int(aes_id))
                if len(ids) >= limit:
                    break
    finally:
        conn.close()
    return ids[:limit]


def extract_csrf(html: str) -> str:
    match = CSRF_RE.search(html)
    if not match:
        raise RuntimeError("Login page did not include a CSRF token")
    return next(group for group in match.groups() if group)


def looks_like_login_page(url: str, body: str) -> bool:
    return "/login" in url or 'id="loginForm"' in body or "id='loginForm'" in body


def stop_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            text=True,
        )
        return
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def smoke_candidate_app(
    report: Report,
    *,
    candidate_backoffice: Path,
    database_url: str,
    local_parts: dict[str, Any],
    artifact_dir: Path,
    port: int,
) -> None:
    import http.cookiejar
    import urllib.error
    import urllib.parse
    import urllib.request

    env = load_candidate_process_env(database_url, candidate_backoffice)
    env["PORT"] = str(port)
    log_path = artifact_dir / "server.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "run.py"],
        cwd=str(candidate_backoffice),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    class LoopbackCookiePolicy(http.cookiejar.DefaultCookiePolicy):
        def return_ok_secure(self, cookie, request):
            # Chrome treats http://127.0.0.1 as a secure context; CookieJar does not.
            return True

    jar = http.cookiejar.CookieJar(policy=LoopbackCookiePolicy())
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def fetch(url: str, data: bytes | None = None, timeout: int = 60) -> tuple[int, str, str]:
        request = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": "deploy-readiness-check"},
        )
        try:
            handle = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            return exc.code, exc.geturl(), body
        try:
            body = handle.read().decode("utf-8", errors="replace")
            return handle.status, handle.geturl(), body
        finally:
            handle.close()

    try:
        deadline = time.time() + 90
        last_error = "no response"
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                last_error = f"server exited with {proc.returncode}"
                break
            try:
                status, _url, _body = fetch(f"{base_url}/health/ready", timeout=5)
                if status == 200:
                    ready = True
                    break
                last_error = f"HTTP {status}"
            except Exception as exc:
                last_error = str(exc)
            time.sleep(1)
        if not ready:
            report.fail("health_ready", f"{base_url}/health/ready did not become ready: {last_error}")
            return
        report.ok("health_ready", f"{base_url}/health/ready returned 200")

        status, _url, login_html = fetch(f"{base_url}/login")
        if status != 200:
            report.fail("login_page", f"/login returned HTTP {status}")
            return
        report.ok("login_page", "/login returned 200")

        csrf = extract_csrf(login_html)
        payload = urllib.parse.urlencode(
            {"csrf_token": csrf, "preset": "sys_manager"}
        ).encode("utf-8")
        login_status, login_url, login_body = fetch(
            f"{base_url}/login/dev-act-as", data=payload, timeout=30
        )
        if looks_like_login_page(login_url, login_body):
            report.fail("smoke_login", "Could not act as the local system manager on the scratch app")
            return
        report.ok("smoke_login", "Signed in as the local system manager")

        for path in ("/static/css/output.css", "/static/js/forms/main.js"):
            asset_status, _asset_url, _asset_body = fetch(f"{base_url}{path}", timeout=20)
            if asset_status == 200:
                report.ok("static_asset", f"{path} returned 200")
            else:
                report.fail("static_asset", f"{path} returned HTTP {asset_status}")

        assignment_ids = pick_assignment_ids(local_parts)
        if not assignment_ids:
            report.warn("no_assignments", "No assignment with saved answers was found to open")
        for aes_id in assignment_ids:
            path = f"/assignment/{aes_id}"
            page_status, page_url, body = fetch(f"{base_url}{path}", timeout=90)
            if looks_like_login_page(page_url, body):
                report.fail("assignment_open", f"{path} redirected to login")
            elif page_status == 200 and "Traceback" not in body:
                report.ok("assignment_open", f"{path} returned 200")
            else:
                report.fail("assignment_open", f"{path} returned HTTP {page_status}")

            boot_path = f"/api/forms/assignment/{aes_id}/entry-bootstrap"
            boot_status, boot_url, boot_body = fetch(f"{base_url}{boot_path}", timeout=90)
            if looks_like_login_page(boot_url, boot_body):
                report.fail("entry_bootstrap", f"{boot_path} redirected to login")
            elif boot_status == 200:
                report.ok("entry_bootstrap", f"{boot_path} returned 200")
            else:
                report.fail("entry_bootstrap", f"{boot_path} returned HTTP {boot_status}")
    finally:
        stop_process(proc)
        log_file.close()
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        if "Traceback (most recent call last)" in log_text or "ImportError" in log_text:
            report.fail("server_log", "Candidate app log contains a traceback or import error", str(log_path))
        elif log_path.is_file():
            report.ok("server_log", "Candidate app log has no traceback")


def render_report(report: Report) -> str:
    if report.failed:
        verdict = "NOT READY"
    elif report.warned:
        verdict = "READY WITH WARNINGS"
    else:
        verdict = "READY"
    lines = [f"DEPLOY READINESS: {verdict}", ""]
    for key, value in report.meta.items():
        lines.append(f"{key}: {value}")
    if report.meta:
        lines.append("")
    for item in report.findings:
        lines.append(f"[{item.level.upper()}] {item.code}: {item.message}")
    return "\n".join(lines) + "\n"


def write_report(report: Report, artifact_dir: Path) -> None:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "report.txt").write_text(render_report(report), encoding="utf-8")
    payload = {
        "meta": report.meta,
        "findings": [item.__dict__ for item in report.findings],
        "verdict": (
            "NOT READY"
            if report.failed
            else "READY WITH WARNINGS"
            if report.warned
            else "READY"
        ),
    }
    (artifact_dir / "report.json").write_text(
        json.dumps(payload, indent=2, default=str), encoding="utf-8"
    )


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--from-prod", action="store_true", help="Read-only pg_dump of PROD_DATABASE_URL")
    source.add_argument("--dump", help="Existing dump to restore into the scratch database")
    source.add_argument("--from-local", action="store_true", help="Copy the current local DATABASE_URL database")
    parser.add_argument("--quick", action="store_true", help="Code and local preflight only; skip dump/restore/migrate rehearsal")
    parser.add_argument("--candidate", default="HEAD", help="Git ref to rehearse (default: HEAD)")
    parser.add_argument("--skip-smoke", action="store_true", help="Skip booting the candidate app")
    parser.add_argument("--keep", action="store_true", help="Keep the scratch database and worktree")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as blockers")
    parser.add_argument("--include-ai-data", action="store_true", help="Include AI chunk/embedding rows in the dump")
    parser.add_argument("--port", type=int, default=5055, help="Port for the candidate smoke server")
    parser.add_argument(
        "--artifact-dir",
        help="Directory for dump, logs, and report (default: instance/deploy_readiness/<timestamp>)",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def run_preflights(
    report: Report,
    *,
    candidate_backoffice: Path,
    database_url: str,
    artifact_dir: Path,
    label: str,
) -> None:
    for script, code in (
        ("scripts/ops/audit_item_types.py", "audit_item_types"),
        ("scripts/ops/check_data_submission_integrity.py", "submission_integrity"),
    ):
        result = run_candidate_python(
            candidate_backoffice,
            [script],
            database_url=database_url,
            log_path=artifact_dir / f"{code}.log",
            check=False,
        )
        if result.returncode == 0:
            report.ok(code, f"{script} passed {label}")
        else:
            report.fail(code, f"{script} failed {label}")


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    report = Report()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    artifact_dir = Path(args.artifact_dir) if args.artifact_dir else (
        BACKOFFICE_ROOT / "instance" / "deploy_readiness" / stamp
    )
    artifact_dir.mkdir(parents=True, exist_ok=True)
    worktree_dir = Path(tempfile.mkdtemp(prefix="deploy-readiness-"))
    report.meta["artifact_dir"] = str(artifact_dir)
    report.meta["worktree_dir"] = str(worktree_dir)
    report.meta["scratch_database"] = SCRATCH_DB
    local_parts: dict[str, Any] | None = None

    try:
        candidate_ref, candidate_sha = resolve_candidate(args.candidate)
        report.meta["candidate"] = f"{candidate_ref} ({candidate_sha[:10]})"
        report.ok("candidate_ref", f"Candidate {candidate_ref} resolves to {candidate_sha[:10]}")
    except Exception as exc:
        report.fail("candidate_ref", str(exc))
        write_report(report, artifact_dir)
        print(render_report(report), end="")
        return 1

    try:
        add_worktree(candidate_sha, worktree_dir)
        candidate_backoffice = worktree_dir / "Backoffice"
        if not (candidate_backoffice / "run.py").is_file():
            raise RuntimeError(f"Candidate worktree is missing Backoffice/run.py: {candidate_backoffice}")
        report.ok("candidate_worktree", f"Checked out {candidate_sha[:10]} into a temporary worktree")
    except Exception as exc:
        report.fail("candidate_worktree", str(exc))
        write_report(report, artifact_dir)
        print(render_report(report), end="")
        if not args.keep:
            remove_worktree(worktree_dir)
        return 1

    local_url = env_or_dotenv("DATABASE_URL") or "postgresql://app:app@127.0.0.1:5432/hum_databank"
    try:
        local_parts = parse_db_url(local_url)
        if not is_loopback_host(local_parts["host"]):
            raise ValueError("DATABASE_URL must point at a loopback PostgreSQL server for this check.")
        if local_parts["database"] == SCRATCH_DB:
            raise ValueError("DATABASE_URL already points at the scratch database.")
        report.ok("local_database", f"Local scratch host is {local_parts['host']}")
    except Exception as exc:
        report.fail("local_database", str(exc))
        write_report(report, artifact_dir)
        print(render_report(report), end="")
        if not args.keep:
            remove_worktree(worktree_dir)
        return 1

    scratch_url = build_db_url(local_parts, SCRATCH_DB)

    head_check = run_candidate_python(
        candidate_backoffice,
        ["scripts/ci/check_alembic_single_head.py"],
        database_url=scratch_url,
        log_path=artifact_dir / "alembic_head.log",
        check=False,
    )
    if head_check.returncode == 0:
        report.ok("alembic_head", "Candidate revision has a single Alembic head")
    else:
        report.fail("alembic_head", "Candidate revision does not have a single Alembic head")

    if args.quick:
        report.info("quick_mode", "Skipped dump, restore, migrate, and data diff")
        local_env_url = build_db_url(local_parts)
        run_preflights(
            report,
            candidate_backoffice=candidate_backoffice,
            database_url=local_env_url,
            artifact_dir=artifact_dir,
            label="on the current local database",
        )
        import_check = run_candidate_python(
            candidate_backoffice,
            ["-c", "from app import create_app; create_app(); print('imported')"],
            database_url=local_env_url,
            log_path=artifact_dir / "import.log",
            check=False,
        )
        if import_check.returncode == 0:
            report.ok("app_import", "Candidate app imported")
        else:
            report.fail("app_import", "Candidate app failed to import")
    else:
        if not (args.from_prod or args.dump or args.from_local):
            report.fail(
                "data_source",
                "Full rehearsal needs --from-prod, --dump, or --from-local. Use --quick for a code-only check.",
            )
        else:
            try:
                dump_path = artifact_dir / "source.dump"
                exclude_ai = not args.include_ai_data
                if args.from_prod:
                    prod_url = env_or_dotenv("PROD_DATABASE_URL")
                    if not prod_url:
                        raise RuntimeError("PROD_DATABASE_URL is not set in the environment or Backoffice/.env")
                    prod_parts = parse_db_url(prod_url)
                    assert_prod_source(prod_parts)
                    dump_database(prod_parts, dump_path, exclude_ai_data=exclude_ai, ssl=True)
                    report.ok("prod_dump", "Took a read-only production dump")
                elif args.dump:
                    dump_path = Path(args.dump).expanduser().resolve()
                    if not dump_path.is_file():
                        raise RuntimeError(f"Dump file not found: {dump_path}")
                    report.ok("dump_file", f"Using dump {dump_path}")
                else:
                    dump_database(local_parts, dump_path, exclude_ai_data=exclude_ai, ssl=False)
                    report.ok("local_dump", "Copied the current local database")

                recreate_scratch_database(local_parts)
                restore_dump(local_parts, dump_path)
                report.ok("scratch_restore", f"Restored into {SCRATCH_DB}")

                run_preflights(
                    report,
                    candidate_backoffice=candidate_backoffice,
                    database_url=scratch_url,
                    artifact_dir=artifact_dir,
                    label="on the restored copy",
                )

                before = snapshot_database(local_parts)
                (artifact_dir / "snapshot_before.json").write_text(
                    json.dumps(before, indent=2), encoding="utf-8"
                )
                report.meta["baseline_alembic"] = ", ".join(before.get("alembic_heads") or [])

                upgrade = run_candidate_python(
                    candidate_backoffice,
                    ["-m", "flask", "db", "upgrade"],
                    database_url=scratch_url,
                    log_path=artifact_dir / "flask_db_upgrade.log",
                    check=False,
                )
                if upgrade.returncode == 0:
                    report.ok("migrate", "flask db upgrade succeeded on the scratch copy")
                else:
                    report.fail("migrate", "flask db upgrade failed on the scratch copy")

                after = snapshot_database(local_parts)
                (artifact_dir / "snapshot_after.json").write_text(
                    json.dumps(after, indent=2), encoding="utf-8"
                )
                report.meta["after_alembic"] = ", ".join(after.get("alembic_heads") or [])
                report.findings.extend(
                    compare_snapshots(
                        before,
                        after,
                        rehash_after=lambda table, columns: hash_table_columns(
                            local_parts, table, columns
                        ),
                    )
                )

                import_check = run_candidate_python(
                    candidate_backoffice,
                    ["-c", "from app import create_app; create_app(); print('imported')"],
                    database_url=scratch_url,
                    log_path=artifact_dir / "import.log",
                    check=False,
                )
                if import_check.returncode == 0:
                    report.ok("app_import", "Candidate app imported against the migrated scratch copy")
                else:
                    report.fail("app_import", "Candidate app failed to import against the migrated scratch copy")

                if not args.skip_smoke and upgrade.returncode == 0:
                    smoke_candidate_app(
                        report,
                        candidate_backoffice=candidate_backoffice,
                        database_url=scratch_url,
                        local_parts=local_parts,
                        artifact_dir=artifact_dir,
                        port=args.port,
                    )
                elif args.skip_smoke:
                    report.info("smoke_skipped", "Skipped candidate app smoke")
            except Exception as exc:
                report.fail("rehearsal", str(exc))

    if not args.keep:
        remove_worktree(worktree_dir)
        if not args.quick and local_parts is not None:
            try:
                drop_scratch_database(local_parts)
            except Exception as exc:
                report.warn("scratch_cleanup", f"Could not drop {SCRATCH_DB}: {exc}")

    write_report(report, artifact_dir)
    print(render_report(report), end="")
    print(f"Report: {artifact_dir / 'report.txt'}")
    if report.failed or (args.strict and report.warned):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
