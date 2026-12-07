"""pgvector: guarded HNSW indexes + ai_embeddings(model, dimensions) btree (F3 / AI-7 / AI-14b)

Revision ID: a8e6f2b7295a
Revises: f7d5e1a61849
Create Date: 2026-12-06 10:50:00.000000

`migrate_ivfflat_to_hnsw` already replaced the IVFFlat indexes with HNSW on databases that ran
it, but (a) it swallowed failures and fell back to blocking builds, (b) the models still declared
IVFFlat, and (c) the application now tunes `hnsw.ef_search` (`AI_VECTOR_EF_SEARCH`) for
every query. This revision makes sure the HNSW indexes really exist:

* skipped with a log line when the `vector` extension is missing or older than 0.5.0 (HNSW
  needs pgvector >= 0.5; `hnsw.ef_search` is silently ignored on IVFFlat, so recall is then
  governed by `ivfflat.probes` instead);
* otherwise `CREATE INDEX CONCURRENTLY IF NOT EXISTS` for `idx_ai_embeddings_vector_cosine_hnsw`,
  `idx_indicator_bank_embeddings_vector_cosine_hnsw` and
  `idx_ai_term_concept_embeddings_vector_cosine_hnsw` (m=16, ef_construction=64, cosine);
  an INVALID leftover is rebuilt;
* a leftover IVFFlat index is never dropped automatically - the planner may pick either, and
  dropping is a manual, reviewed step (a warning with the exact `DROP INDEX CONCURRENTLY` is
  logged);
* creates the btree `ix_ai_embeddings_model_dimensions` used when filtering embeddings by
  model/dimensions during re-embedding.

An HNSW build on a large `ai_embeddings` table is memory/CPU heavy (`maintenance_work_mem`);
run as a release step. A failed HNSW build is logged and does not abort the migration (the index
is simply absent / rebuilt on the next run of the repair command in the runbook).

Downgrade only drops the btree index; HNSW indexes belong to `migrate_ivfflat_to_hnsw`.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a8e6f2b7295a"
down_revision = "f7d5e1a61849"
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

HNSW_WITH = "m = 16, ef_construction = 64"
MIN_PGVECTOR = (0, 5, 0)

# (index name, table, old IVFFlat index name)
HNSW_INDEXES = (
    ("idx_ai_embeddings_vector_cosine_hnsw", "ai_embeddings", "idx_ai_embeddings_vector_cosine"),
    (
        "idx_indicator_bank_embeddings_vector_cosine_hnsw",
        "indicator_bank_embeddings",
        "idx_indicator_bank_embeddings_vector_cosine",
    ),
    (
        "idx_ai_term_concept_embeddings_vector_cosine_hnsw",
        "ai_term_concept_embeddings",
        "idx_ai_term_concept_embeddings_vector_cosine",
    ),
)
BTREE_INDEXES = (("ix_ai_embeddings_model_dimensions", "ai_embeddings", ["model", "dimensions"]),)


def _pgvector_version():
    raw = _scalar("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    if not raw:
        return None
    parts = []
    for piece in str(raw).split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts + [0] * (3 - len(parts)))


def upgrade():
    with _ddl_session():
        for name, table, columns in BTREE_INDEXES:
            _create_index_concurrently(name, table, columns)

        if _offline():
            for name, table, _old in HNSW_INDEXES:
                _create_index_concurrently(
                    name, table, ["embedding"], using="hnsw", opclass="vector_cosine_ops", with_sql=HNSW_WITH
                )
            return

        version = _pgvector_version()
        if version is None:
            _log.info("pgvector is not installed; skipping HNSW guard")
            return
        if version < MIN_PGVECTOR:
            _log.warning(
                "pgvector %s < 0.5.0 does not support HNSW; skipping HNSW indexes (upgrade pgvector, "
                "then run the repair statements from docs/runbooks/ai/rag-quality-and-embeddings.md)",
                ".".join(map(str, version)),
            )
            return

        for name, table, old_name in HNSW_INDEXES:
            try:
                _create_index_concurrently(
                    name, table, ["embedding"], using="hnsw", opclass="vector_cosine_ops", with_sql=HNSW_WITH
                )
            except DBAPIError as exc:
                _log.error("HNSW index %s could not be built: %s", name, exc)
                continue
            if _index_state(old_name) is not None:
                _log.warning(
                    "legacy IVFFlat index %s still exists next to %s; after confirming the HNSW "
                    "index is used, drop it manually: DROP INDEX CONCURRENTLY IF EXISTS %s;",
                    old_name, name, _q(old_name),
                )


def downgrade():
    with _ddl_session():
        for name, _table, _columns in BTREE_INDEXES:
            _drop_index_concurrently(name)
        # HNSW indexes are owned by migrate_ivfflat_to_hnsw and are intentionally kept.
