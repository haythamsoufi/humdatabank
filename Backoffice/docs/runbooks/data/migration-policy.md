# Migration policy (locks, indexes, backfills, downgrades, boot-time upgrades)

How to write and ship Alembic migrations without taking the site down. Complements
[Flask-Migrate & pgvector](flask-migrate-and-pgvector.md) (workflow, single head) and
[Azure App Service](../deployment/azure-app-service.md) (deploy order).

Reference implementation: the `ws5 ddl helpers` block in the six revisions
`b3f1a9c2d405` … `a8e6f2b7295a` (`migrations/versions/`). Copy that block (it is checked to stay
identical by `tests/unit/test_ws5a_schema_policy.py`) instead of re-inventing retry/lock logic.

---

## 1. Rules

1. **Indexes on existing tables are built `CONCURRENTLY`**, inside
   `with op.get_context().autocommit_block():`, with `IF NOT EXISTS` / `IF EXISTS`. A plain
   `op.create_index` takes a `SHARE` lock that blocks every write for the whole build.
2. **Backfills are batched** (see section 3), never one giant `UPDATE`.
3. **Every statement is idempotent** (`ADD COLUMN IF NOT EXISTS`, constraint looked up by real
   name in `pg_constraint`, index state checked in `pg_index`). A boot that dies half way must be
   safe to re-run.
4. **Downgrades are real** whenever the change is reversible (section 5). Irreversible ones carry
   an explicit comment and are listed below.
5. **Set `lock_timeout`** for DDL on busy tables and retry (section 4). Never let a migration queue
   behind a long transaction while it blocks everything behind it.
6. **Chain from the single current head** and keep the graph linear
   (`python scripts/ci/check_alembic_single_head.py`, section 8).
7. **Do not edit an already-released migration's upgrade behaviour.** Fix forward with a new
   revision.
8. **Model and migration move together.** Declare every index/constraint in `app/models/**` with the
   same name; `python scripts/dev/check_model_index_drift.py` shows differences offline.

## 2. CONCURRENTLY pattern

```python
def upgrade():
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '5s'")
        op.execute("SET statement_timeout = 0")
        op.execute('CREATE INDEX CONCURRENTLY IF NOT EXISTS "ix_t_col" ON "t" ("col")')
        op.execute("RESET statement_timeout")
        op.execute("RESET lock_timeout")


def downgrade():
    with op.get_context().autocommit_block():
        op.execute('DROP INDEX CONCURRENTLY IF EXISTS "ix_t_col"')
```

Facts to remember:

* `autocommit_block` **commits everything that ran before it** (all earlier pending migrations of the
  same `flask db upgrade` run). That is why the ws5 revisions are small and each fully idempotent.
* A failed or cancelled `CREATE INDEX CONCURRENTLY` leaves an **INVALID** index that
  `IF NOT EXISTS` would silently skip. The helper checks `pg_index.indisvalid`, drops and rebuilds.
* Unique/partial-unique indexes are created the same way; validate duplicates first
  (`scripts/ops/check_data_submission_integrity.py` for submission data).
* Offline rendering (`flask db upgrade --sql`) works: `autocommit_block` emits `COMMIT`/`BEGIN`.

## 3. Batched backfills

```python
bind = op.get_bind()
while True:
    n = bind.execute(sa.text(
        "UPDATE t SET new_col = old_col WHERE id IN "
        "(SELECT id FROM t WHERE new_col IS NULL ORDER BY id LIMIT 5000)"
    )).rowcount
    if not n:
        break
```

Run it inside an `autocommit_block` for tables with millions of rows so every batch commits. See
`add_ai_document_public_id.py` for an existing example (statement_timeout raised, batched).
Adding a column with a *constant* default is metadata-only on PG >= 11 (used for
`public_submission.upload_bytes`).

## 4. Timeouts and lock retries

| Setting | Use |
|---|---|
| `SET lock_timeout = '5s'` | DDL on hot tables: fail fast instead of queueing; the helper retries 6x with 5 s back-off (SQLSTATE `55P03`). |
| `SET statement_timeout = 0` | Index builds, `VALIDATE CONSTRAINT`, big backfills (the app role often has a short timeout). `RESET` afterwards - the connection is pooled. |
| `NOT VALID` then `VALIDATE CONSTRAINT` | New/changed foreign keys and CHECKs: the first step needs only a brief lock, the scan runs with `SHARE UPDATE EXCLUSIVE`. |

`ALEMBIC_DEFER_FK_VALIDATE=1` skips the VALIDATE step of the foreign-key helper (it logs the exact
statements). The constraint is still enforced for new writes and `ON DELETE` actions work; only the
historic-rows scan is postponed. Run later:

