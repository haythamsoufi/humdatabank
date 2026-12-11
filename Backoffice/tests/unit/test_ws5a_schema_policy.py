"""DB-free regression tests for the WS5A schema work (DB-2/3/4/6/10/11/12/13, F3, Phase-1 columns).

No database is contacted: models are imported (metadata only), migration modules are loaded from
disk, and the offline (``--sql``) rendering is driven through ``MigrationContext(as_sql=True)``.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import io
import pkgutil
import re
from pathlib import Path

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

BACKOFFICE = Path(__file__).resolve().parents[2]
VERSIONS = BACKOFFICE / "migrations" / "versions"

WS5_CHAIN = (
    ("b3f1a9c2d405", "rename_emergency_operations_monitoring"),
    ("c4a2b8d3e516", "b3f1a9c2d405"),
    ("d5b3c9e4f627", "c4a2b8d3e516"),
    ("e6c4d0f50738", "d5b3c9e4f627"),
    ("f7d5e1a61849", "e6c4d0f50738"),
    ("a8e6f2b7295a", "f7d5e1a61849"),
    ("b9f7a3c8d61e", "a8e6f2b7295a"),  # round 2 (F37)
)
WS5_HEAD = WS5_CHAIN[-1][0]
# Form-item rewrite sits directly on the WS5 chain. Later revisions may follow it;
# the absolute head is not pinned here.
FORM_ITEM_REVISION = "data_type_form_items"

# FK columns deliberately without a supporting index: tiny tables (a handful to a few hundred
# rows) or columns that are never filtered/joined on and only matter on a (rare) parent delete.
INTENTIONALLY_UNINDEXED_FKS = {
    ("api_keys", "created_by_user_id"): "few hundred rows; audit column",
    ("api_keys", "revoked_by_user_id"): "few hundred rows; audit column",
    ("assigned_form_submission_review_recipient", "user_id"): "small recipient list; PK/unique lead on assigned_form_id",
    ("country", "fds_member_user_id"): "<300 rows",
    ("fdrs_everyone_counts_snapshot", "built_by_user_id"): "a few rows per build",
    ("governance_issue", "accepted_by_user_id"): "tiny table",
    ("guidance_document", "uploaded_by_user_id"): "tiny table; NO ACTION (re-pointed by user_lifecycle.REASSIGNED_USER_COLUMNS)",
    ("rbac_role", "created_by_user_id"): "tens of rows",
    ("secretariat_cluster_offices", "regional_office_id"): "reference data, tens of rows",
    ("secretariat_departments", "division_id"): "reference data, tens of rows",
    ("system_settings", "updated_by_user_id"): "single-digit rows",
    ("template_share", "shared_by_user_id"): "small; unique constraint leads on template_id",
    ("translation_document_pair", "created_by_user_id"): "small table",
    ("translation_document_pair", "target_document_id"): "small table",
    ("translation_glossary_candidate", "reviewer_user_id"): "small review queue",
}

# FKs to user.id that intentionally stay NO ACTION: NOT NULL ownership columns that
# app/services/platform/user_lifecycle.py re-points to a placeholder user before deleting.
USER_FK_NO_ACTION = {
    ("dynamic_indicator_data", "added_by_user_id"),
    ("guidance_document", "uploaded_by_user_id"),
    ("indicator_bank_history", "user_id"),
    ("repeat_group_instance", "created_by_user_id"),
    ("submitted_document", "uploaded_by_user_id"),
}

# Pre-existing ``passive_deletes`` relationships whose FK intentionally has no ON DELETE action.
PASSIVE_DELETES_WAIVED = {
    ("FormSection", "sub_sections"): "pre-existing self-reference; a parent with sub-sections is rejected "
    "by the DB (NO ACTION) exactly as before - cascading would silently delete a whole sub-tree of form data",
}


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------
def _find_migration(revision: str) -> Path:
    matches = [p for p in VERSIONS.glob(f"{revision}_*.py")]
    assert len(matches) == 1, f"expected exactly one file for {revision}, got {matches}"
    return matches[0]


def _load_migration(revision: str):
    path = _find_migration(revision)
    spec = importlib.util.spec_from_file_location(f"ws5a_mig_{revision}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _render(module, fn_name: str) -> str:
    buf = io.StringIO()
    ctx = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf})
    with Operations.context(ctx):
        getattr(module, fn_name)()
    return buf.getvalue()


@pytest.fixture(scope="module")
def metadata():
    import os
    import sys

    os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-prod")
    os.environ.setdefault("FLASK_CONFIG", "testing")
    os.environ.setdefault("DATABASE_URL", "postgresql://nobody:nobody@127.0.0.1:1/unreachable_test")
    sys.path.insert(0, str(BACKOFFICE))
    import app.models  # noqa: F401

    for mod in pkgutil.iter_modules(app.models.__path__):
        importlib.import_module(f"app.models.{mod.name}")
    from app.extensions import db

    return db.metadata


def _plugin_table_names() -> set:
    """Tables owned by plugin models. The FK policy / index lists here govern core tables only;
    plugins ship and review their own schema (see plugins/README.md), and the test app loads
    them into the shared metadata."""
    from app.extensions import db

    return {
        m.local_table.name
        for m in db.Model.registry.mappers
        if (m.class_.__module__ or "").split(".")[0] == "plugins"
    }


def _model_index(metadata, table_name: str, index_name: str):
    table = metadata.tables[table_name]
    for ix in table.indexes:
        if ix.name == index_name:
            return ix
    pytest.fail(f"model index {index_name} not declared on {table_name}")


def _fk_ondelete(metadata, table: str, column: str, ref_table: str):
    for fk in metadata.tables[table].foreign_keys:
        if fk.parent.name == column and fk.column.table.name == ref_table:
            return fk.ondelete
    pytest.fail(f"no FK {table}.{column} -> {ref_table} in models")


# ---------------------------------------------------------------------------------------------
# (a) migration graph
# ---------------------------------------------------------------------------------------------
def test_alembic_single_head_and_ws5_chain():
    import importlib.util as ilu

    spec = ilu.spec_from_file_location("ws5a_single_head", BACKOFFICE / "scripts" / "ci" / "check_alembic_single_head.py")
    mod = ilu.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod  # dataclasses needs the module registered
    spec.loader.exec_module(mod)
    graph = mod.build_graph(VERSIONS)
    assert mod.problems(graph) == []
    assert len(graph.heads) == 1
    assert graph.parents[FORM_ITEM_REVISION] == (WS5_HEAD,)
    cursor = graph.heads[0]
    seen = set()
    while cursor != FORM_ITEM_REVISION:
        assert cursor not in seen, cursor
        seen.add(cursor)
        parents = graph.parents[cursor]
        assert len(parents) == 1, cursor
        cursor = parents[0]
    for revision, down in WS5_CHAIN:
        assert graph.parents[revision] == (down,), revision


def test_ws5_migrations_are_idempotent_style_and_have_real_downgrades():
    for revision, _down in WS5_CHAIN:
        tree = ast.parse(_find_migration(revision).read_text(encoding="utf-8"))
        funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        assert "upgrade" in funcs and "downgrade" in funcs, revision
        body = [n for n in funcs["downgrade"].body if not isinstance(n, ast.Expr) or not isinstance(n.value, ast.Constant)]
        assert body and not all(isinstance(n, ast.Pass) for n in body), f"{revision} downgrade is a no-op"


def test_ws5_helper_block_is_identical_in_every_migration():
    pattern = re.compile(r"# --- ws5 ddl helpers.*?# --- end ws5 ddl helpers ---", re.S)
    blocks = set()
    for revision, _down in WS5_CHAIN:
        found = pattern.findall(_find_migration(revision).read_text(encoding="utf-8"))
        assert len(found) == 1, revision
        blocks.add(found[0])
    assert len(blocks) == 1


@pytest.mark.parametrize("revision", ["e6c4d0f50738", "f7d5e1a61849", "a8e6f2b7295a", "b9f7a3c8d61e"])
def test_index_migrations_use_autocommit_block_and_concurrently(revision):
    source = _find_migration(revision).read_text(encoding="utf-8")
    assert "autocommit_block" in source
    assert "CREATE INDEX CONCURRENTLY IF NOT EXISTS" in source
    assert "DROP INDEX CONCURRENTLY IF EXISTS" in source
    # no blocking index DDL anywhere in the new migrations
    assert not re.search(r"op\.create_index|op\.drop_index|CREATE INDEX (?!CONCURRENTLY)", source)


def test_historic_pass_downgrades_are_documented():
    """DB-13: every legacy `pass` downgrade must explain itself (the policy lists them)."""
    policy = (BACKOFFICE / "docs" / "runbooks" / "data" / "migration-policy.md").read_text(encoding="utf-8")
    assert "check_alembic_single_head.py" in policy
    assert "autocommit_block" in policy and "CONCURRENTLY" in policy
    assert "ALEMBIC_DEFER_FK_VALIDATE" in policy
    assert "verify, then drop" in policy.lower()
    for name in ("uq_form_item_stable_key", "uq_form_section_stable_key", "ix_ai_doc_countries_doc_id",
                 "ix_form_data_aes_item", "ix_security_event_type", "ix_user_login_log_event_type"):
        assert name in policy, name


# ---------------------------------------------------------------------------------------------
# (b) models vs. migrations vs. policy
# ---------------------------------------------------------------------------------------------
def test_m4_index_list_matches_models(metadata):
    mod = _load_migration("e6c4d0f50738")
    names = [n for n, _t, _c in mod.INDEXES]
    assert len(names) == len(set(names))
    for name, table, columns in mod.INDEXES:
        ix = _model_index(metadata, table, name)
        assert [c.name for c in ix.columns] == list(columns), name
        assert not ix.unique, name
    assert mod.DROPPED_INDEXES == ("ix_notification_hash",)
    assert '_drop_index_concurrently("ix_notification_hash")' in _find_migration("e6c4d0f50738").read_text(encoding="utf-8")
    # DB-11: the dropped index is not declared any more, its composite replacement is
    notification = metadata.tables["notification"]
    declared = {ix.name for ix in notification.indexes}
    assert "ix_notification_hash" not in declared
    assert "ix_notification_hash_user_time" in declared


def test_f37_composite_indexes_declared_and_migrated(metadata):
    mod = _load_migration("b9f7a3c8d61e")
    assert [n for n, _t, _c in mod.INDEXES] == [
        "ix_user_login_log_event_type_timestamp",
        "ix_public_submission_assigned_submitted",
    ]
    for name, table, columns in mod.INDEXES:
        ix = _model_index(metadata, table, name)
        assert [c.name for c in ix.columns] == list(columns), name
        assert not ix.unique
    # no duplicate: no other index on these tables has the same leading columns
    for table, cols in (("user_login_log", ["event_type", "timestamp"]), ("public_submission", ["assigned_form_id", "submitted_at"])):
        same = [ix.name for ix in metadata.tables[table].indexes if [c.name for c in ix.columns][:2] == cols]
        assert len(same) == 1, same
    # the pre-existing indexes the new composites complement are untouched
    _model_index(metadata, "public_submission", "ix_public_submission_ip_submitted")
    _model_index(metadata, "public_submission", "ix_public_submission_assigned_country")


def test_db10_security_and_admin_log_time_indexes(metadata):
    assert [c.name for c in _model_index(metadata, "security_event", "ix_security_event_type_time").columns] == [
        "event_type",
        "timestamp",
    ]
    assert [c.name for c in _model_index(metadata, "security_event", "ix_security_event_timestamp").columns] == ["timestamp"]
    assert [c.name for c in _model_index(metadata, "admin_action_log", "ix_admin_action_timestamp").columns] == ["timestamp"]
    names = {n for n, _t, _c in _load_migration("e6c4d0f50738").INDEXES}
    assert {"ix_security_event_type_time", "ix_security_event_timestamp", "ix_admin_action_timestamp"} <= names


def test_trigram_indexes_declared_and_migrated(metadata):
    mod = _load_migration("f7d5e1a61849")
    assert len(mod.TRGM_INDEXES) == len({n for n, _t, _c in mod.TRGM_INDEXES})
    for name, table, column in mod.TRGM_INDEXES:
        ix = _model_index(metadata, table, name)
        assert [c.name for c in ix.columns] == [column]
        assert ix.dialect_options["postgresql"]["using"] == "gin"
        assert ix.dialect_options["postgresql"]["ops"] == {column: "gin_trgm_ops"}
    # the create_all hook that installs the extension for test / fresh dev databases
    from app.extensions import db

    listeners = [fn for fn in db.metadata.dispatch.before_create]
    assert listeners, "pg_trgm before_create hook missing"


def test_fk_policy_lists_match_models(metadata):
    for revision, attr in (("c4a2b8d3e516", "USER_FK_POLICY"), ("d5b3c9e4f627", "DATA_FK_POLICY")):
        mod = _load_migration(revision)
        seen = set()
        for table, column, ref_table, ref_column, action in getattr(mod, attr):
            assert (table, column) not in seen, f"duplicate {table}.{column}"
            seen.add((table, column))
            assert action in ("CASCADE", "SET NULL")
            assert ref_column == "id"
            assert _fk_ondelete(metadata, table, column, ref_table) == action, f"{table}.{column}"
            if action == "SET NULL":
                assert metadata.tables[table].c[column].nullable, f"{table}.{column} must be nullable for SET NULL"


def test_every_fk_to_user_has_an_explicit_policy(metadata):
    policy = {(t, c): a for t, c, _rt, _rc, a in _load_migration("c4a2b8d3e516").USER_FK_POLICY}
    plugin_tables = _plugin_table_names()
    for table in metadata.tables.values():
        for fk in table.foreign_keys:
            if fk.column.table.name != "user" or fk.column.name != "id":
                continue
            key = (table.name, fk.parent.name)
            if table.name in plugin_tables and key not in policy:
                continue  # plugin-owned schema that the core policy migration never listed
            if key in USER_FK_NO_ACTION:
                assert not fk.ondelete, f"{key} is expected to stay NO ACTION"
            else:
                assert fk.ondelete in ("CASCADE", "SET NULL"), f"{key} has no ON DELETE policy"
                assert policy.get(key) == fk.ondelete, f"{key} missing from migration c4a2b8d3e516"


def test_passive_deletes_only_on_cascading_fks(metadata):
    from sqlalchemy.orm import configure_mappers
    from sqlalchemy.orm.base import MANYTOONE

    import app.models  # noqa: F401
    from app.extensions import db

    configure_mappers()
    checked = 0
    for mapper in db.Model.registry.mappers:
        for rel in mapper.relationships:
            if not rel.passive_deletes or rel.direction is MANYTOONE or rel.secondary is not None:
                continue
            if (mapper.class_.__name__, rel.key) in PASSIVE_DELETES_WAIVED:
                continue
            for col in rel.remote_side:
                for fk in col.foreign_keys:
                    checked += 1
                    assert fk.ondelete in ("CASCADE", "SET NULL"), (
                        f"{mapper.class_.__name__}.{rel.key} uses passive_deletes but "
                        f"{col.table.name}.{col.name} has no ON DELETE action"
                    )
    assert checked > 0


def test_all_fks_are_indexed_or_explicitly_waived(metadata):
    import importlib.util as ilu
    import sys

    spec = ilu.spec_from_file_location("ws5a_fk_report", BACKOFFICE / "scripts" / "dev" / "report_model_fk_policy.py")
    tool = ilu.module_from_spec(spec)
    sys.modules[spec.name] = tool
    spec.loader.exec_module(tool)
    plugin_tables = _plugin_table_names()
    missing = sorted((t.name, c.name) for t, c, _fk, covered in tool.iter_fks(metadata) if not covered)
    # Plugins own their schema; only core tables (and plugin tables already waived) are enforced.
    unexpected = [
        m for m in missing if m not in INTENTIONALLY_UNINDEXED_FKS and m[0] not in plugin_tables
    ]
    assert not unexpected, f"FK columns without index: {unexpected}"
    stale = [k for k in INTENTIONALLY_UNINDEXED_FKS if k not in missing]
    assert not stale, f"waived FK columns that are indexed now (remove from waiver list): {stale}"


def test_vector_indexes_are_hnsw_not_ivfflat(metadata):
    ix = _model_index(metadata, "ai_embeddings", "idx_ai_embeddings_vector_cosine_hnsw")
    opts = ix.dialect_options["postgresql"]
    assert opts["using"] == "hnsw"
    assert opts["with"] == {"m": 16, "ef_construction": 64}
    assert opts["ops"] == {"embedding": "vector_cosine_ops"}
    _model_index(metadata, "indicator_bank_embeddings", "idx_indicator_bank_embeddings_vector_cosine_hnsw")
    _model_index(metadata, "ai_term_concept_embeddings", "idx_ai_term_concept_embeddings_vector_cosine_hnsw")
    for table in metadata.tables.values():
        for index in table.indexes:
            assert index.dialect_options["postgresql"]["using"] != "ivfflat", index.name
    _model_index(metadata, "ai_embeddings", "ix_ai_embeddings_model_dimensions")
    mig = _load_migration("a8e6f2b7295a")
    assert {n for n, _t, _o in mig.HNSW_INDEXES} >= {
        "idx_ai_embeddings_vector_cosine_hnsw",
        "idx_indicator_bank_embeddings_vector_cosine_hnsw",
        "idx_ai_term_concept_embeddings_vector_cosine_hnsw",
    }
    assert mig.MIN_PGVECTOR == (0, 5, 0)


def test_phase1_schema_columns_in_models(metadata):
    import sqlalchemy as sa

    aal = metadata.tables["admin_action_log"]
    assert aal.c.admin_user_id.nullable
    assert _fk_ondelete(metadata, "admin_action_log", "admin_user_id", "user") == "SET NULL"
    for name in ("actor_email_snapshot", "actor_name_snapshot"):
        col = aal.c[name]
        assert col.nullable and isinstance(col.type, sa.String) and col.type.length == 255

    ps = metadata.tables["public_submission"]
    assert ps.c.reviewed_by_user_id.nullable
    assert _fk_ondelete(metadata, "public_submission", "reviewed_by_user_id", "user") == "SET NULL"
    assert ps.c.reviewed_at.nullable
    assert ps.c.client_ip_hash.nullable and ps.c.client_ip_hash.type.length == 64
    assert isinstance(ps.c.upload_bytes.type, sa.BigInteger)
    assert not ps.c.upload_bytes.nullable
    assert str(ps.c.upload_bytes.server_default.arg) == "0"
    ix = _model_index(metadata, "public_submission", "ix_public_submission_ip_submitted")
    assert [c.name for c in ix.columns] == ["client_ip_hash", "submitted_at"]


# ---------------------------------------------------------------------------------------------
# (c) offline SQL rendering
# ---------------------------------------------------------------------------------------------
def test_offline_sql_phase1_schema():
    mod = _load_migration("b3f1a9c2d405")
    up = _render(mod, "upgrade")
    assert "ADD COLUMN IF NOT EXISTS actor_email_snapshot VARCHAR(255)" in up
    assert "ALTER COLUMN admin_user_id DROP NOT NULL" in up
    assert "ADD COLUMN IF NOT EXISTS upload_bytes BIGINT NOT NULL DEFAULT 0" in up
    assert 'FOREIGN KEY ("reviewed_by_user_id") REFERENCES "user" ("id") ON DELETE SET NULL NOT VALID' in up
    assert "COMMIT" in up  # autocommit block
    down = _render(mod, "downgrade")
    assert "DROP COLUMN IF EXISTS upload_bytes" in down


def test_offline_sql_fk_policy_migrations():
    for revision in ("c4a2b8d3e516", "d5b3c9e4f627"):
        mod = _load_migration(revision)
        up = _render(mod, "upgrade")
        assert up.count("NOT VALID") >= 10
        assert up.count("VALIDATE CONSTRAINT") == up.count("NOT VALID")
        assert "DROP CONSTRAINT IF EXISTS" in up
        assert "ON DELETE CASCADE" in up
        down = _render(mod, "downgrade")
        assert "ON DELETE" not in down and "NOT VALID" in down


def test_offline_sql_concurrent_indexes():
    mod = _load_migration("e6c4d0f50738")
    up = _render(mod, "upgrade")
    assert up.index("COMMIT") < up.index("CREATE INDEX CONCURRENTLY")
    assert (
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_security_event_type_time" ON "security_event" ("event_type", "timestamp")'
        in up
    )
    assert up.count("CREATE INDEX CONCURRENTLY IF NOT EXISTS") == len(mod.INDEXES)
    assert 'DROP INDEX CONCURRENTLY IF EXISTS "ix_notification_hash"' in up
    down = _render(mod, "downgrade")
    assert down.count("DROP INDEX CONCURRENTLY IF EXISTS") == len(mod.INDEXES)
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_notification_hash" ON "notification" ("notification_hash")' in down


def test_offline_sql_f37_composite_indexes():
    mod = _load_migration("b9f7a3c8d61e")
    up = _render(mod, "upgrade")
    assert up.index("COMMIT") < up.index("CREATE INDEX CONCURRENTLY")
    assert (
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_user_login_log_event_type_timestamp" '
        'ON "user_login_log" ("event_type", "timestamp")' in up
    )
    assert (
        'CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_public_submission_assigned_submitted" '
        'ON "public_submission" ("assigned_form_id", "submitted_at")' in up
    )
    down = _render(mod, "downgrade")
    assert down.count("DROP INDEX CONCURRENTLY IF EXISTS") == 2


def test_offline_sql_trgm_and_hnsw():
    trgm = _render(_load_migration("f7d5e1a61849"), "upgrade")
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in trgm
    assert 'ON "user" USING gin ("email" gin_trgm_ops)' in trgm
    assert 'ON "indicator_bank" USING gin ("name" gin_trgm_ops)' in trgm

    vec = _render(_load_migration("a8e6f2b7295a"), "upgrade")
    assert (
        'USING hnsw ("embedding" vector_cosine_ops) WITH (m = 16, ef_construction = 64)' in vec
    )
    assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_ai_embeddings_model_dimensions"' in vec
