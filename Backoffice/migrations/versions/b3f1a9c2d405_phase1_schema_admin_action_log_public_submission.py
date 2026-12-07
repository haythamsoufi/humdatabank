"""phase-1 schema: admin_action_log tombstoning + public_submission review/abuse columns

Revision ID: b3f1a9c2d405
Revises: rename_emergency_operations_monitoring
Create Date: 2026-12-06 10:00:00.000000

Schema requested by the Phase-1 remediation workstreams (WS4A user lifecycle, public submissions):

* ``admin_action_log.admin_user_id`` becomes NULLABLE with ``ON DELETE SET NULL`` so the audit
  trail survives user deletion/anonymisation.
* ``admin_action_log.actor_email_snapshot`` / ``actor_name_snapshot`` (String(255), NULL) keep who
  acted after the user row is gone.
* ``public_submission``: ``reviewed_by_user_id`` (FK ``user.id`` SET NULL), ``reviewed_at``,
  ``client_ip_hash`` (String(64), sha-256 hex), ``upload_bytes`` (BigInteger NOT NULL DEFAULT 0).

Safety: every statement is idempotent (``ADD COLUMN IF NOT EXISTS``, FK looked up by real name),
runs in an autocommit block under ``lock_timeout`` (retrying on lock contention), and ADD COLUMN
(nullable or constant default, PG >= 11) is metadata-only. The new FKs are added ``NOT VALID`` and
then validated. Indexes for the new columns are created concurrently in e6c4d0f50738.

Downgrade drops the added columns (data in them is lost). Restoring NOT NULL on
``admin_action_log.admin_user_id`` is refused when tombstoned (NULL) audit rows exist, because the
only way to satisfy it would be to delete audit history.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "b3f1a9c2d405"
down_revision = "rename_emergency_operations_monitoring"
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


def upgrade():
    with _ddl_session():
        # --- admin_action_log -------------------------------------------------------------
        _exec("ALTER TABLE admin_action_log ADD COLUMN IF NOT EXISTS actor_email_snapshot VARCHAR(255)")
        _exec("ALTER TABLE admin_action_log ADD COLUMN IF NOT EXISTS actor_name_snapshot VARCHAR(255)")
        _exec("ALTER TABLE admin_action_log ALTER COLUMN admin_user_id DROP NOT NULL")
        _set_fk_ondelete("admin_action_log", "admin_user_id", "user", "id", "SET NULL")

        # --- public_submission ------------------------------------------------------------
        _exec("ALTER TABLE public_submission ADD COLUMN IF NOT EXISTS reviewed_by_user_id INTEGER")
        _exec("ALTER TABLE public_submission ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP WITHOUT TIME ZONE")
        _exec("ALTER TABLE public_submission ADD COLUMN IF NOT EXISTS client_ip_hash VARCHAR(64)")
        _exec(
            "ALTER TABLE public_submission "
            "ADD COLUMN IF NOT EXISTS upload_bytes BIGINT NOT NULL DEFAULT 0"
        )
        if _offline() or _column_not_null("public_submission", "upload_bytes") is False:
            # Column pre-existed as nullable (e.g. created from the model): converge on NOT NULL.
            _exec("UPDATE public_submission SET upload_bytes = 0 WHERE upload_bytes IS NULL")
            _exec("ALTER TABLE public_submission ALTER COLUMN upload_bytes SET DEFAULT 0")
            _exec("ALTER TABLE public_submission ALTER COLUMN upload_bytes SET NOT NULL")
        _set_fk_ondelete("public_submission", "reviewed_by_user_id", "user", "id", "SET NULL")


def downgrade():
    with _ddl_session():
        _exec("ALTER TABLE public_submission DROP CONSTRAINT IF EXISTS public_submission_reviewed_by_user_id_fkey")
        _exec("ALTER TABLE public_submission DROP COLUMN IF EXISTS upload_bytes")
        _exec("ALTER TABLE public_submission DROP COLUMN IF EXISTS client_ip_hash")
        _exec("ALTER TABLE public_submission DROP COLUMN IF EXISTS reviewed_at")
        _exec("ALTER TABLE public_submission DROP COLUMN IF EXISTS reviewed_by_user_id")

        if not _offline():
            tombstoned = _scalar("SELECT count(*) FROM admin_action_log WHERE admin_user_id IS NULL")
            if tombstoned:
                raise RuntimeError(
                    "Cannot restore NOT NULL on admin_action_log.admin_user_id: %s tombstoned audit "
                    "rows exist. Re-attribute or archive them first; deleting audit history is not "
                    "done by a downgrade." % tombstoned
                )
        _set_fk_ondelete("admin_action_log", "admin_user_id", "user", "id", None)
        _exec("ALTER TABLE admin_action_log ALTER COLUMN admin_user_id SET NOT NULL")
        _exec("ALTER TABLE admin_action_log DROP COLUMN IF EXISTS actor_name_snapshot")
        _exec("ALTER TABLE admin_action_log DROP COLUMN IF EXISTS actor_email_snapshot")
