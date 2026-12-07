"""concurrent indexes: unindexed FKs (DB-3), audit-log time indexes (DB-10), model catch-up (DB-2), drop redundant Notification index (DB-11)

Revision ID: e6c4d0f50738
Revises: d5b3c9e4f627
Create Date: 2026-12-06 10:30:00.000000

Creates, with `CREATE INDEX CONCURRENTLY IF NOT EXISTS` inside an autocommit block (no write
lock on the table, safe to re-run):

* DB-3  indexes for foreign keys that had none (user-reference audit columns, assessment tree,
  validation, RBAC grants, NS local units, ...). Tiny lookup tables whose FK column is never
  filtered on are intentionally not indexed (see `INTENTIONALLY_UNINDEXED_FKS` in
  tests/unit/test_ws5a_schema_policy.py).
* DB-10 `security_event(event_type, timestamp)`, `security_event(timestamp)` and
  `admin_action_log(timestamp)` for the dashboards / retention jobs.
* New columns from b3f1a9c2d405: `public_submission(reviewed_by_user_id)` and the per-IP abuse
  window `(client_ip_hash, submitted_at)`.
* DB-2  non-unique indexes that the models declare but no earlier migration ever created, so a
  database built only from migrations matches the models.

Drops (`DROP INDEX CONCURRENTLY IF EXISTS`) the redundant single-column index
`ix_notification_hash` (DB-11). Verify before applying in production that it is unused:
`SELECT idx_scan FROM pg_stat_user_indexes WHERE indexrelname = 'ix_notification_hash';`.
The other Notification indexes are kept because they are either the leading column of a
composite index that is still needed on its own or are used by the unread/badge queries.

An index left INVALID by an interrupted build is detected (`pg_index.indisvalid`), dropped and
rebuilt. Run this as a release step: building ~50 indexes can outlast a container start window.

Downgrade drops the indexes created here (`IF EXISTS`) and recreates `ix_notification_hash`.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "e6c4d0f50738"
down_revision = "d5b3c9e4f627"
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

# (index name, table, [columns]) - kept in sync with app/models by tests/unit/test_ws5a_schema_policy.py
INDEXES = (
    ('ix_admin_action_timestamp', 'admin_action_log', ['timestamp']),
    ('ix_ai_trace_reviews_reviewer_id', 'ai_trace_reviews', ['reviewer_id']),
    ('ix_assigned_form_period_dates', 'assigned_form', ['period_start', 'period_end']),
    ('ix_assignment_entity_status_note_created_by_user_id', 'assignment_entity_status_note', ['created_by_user_id']),
    ('ix_assignment_page_status_status_changed_by_user_id', 'assignment_page_status', ['status_changed_by_user_id']),
    ('ix_assignment_page_status_submitted_by_user_id', 'assignment_page_status', ['submitted_by_user_id']),
    ('ix_car_country', 'country_access_request', ['country_id']),
    ('ix_car_processed_by', 'country_access_request', ['processed_by_user_id']),
    ('ix_country_year_reference_country_id', 'country_year_reference', ['country_id']),
    ('ix_country_year_reference_year', 'country_year_reference', ['year']),
    ('ix_dynamic_indicator_data_created_by', 'dynamic_indicator_data', ['created_by_user_id']),
    ('ix_dynamic_indicator_data_indicator_bank_id', 'dynamic_indicator_data', ['indicator_bank_id']),
    ('ix_dynamic_section_context_created_by_user_id', 'dynamic_section_context', ['created_by_user_id']),
    ('ix_form_item_stable_key', 'form_item', ['template_id', 'stable_key']),
    ('ix_form_section_stable_key', 'form_section', ['template_id', 'stable_key']),
    ('ix_form_template_published_version_id', 'form_template', ['published_version_id']),
    ('ix_form_template_version_based_on_version_id', 'form_template_version', ['based_on_version_id']),
    ('ix_form_template_version_created_by', 'form_template_version', ['created_by']),
    ('ix_form_template_version_updated_by', 'form_template_version', ['updated_by']),
    ('ix_ns_localunits_branch_id', 'ns_localunits', ['branch_id']),
    ('ix_ns_localunits_subbranch_id', 'ns_localunits', ['subbranch_id']),
    ('ix_ns_subbranches_branch_id', 'ns_subbranches', ['branch_id']),
    ('ix_public_submission_country_id', 'public_submission', ['country_id']),
    ('ix_public_submission_ip_submitted', 'public_submission', ['client_ip_hash', 'submitted_at']),
    ('ix_public_submission_reviewed_by', 'public_submission', ['reviewed_by_user_id']),
    ('ix_rbac_access_grant_assigned_form_id', 'rbac_access_grant', ['assigned_form_id']),
    ('ix_rbac_access_grant_created_by_user_id', 'rbac_access_grant', ['created_by_user_id']),
    ('ix_rbac_access_grant_template_id', 'rbac_access_grant', ['template_id']),
    ('ix_repeat_group_data_created_by', 'repeat_group_data', ['created_by_user_id']),
    ('ix_security_event_timestamp', 'security_event', ['timestamp']),
    ('ix_security_event_type_time', 'security_event', ['event_type', 'timestamp']),
    ('ix_sdc_created_by', 'submission_discussion_comment', ['created_by_user_id']),
    ('ix_submitted_document_countries_country_id', 'submitted_document_countries', ['country_id']),
    ('ix_translation_entity_provenance_actor_user_id', 'translation_entity_provenance', ['actor_user_id']),
    ('ix_translation_glossary_cand_dedupe', 'translation_glossary_candidate', ['source_term', 'target_term', 'target_lang', 'extractor']),
    ('ix_translation_glossary_candidate_status', 'translation_glossary_candidate', ['status']),
    ('ix_translation_glossary_term_is_active', 'translation_glossary_term', ['is_active']),
    ('ix_translation_glossary_term_tier', 'translation_glossary_term', ['tier']),
    ('ix_translation_string_actor_user_id', 'translation_string', ['actor_user_id']),
    ('ix_translation_string_engine', 'translation_string', ['engine']),
    ('ix_validation_dispatch_batch_created_by_user_id', 'validation_dispatch_batch', ['created_by_user_id']),
    ('ix_validation_dispatch_batch_template_id', 'validation_dispatch_batch', ['template_id']),
    ('ix_validation_kpi_check_type_kpi_code', 'validation_kpi_check_type', ['kpi_code']),
    ('ix_validation_kpi_check_type_template_id', 'validation_kpi_check_type', ['template_id']),
    ('ix_validation_question_answered_by_user_id', 'validation_question', ['answered_by_user_id']),
    ('ix_validation_question_assigned_form_id', 'validation_question', ['assigned_form_id']),
    ('ix_validation_question_assignment_entity_status_id', 'validation_question', ['assignment_entity_status_id']),
    ('ix_validation_question_dispatch_batch_id', 'validation_question', ['dispatch_batch_id']),
    ('ix_validation_question_form_item_id', 'validation_question', ['form_item_id']),
    ('ix_validation_question_template_question_code', 'validation_question_template', ['question_code']),
    ('ix_validation_threshold_country_id', 'validation_threshold', ['country_id']),
    ('ix_validation_threshold_kpi_code', 'validation_threshold', ['kpi_code']),
    ('ix_validation_threshold_template_id', 'validation_threshold', ['template_id']),
)

DROPPED_INDEXES = ("ix_notification_hash",)


def upgrade():
    with _ddl_session():
        for name, table, columns in INDEXES:
            _create_index_concurrently(name, table, columns)
        # Literal name (not a loop) so scripts/dev/check_model_index_drift.py can see the drop.
        _drop_index_concurrently("ix_notification_hash")


def downgrade():
    with _ddl_session():
        for name, _table, _columns in INDEXES:
            _drop_index_concurrently(name)
        _create_index_concurrently("ix_notification_hash", "notification", ["notification_hash"])
