"""Keep one chunk row per (document_id, chunk_index).

Revision ID: uq_ai_document_chunk_index
Revises: ga_final_cycle_q4_window
Create Date: 2026-12-25

Re-ingestion historically left duplicate chunk sets on the same document.
Public chunk-context then returned several rows for one index. This revision
deletes the older copies (keeping the highest id), then adds a unique index
so a later ingest cannot store two chunks at the same position.

The unique index is built CONCURRENTLY so writes on ai_document_chunks are
not blocked for the whole build. Duplicate cleanup is batched.
"""

from alembic import op
from sqlalchemy import text


revision = "uq_ai_document_chunk_index"
down_revision = "ga_final_cycle_q4_window"
branch_labels = None
depends_on = None

_INDEX_NAME = "uq_ai_document_chunks_document_id_chunk_index"
_BATCH_SIZE = 5000


def _index_is_valid(name: str) -> bool:
    bind = op.get_bind()
    row = bind.execute(
        text(
            """
            SELECT i.indisvalid
            FROM pg_class c
            JOIN pg_index i ON i.indexrelid = c.oid
            WHERE c.relname = :name
            """
        ),
        {"name": name},
    ).first()
    return bool(row and row[0])


def _delete_duplicate_chunks() -> None:
    bind = op.get_bind()
    bind.execute(text("SET LOCAL statement_timeout = 0"))
    while True:
        result = bind.execute(
            text(
                """
                DELETE FROM ai_document_chunks
                WHERE id IN (
                    SELECT id FROM (
                        SELECT id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY document_id, chunk_index
                                   ORDER BY id DESC
                               ) AS rn
                        FROM ai_document_chunks
                    ) ranked
                    WHERE rn > 1
                    LIMIT :limit
                )
                """
            ),
            {"limit": _BATCH_SIZE},
        )
        if not (result.rowcount or 0):
            break


def upgrade():
    _delete_duplicate_chunks()
    with op.get_context().autocommit_block():
        op.execute(text("SET lock_timeout = '5s'"))
        op.execute(text("SET statement_timeout = 0"))
        if not _index_is_valid(_INDEX_NAME):
            op.execute(text(f'DROP INDEX CONCURRENTLY IF EXISTS "{_INDEX_NAME}"'))
            op.execute(
                text(
                    f'CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS "{_INDEX_NAME}" '
                    'ON ai_document_chunks (document_id, chunk_index)'
                )
            )
        op.execute(text("RESET statement_timeout"))
        op.execute(text("RESET lock_timeout"))


def downgrade():
    with op.get_context().autocommit_block():
        op.execute(text(f'DROP INDEX CONCURRENTLY IF EXISTS "{_INDEX_NAME}"'))