```sql
SELECT conrelid::regclass AS tbl, conname FROM pg_constraint WHERE contype = 'f' AND NOT convalidated;
-- then, for each row: ALTER TABLE <tbl> VALIDATE CONSTRAINT <conname>;
```

## 5. Downgrades

Write a real `downgrade()` unless the change is physically irreversible. Acceptable irreversible
cases (each already has an explanatory comment in the file):

| Revision | Why `downgrade()` is a no-op |
|---|---|
| `add_access_request_received_enum`, `add_account_welcome_notification_type`, `add_cancelled_assignment_entity_status`, `add_cancelled_to_aireasoningtracestatus`, `add_email_delivery_cancelled_status`, `add_email_delivery_unknown_status`, `add_email_digest_notification_type`, `add_missing_notification_types`, `add_running_to_aireasoningtracestatus` | PostgreSQL cannot drop a single enum value without rebuilding the type. |
| `aes_entity_type_project` | Rewriting `project` back to `nsd_project` would be wrong; core owns the type. |
| `backfill_user_created_at_from_history` | Recovered dates are indistinguishable from exact ones. |
| `c9f0a1b2c3d4_normalize_json_null_to_sql_null` | SQL NULL cannot be told apart from "was JSON null". |
| `ensure_core_project_table` | Only ensures presence; nothing to undo. |
| `indicator_bank_type_unit_translations` | Bridge revision with no schema change. |
| `normalize_retrying_email_delivery_logs` | The original `retrying` status is not recorded. |

Notes for the ws5 revisions:

* `c4a2b8d3e516` / `d5b3c9e4f627` downgrade to `NO ACTION` (the previous model state); they do not
  restore `NOT NULL` on columns relaxed for `SET NULL`.
* `d5b3c9e4f627` must only be downgraded together with the `passive_deletes=True` model changes.
* `b3f1a9c2d405` refuses to restore `NOT NULL` on `admin_action_log.admin_user_id` while tombstoned
  audit rows exist (it never deletes audit history).
* `f7d5e1a61849` keeps `pg_trgm` installed; `a8e6f2b7295a` keeps the HNSW indexes (owned by
  `migrate_ivfflat_to_hnsw`).

## 6. `entrypoint.sh` runs `flask db upgrade` at container start

`entrypoint.sh` waits for the DB, then runs `python -m flask db upgrade` before gunicorn starts
(unless `SKIP_MIGRATIONS` is set). Consequences:

* Every instance (and every slot swap / restart) runs it; a long migration can outlast the App
  Service start window (`WEBSITES_CONTAINER_START_TIME_LIMIT`) and the container is killed
  mid-statement. Idempotent migrations recover on the next start, but the site stays down meanwhile.
* Concurrent instances can race; DDL is serialised by locks, but retries/log noise appear.
* On failure the container exits and nothing auto-rolls back (`MIGRATION_ALLOW_ROLLBACK` is off by
  default - leave it off: a downgrade across `autocommit_block` revisions is not atomic).

**Recommendation (release phase):** run migrations as a separate step before the new image takes
traffic, and start the app containers with `SKIP_MIGRATIONS=1` (and the default
`WAIT_FOR_MIGRATIONS=true`, which blocks until the DB is at head):

```bash
# one-off job / SSH into a staging-slot container, with the NEW image and production DATABASE_URL
SKIP_MIGRATIONS= python -m flask db upgrade     # observe output, lock waits, durations
```

Heavy revisions in the current set - `c4a2b8d3e516`, `d5b3c9e4f627` (FK validation scans),
`e6c4d0f50738` (about 50 concurrent index builds) and `a8e6f2b7295a` (HNSW) - should always go
through this path. Documented only here; `entrypoint.sh` is intentionally unchanged.

## 7. Staging first

1. `flask db heads` -> one head; `flask db upgrade --sql` to review the SQL (offline).
2. Run `flask db upgrade` against **staging** with production-like data volume; note durations. Before production, also run `python scripts/ops/check_deploy_readiness.py --from-prod --candidate origin/main` from `Backoffice/` so the same upgrade is rehearsed on a scratch copy of the live data.
3. Check section 9 queries on staging, then repeat on production in a low-traffic window.
4. Keep the previous image available: code is rolled back by redeploying it; schema changes here are
   additive or relax constraints, so the old code keeps working against the new schema (except the
   `passive_deletes` models, which need `d5b3c9e4f627` applied first).

## 8. Single head and CI

```bash
python -m flask db heads                       # exactly one
python scripts/ci/check_alembic_single_head.py # AST based, no DB, also run in CI
```

The CI job `Migrations (heads, upgrade, drift)` also upgrades a fresh pgvector database.
`tests/unit/test_ws5a_schema_policy.py` pins the ws5 chain, helper identity, the model/migration
index lists, FK policy and the offline SQL of every ws5 revision.

## 9. Applying and verifying the ws5 set

