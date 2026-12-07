"""FK ON DELETE policy for every foreign key to user.id (DB-4)

Revision ID: c4a2b8d3e516
Revises: b3f1a9c2d405
Create Date: 2026-12-06 10:10:00.000000

Policy (mirrors `app/services/platform/user_lifecycle.py` and
`_cascade_delete_user_related`):

* CASCADE  - rows that are personal data of the user (sessions, notifications, devices, API
  keys, AI chats, permissions, ...).
* SET NULL - nullable "who did it" audit/creator columns; the row must outlive the user. A
  column that is still NOT NULL is relaxed to NULL (the models declare it nullable).
* NO ACTION is kept (and therefore not listed) for NOT NULL ownership columns that
  `user_lifecycle.reassign_operational_rows` re-points to a placeholder user before delete.

Each FK is looked up by its real name in `pg_constraint` and swapped with one
`ALTER TABLE ... DROP CONSTRAINT, ADD CONSTRAINT ... NOT VALID` followed by
`VALIDATE CONSTRAINT` (no long exclusive lock, even on the large log tables). Re-running is a
no-op for FKs that already match. Set `ALEMBIC_DEFER_FK_VALIDATE=1` to skip the VALIDATE step
(it is logged; run the printed statements later, e.g. off-peak).

Downgrade resets the listed FKs to NO ACTION (the pre-remediation model state). That also
resets FKs that earlier migrations had given an explicit action, and it does not restore NOT NULL
on columns relaxed for SET NULL.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "c4a2b8d3e516"
down_revision = "b3f1a9c2d405"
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
USER_FK_POLICY = (
    ('admin_action_log', 'admin_user_id', 'user', 'id', 'SET NULL'),
    ('ai_conversation', 'user_id', 'user', 'id', 'CASCADE'),
    ('ai_documents', 'user_id', 'user', 'id', 'CASCADE'),
    ('ai_formdata_validation', 'run_by_user_id', 'user', 'id', 'SET NULL'),
    ('ai_jobs', 'user_id', 'user', 'id', 'CASCADE'),
    ('ai_message', 'user_id', 'user', 'id', 'CASCADE'),
    ('ai_reasoning_traces', 'user_id', 'user', 'id', 'CASCADE'),
    ('ai_tool_usage', 'user_id', 'user', 'id', 'SET NULL'),
    ('ai_trace_reviews', 'reviewer_id', 'user', 'id', 'SET NULL'),
    ('api_keys', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('api_keys', 'revoked_by_user_id', 'user', 'id', 'SET NULL'),
    ('api_keys', 'user_id', 'user', 'id', 'CASCADE'),
    ('assigned_form', 'activated_by_user_id', 'user', 'id', 'SET NULL'),
    ('assigned_form', 'data_owner_id', 'user', 'id', 'SET NULL'),
    ('assigned_form', 'deactivated_by_user_id', 'user', 'id', 'SET NULL'),
    ('assigned_form_submission_review_recipient', 'user_id', 'user', 'id', 'CASCADE'),
    ('assignment_entity_status', 'approved_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_entity_status', 'published_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_entity_status', 'sent_for_review_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_entity_status', 'status_changed_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_entity_status', 'submitted_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_entity_status_note', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_page_status', 'status_changed_by_user_id', 'user', 'id', 'SET NULL'),
    ('assignment_page_status', 'submitted_by_user_id', 'user', 'id', 'SET NULL'),
    ('common_word', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('country', 'fds_member_user_id', 'user', 'id', 'SET NULL'),
    ('country_access_request', 'processed_by_user_id', 'user', 'id', 'SET NULL'),
    ('country_access_request', 'user_id', 'user', 'id', 'CASCADE'),
    ('dynamic_indicator_data', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('dynamic_section_context', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('email_delivery_log', 'user_id', 'user', 'id', 'CASCADE'),
    ('entity_activity_log', 'user_id', 'user', 'id', 'CASCADE'),
    ('fdrs_everyone_counts_snapshot', 'built_by_user_id', 'user', 'id', 'SET NULL'),
    ('form_data', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('form_data', 'published_by_user_id', 'user', 'id', 'SET NULL'),
    ('form_template', 'created_by', 'user', 'id', 'SET NULL'),
    ('form_template', 'owned_by', 'user', 'id', 'SET NULL'),
    ('form_template_version', 'created_by', 'user', 'id', 'SET NULL'),
    ('form_template_version', 'updated_by', 'user', 'id', 'SET NULL'),
    ('governance_issue', 'accepted_by_user_id', 'user', 'id', 'SET NULL'),
    ('indicator_suggestion', 'reviewed_by_user_id', 'user', 'id', 'SET NULL'),
    ('notification', 'user_id', 'user', 'id', 'CASCADE'),
    ('notification_campaign', 'created_by', 'user', 'id', 'CASCADE'),
    ('notification_preferences', 'user_id', 'user', 'id', 'CASCADE'),
    ('password_reset_tokens', 'user_id', 'user', 'id', 'CASCADE'),
    ('project_assignment', 'data_owner_id', 'user', 'id', 'SET NULL'),
    ('public_submission', 'reviewed_by_user_id', 'user', 'id', 'SET NULL'),
    ('rbac_access_grant', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('rbac_role', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('rbac_user_role', 'user_id', 'user', 'id', 'CASCADE'),
    ('repeat_group_data', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('security_event', 'resolved_by_user_id', 'user', 'id', 'SET NULL'),
    ('security_event', 'user_id', 'user', 'id', 'SET NULL'),
    ('submission_discussion_comment', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('system_settings', 'updated_by_user_id', 'user', 'id', 'SET NULL'),
    ('template_share', 'shared_by_user_id', 'user', 'id', 'CASCADE'),
    ('template_share', 'shared_with_user_id', 'user', 'id', 'CASCADE'),
    ('translation_document_pair', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('translation_entity_provenance', 'actor_user_id', 'user', 'id', 'SET NULL'),
    ('translation_glossary_candidate', 'reviewer_user_id', 'user', 'id', 'SET NULL'),
    ('translation_string', 'actor_user_id', 'user', 'id', 'SET NULL'),
    ('user_activity_log', 'user_id', 'user', 'id', 'CASCADE'),
    ('user_assignment_access', 'user_id', 'user', 'id', 'CASCADE'),
    ('user_assignment_template_access', 'user_id', 'user', 'id', 'CASCADE'),
    ('user_devices', 'user_id', 'user', 'id', 'CASCADE'),
    ('user_entity_permissions', 'user_id', 'user', 'id', 'CASCADE'),
    ('user_login_log', 'user_id', 'user', 'id', 'SET NULL'),
    ('user_session_log', 'user_id', 'user', 'id', 'CASCADE'),
    ('validation_dispatch_batch', 'created_by_user_id', 'user', 'id', 'SET NULL'),
    ('validation_question', 'answered_by_user_id', 'user', 'id', 'SET NULL'),
)


def upgrade():
    with _ddl_session():
        for table, column, ref_table, ref_column, action in USER_FK_POLICY:
            _set_fk_ondelete(table, column, ref_table, ref_column, action)


def downgrade():
    with _ddl_session():
        for table, column, ref_table, ref_column, _action in USER_FK_POLICY:
            _set_fk_ondelete(table, column, ref_table, ref_column, None)
