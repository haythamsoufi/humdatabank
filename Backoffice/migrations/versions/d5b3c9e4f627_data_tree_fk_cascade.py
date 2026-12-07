"""FK ON DELETE CASCADE for the assessment data tree (DB-6)

Revision ID: d5b3c9e4f627
Revises: c4a2b8d3e516
Create Date: 2026-12-06 10:20:00.000000

Deleting an `assigned_form` / `assignment_entity_status` / `public_submission` /
`form_item` / `form_section` row used to make the ORM load and delete every child row one by
one (huge `form_data` collections). The models now declare `ondelete='CASCADE'` on these FKs
and `passive_deletes=True` on the large collections, so the database does the work.

**Deploy order**: this migration must be applied before (or together with) the application
code that sets `passive_deletes=True`; otherwise deleting a parent leaves the children to the
database, which would reject the delete on a plain NO ACTION FK. `api_usage.api_key_id` is
SET NULL (usage statistics survive key deletion), `api_key_usage.api_key_id` is CASCADE.

Mechanics are identical to c4a2b8d3e516 (real constraint names, NOT VALID + VALIDATE, idempotent,
`ALEMBIC_DEFER_FK_VALIDATE=1` supported). The large tables (`form_data`) make VALIDATE the
slow step: prefer running this revision as a release step, not at container boot.

Downgrade resets the listed FKs to NO ACTION; only do that together with a rollback of the
`passive_deletes` model changes.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "d5b3c9e4f627"
down_revision = "c4a2b8d3e516"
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

# (table, column, referenced table, referenced column, on delete)
DATA_FK_POLICY = (
    ('ai_formdata_validation', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('ai_formdata_validation', 'form_data_id', 'form_data', 'id', 'CASCADE'),
    ('ai_formdata_validation', 'form_item_id', 'form_item', 'id', 'CASCADE'),
    ('ai_message', 'conversation_id', 'ai_conversation', 'id', 'CASCADE'),
    ('api_key_usage', 'api_key_id', 'api_keys', 'id', 'CASCADE'),
    ('api_usage', 'api_key_id', 'api_keys', 'id', 'SET NULL'),
    ('assignment_entity_status', 'assigned_form_id', 'assigned_form', 'id', 'CASCADE'),
    ('assignment_entity_status_note', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('assignment_page_status', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('assignment_page_status', 'form_page_id', 'form_page', 'id', 'CASCADE'),
    ('dynamic_indicator_data', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('dynamic_indicator_data', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
    ('dynamic_indicator_data', 'section_id', 'form_section', 'id', 'CASCADE'),
    ('dynamic_section_context', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('dynamic_section_context', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
    ('dynamic_section_context', 'section_id', 'form_section', 'id', 'CASCADE'),
    ('form_data', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('form_data', 'form_item_id', 'form_item', 'id', 'CASCADE'),
    ('form_data', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
    ('public_submission', 'assigned_form_id', 'assigned_form', 'id', 'CASCADE'),
    ('repeat_group_data', 'form_item_id', 'form_item', 'id', 'CASCADE'),
    ('repeat_group_data', 'repeat_instance_id', 'repeat_group_instance', 'id', 'CASCADE'),
    ('repeat_group_instance', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('repeat_group_instance', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
    ('repeat_group_instance', 'section_id', 'form_section', 'id', 'CASCADE'),
    ('submission_discussion_comment', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('submission_discussion_comment', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
    ('submitted_document', 'assignment_entity_status_id', 'assignment_entity_status', 'id', 'CASCADE'),
    ('submitted_document', 'form_item_id', 'form_item', 'id', 'CASCADE'),
    ('submitted_document', 'public_submission_id', 'public_submission', 'id', 'CASCADE'),
)


def upgrade():
    with _ddl_session():
        for table, column, ref_table, ref_column, action in DATA_FK_POLICY:
            _set_fk_ondelete(table, column, ref_table, ref_column, action)


def downgrade():
    with _ddl_session():
        for table, column, ref_table, ref_column, _action in DATA_FK_POLICY:
            _set_fk_ondelete(table, column, ref_table, ref_column, None)