Apply order is the revision chain (alembic does it): `b3f1a9c2d405` (columns, metadata-only) ->
`c4a2b8d3e516` (user FKs) -> `d5b3c9e4f627` (data-tree FKs) -> `e6c4d0f50738` (indexes) ->
`f7d5e1a61849` (pg_trgm) -> `a8e6f2b7295a` (HNSW guard). Deploy the application code **after**
`d5b3c9e4f627` is applied.

```sql
-- 9.1 INVALID indexes (interrupted CONCURRENTLY builds) - must return 0 rows
SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE NOT i.indisvalid;

-- 9.2 NOT VALID foreign keys (only expected with ALEMBIC_DEFER_FK_VALIDATE=1)
SELECT conrelid::regclass, conname FROM pg_constraint WHERE contype = 'f' AND NOT convalidated;

-- 9.3 ON DELETE policy of FKs to "user" ('a' = NO ACTION, 'c' = CASCADE, 'n' = SET NULL)
SELECT conrelid::regclass AS tbl, conname, confdeltype FROM pg_constraint
WHERE contype = 'f' AND confrelid = '"user"'::regclass ORDER BY 1, 2;

-- 9.4 DB-11: is ix_notification_hash really unused? (check BEFORE the drop; the stats are per server)
SELECT indexrelname, idx_scan FROM pg_stat_user_indexes WHERE relname = 'notification' ORDER BY idx_scan;

-- 9.5 lock waits while a migration runs
SELECT pid, wait_event_type, wait_event, state, left(query, 80) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock';
```

Expected lock behaviour: ADD COLUMN / DROP NOT NULL take a brief ACCESS EXCLUSIVE lock (retried
under `lock_timeout`); FK swaps take a brief SHARE ROW EXCLUSIVE on child and `user`, then VALIDATE
only SHARE UPDATE EXCLUSIVE; index builds never block writes but wait for older transactions.

### pg_trgm (`f7d5e1a61849`)

The revision tries `CREATE EXTENSION IF NOT EXISTS pg_trgm`. On managed Postgres the extension may
have to be allow-listed first (Azure: `azure.extensions`); if it cannot be created the revision logs
a warning, skips the indexes and is still stamped. Create the extension as a privileged user and
build the indexes by hand (each statement outside a transaction):

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_indicator_bank_name_trgm ON indicator_bank USING gin (name gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_indicator_bank_definition_trgm ON indicator_bank USING gin (definition gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_user_email_trgm ON "user" USING gin (email gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_user_name_trgm ON "user" USING gin (name gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ai_documents_title_trgm ON ai_documents USING gin (title gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ai_documents_filename_trgm ON ai_documents USING gin (filename gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_submitted_doc_filename_trgm ON submitted_document USING gin (filename gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_form_item_label_trgm ON form_item USING gin (label gin_trgm_ops);
```

Deliberately not trigram-indexed: `ai_document_chunks.content` (index would be several GB; use the
existing full-text index `idx_ai_document_chunk_content_fts`) and the append-only log tables
(`user_activity_log`, `admin_action_log`, `notification`) where index maintenance would slow the
hottest write paths.

## 10. Redundant indexes (verify, then drop)

These indexes duplicate a unique constraint or a more selective composite and are candidates
to **verify, then drop** after `pg_stat_user_indexes.idx_scan` shows they are unused on
staging and production. Nothing in this set is dropped by a current migration; keep the
unique constraints and the covering composites.

| Candidate | Why it looks redundant |
|---|---|
| `uq_form_item_stable_key` | Same `(template_id, stable_key)` lead as `ix_form_item_stable_key`. |
| `uq_form_section_stable_key` | Same `(template_id, stable_key)` lead as `ix_form_section_stable_key`. |
| `ix_ai_doc_countries_doc_id` | Leading column of the `ai_document_countries` composite PK. |
| `ix_form_data_aes_item` | Overlaps the unique/lookup indexes already used for form data. |
| `ix_security_event_type` | Prefix of `ix_security_event_type_time` (`event_type`, `timestamp`). |
| `ix_user_login_log_event_type` | Prefix of `ix_user_login_log_event_type_timestamp` (`event_type`, `timestamp`). |

Confirm with section 9.4-style `idx_scan` queries on each live database before any drop.

## 11. Offline tooling

| Tool | Purpose |
|---|---|
| `scripts/dev/check_model_index_drift.py` | Replays migrations offline and diffs indexes against `db.metadata` (DB-2). `--strict` exits non-zero. |
| `scripts/dev/report_model_fk_policy.py` | Lists FK ON DELETE policy and FK columns without an index (`--unindexed`, `--no-ondelete`, `--to user`). |

Both need no database (use the safe env: `SECRET_KEY`, `FLASK_CONFIG=testing`, unreachable
`DATABASE_URL`).
