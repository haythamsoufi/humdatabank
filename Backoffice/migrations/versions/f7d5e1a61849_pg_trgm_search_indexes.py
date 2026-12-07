"""pg_trgm extension + GIN trigram indexes for leading-wildcard ILIKE search (DB-12)

Revision ID: f7d5e1a61849
Revises: e6c4d0f50738
Create Date: 2026-12-06 10:40:00.000000

`col ILIKE '%term%'` cannot use a btree index and seq-scans the table. A GIN index with
`gin_trgm_ops` serves it. Only columns that production code searches with a leading wildcard
(`safe_ilike_pattern` / `%term%`) on tables that can grow large are indexed:

* `indicator_bank(name, definition)`  - indicator search (bank_service, forms_api, AI tools)
* `"user"(email, name)`              - every admin/user picker and notification audience search
* `ai_documents(title, filename)`    - document library / catalogue search
* `submitted_document(filename)`     - admin document search
* `form_item(label)`                 - template builder / AI form retrieval

Deliberately NOT indexed (see docs/runbooks/data/migration-policy.md): `ai_document_chunks.content`
(a trigram index would be several GB - the keyword search should use the existing
`idx_ai_document_chunk_content_fts` full-text index instead), and the append-only log tables
(`user_activity_log`, `admin_action_log`, `notification`) where trigram maintenance would tax
the hottest write paths.

`CREATE EXTENSION IF NOT EXISTS pg_trgm` is attempted like pgvector, but a missing contrib
package or insufficient privilege (managed Postgres may need the extension allow-listed first, e.g.
`azure.extensions`) only logs a warning and skips the indexes: search keeps working, just
without the speed-up. The revision is then still stamped, so create the extension as a privileged
user and run the CREATE INDEX CONCURRENTLY statements listed in
docs/runbooks/data/migration-policy.md (section "pg_trgm").

Downgrade drops the indexes; the extension is left installed (other objects may depend on it).
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "f7d5e1a61849"
down_revision = "e6c4d0f50738"
branch_labels = None
depends_on = None

# --- ws5 ddl helpers: keep this block byte-identical in every ws5 migration (enforced by tests) ---
import contextlib
import logging
import os
import time

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

_log = logging.getLogger("alembic.runtime.migration.ws5")
_LOCK_TIMEOUT = "5s"
_LOCK_RETRIES = 6
_LOCK_BACKOFF_SECONDS = 5
_CONFDELTYPE = {None: "a", "NO ACTION": "a", "RESTRICT": "r", "CASCADE": "c", "SET NULL": "n"}


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _offline():
    return op.get_context().as_sql


def _scalar(sql, **params):
    return op.get_bind().execute(text(sql), params).scalar()


def _table_exists(table):
    return _offline() or bool(_scalar("SELECT to_regclass(:n) IS NOT NULL", n=_q(table)))


def _column_exists(table, column):
    return _offline() or bool(
        _scalar(
            "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(:t) "
            "AND attname = :c AND attnum > 0 AND NOT attisdropped)",
            t=_q(table),
            c=column,
        )
    )


def _column_not_null(table, column):
    return bool(
        _scalar(
            "SELECT COALESCE((SELECT attnotnull FROM pg_attribute WHERE attrelid = to_regclass(:t) "
            "AND attname = :c AND attnum > 0 AND NOT attisdropped), false)",
            t=_q(table),
            c=column,
        )
    )


def _exec(sql):
    """Run one DDL statement; retry when lock_timeout fires (SQLSTATE 55P03)."""
    if _offline():
        op.execute(sql)
        return
    for attempt in range(1, _LOCK_RETRIES + 1):
        try:
            op.execute(sql)
            return
        except DBAPIError as exc:
            if getattr(exc.orig, "pgcode", None) != "55P03" or attempt == _LOCK_RETRIES:
                raise
            _log.warning(
                "lock_timeout while running %r (attempt %s/%s); retrying in %ss",
                sql[:120], attempt, _LOCK_RETRIES, _LOCK_BACKOFF_SECONDS,
            )
            time.sleep(_LOCK_BACKOFF_SECONDS)


@contextlib.contextmanager
def _ddl_session():
    """Autocommit block with a short lock_timeout and no statement_timeout.

    NOTE: Alembic commits everything that ran before the block (see
    docs/runbooks/data/migration-policy.md). Every statement run inside is idempotent.
    """
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '%s'" % _LOCK_TIMEOUT)
        op.execute("SET statement_timeout = 0")
        try:
            yield
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET lock_timeout")


def _index_state(name):
    """None when the index does not exist, else pg_index.indisvalid."""
    return _scalar(
        "SELECT i.indisvalid FROM pg_index i WHERE i.indexrelid = to_regclass(:n)", n=_q(name)
    )


def _create_index_concurrently(name, table, columns, using=None, opclass=None, with_sql=None):
    """CREATE INDEX CONCURRENTLY IF NOT EXISTS; skips missing tables/columns, repairs invalid leftovers."""
    if not _offline():
        if not _table_exists(table):
            _log.info("skip index %s: table %s does not exist", name, table)
            return
        missing = [c for c in columns if not _column_exists(table, c)]
        if missing:
            _log.warning("skip index %s: %s has no column(s) %s", name, table, missing)
            return
        state = _index_state(name)
        if state:
            return
        if state is False:
            _log.warning("index %s is INVALID (interrupted earlier build); dropping and recreating", name)
            _exec("DROP INDEX CONCURRENTLY IF EXISTS %s" % _q(name))
    cols_sql = ", ".join(_q(c) + (" " + opclass if opclass else "") for c in columns)
    using_sql = " USING %s" % using if using else ""
    with_clause = " WITH (%s)" % with_sql if with_sql else ""
    _exec(
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS %s ON %s%s (%s)%s"
        % (_q(name), _q(table), using_sql, cols_sql, with_clause)
    )


def _drop_index_concurrently(name):
    _exec("DROP INDEX CONCURRENTLY IF EXISTS %s" % _q(name))


def _validate_fk(table, name):
    if os.environ.get("ALEMBIC_DEFER_FK_VALIDATE") == "1":
        _log.warning(
            "FK validation deferred - run later: ALTER TABLE %s VALIDATE CONSTRAINT %s;",
            _q(table), _q(name),
        )
        return
    _exec("ALTER TABLE %s VALIDATE CONSTRAINT %s" % (_q(table), _q(name)))


def _set_fk_ondelete(table, column, ref_table, ref_column, action):
    """Make the single-column FK table.column -> ref_table.ref_column use ``action``.

    action is 'CASCADE', 'SET NULL' or None (NO ACTION). The real constraint name is looked up
    in pg_constraint; the swap is one ALTER TABLE (DROP + ADD ... NOT VALID) followed by
    VALIDATE CONSTRAINT, which only takes SHARE UPDATE EXCLUSIVE. Idempotent.
    """
    clause = " ON DELETE %s" % action if action else ""
    default_name = "%s_%s_fkey" % (table, column)
    if action == "SET NULL":
        if _offline() or _column_not_null(table, column):
            _log.warning("%s.%s is NOT NULL but ON DELETE SET NULL needs it nullable; dropping NOT NULL", table, column)
            _exec("ALTER TABLE %s ALTER COLUMN %s DROP NOT NULL" % (_q(table), _q(column)))
    if _offline():
        names = [default_name]
    else:
        if not (_table_exists(table) and _table_exists(ref_table) and _column_exists(table, column)):
            _log.info("skip FK %s.%s: table/column missing", table, column)
            return
        rows = op.get_bind().execute(
            text(
                "SELECT c.conname, c.confdeltype, c.convalidated FROM pg_constraint c "
                "WHERE c.contype = 'f' AND c.conrelid = to_regclass(:t) AND cardinality(c.conkey) = 1 "
                "AND (SELECT a.attname FROM pg_attribute a WHERE a.attrelid = c.conrelid "
                "AND a.attnum = c.conkey[1]) = :c ORDER BY c.conname"
            ),
            {"t": _q(table), "c": column},
        ).fetchall()
        if len(rows) == 1 and rows[0].confdeltype == _CONFDELTYPE[action]:
            if not rows[0].convalidated:
                _validate_fk(table, rows[0].conname)
            return
        names = [r.conname for r in rows] or [default_name]
    drops = ", ".join("DROP CONSTRAINT IF EXISTS %s" % _q(n) for n in names)
    _exec(
        "ALTER TABLE %s %s, ADD CONSTRAINT %s FOREIGN KEY (%s) REFERENCES %s (%s)%s NOT VALID"
        % (_q(table), drops, _q(names[0]), _q(column), _q(ref_table), _q(ref_column), clause)
    )
    _validate_fk(table, names[0])


# --- end ws5 ddl helpers ---

# (index name, table, column) - kept in sync with app/models by tests/unit/test_ws5a_schema_policy.py
TRGM_INDEXES = (
    ("ix_indicator_bank_name_trgm", "indicator_bank", "name"),
    ("ix_indicator_bank_definition_trgm", "indicator_bank", "definition"),
    ("ix_user_email_trgm", "user", "email"),
    ("ix_user_name_trgm", "user", "name"),
    ("ix_ai_documents_title_trgm", "ai_documents", "title"),
    ("ix_ai_documents_filename_trgm", "ai_documents", "filename"),
    ("ix_submitted_doc_filename_trgm", "submitted_document", "filename"),
    ("ix_form_item_label_trgm", "form_item", "label"),
)


def _ensure_pg_trgm():
    if _offline():
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        return True
    if _scalar("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')"):
        return True
    if not _scalar("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm')"):
        _log.warning("pg_trgm is not available on this server (install postgresql-contrib); skipping trigram indexes")
        return False
    try:
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        return True
    except DBAPIError as exc:
        _log.warning(
            "could not CREATE EXTENSION pg_trgm (%s); allow-list/create it as a privileged user, "
            "then create the trigram indexes listed in the migration-policy runbook. Skipping trigram indexes.",
            str(exc.orig).strip().splitlines()[0] if exc.orig else exc,
        )
        return False


def upgrade():
    with _ddl_session():
        if not _ensure_pg_trgm():
            return
        for name, table, column in TRGM_INDEXES:
            _create_index_concurrently(name, table, [column], using="gin", opclass="gin_trgm_ops")


def downgrade():
    with _ddl_session():
        for name, _table, _column in TRGM_INDEXES:
            _drop_index_concurrently(name)
        # pg_trgm itself is intentionally left installed.
