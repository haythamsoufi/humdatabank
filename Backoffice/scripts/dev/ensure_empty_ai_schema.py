"""Create AI tables a table-only prod dump left out.

The restore keeps schema for large tables that are in the dump and leaves their
rows out. This creates the AI tables the dump did not contain at all. It does
not insert rows. Tables that already exist are left alone.
"""
import os
import sys

# Running this file puts scripts/dev on sys.path, not the Backoffice root.
_BACKOFFICE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _BACKOFFICE_ROOT not in sys.path:
    sys.path.insert(0, _BACKOFFICE_ROOT)

import app.models  # noqa: F401  — registers chat, jobs, validation, embed_content
import app.models.ai_terminology  # noqa: F401
import app.models.embeddings  # noqa: F401  — documents, chunks, embeddings, traces
from sqlalchemy import inspect, text

from app import create_app

# Names the DBeaver table dump usually omits, plus the large embedding tables
# so a dump that skipped them entirely still gets an empty definition.
AI_TABLES = (
    "ai_documents",
    "ai_document_countries",
    "ai_document_chunks",
    "ai_embeddings",
    "ai_reasoning_traces",
    "ai_tool_usage",
    "ai_trace_reviews",
    "ai_jobs",
    "ai_job_items",
    "ai_message",
    "ai_term_concepts",
    "ai_term_glossary",
    "ai_term_concept_embeddings",
    "ai_formdata_validation",
    "indicator_bank_embeddings",
    "embed_content",
)


def main() -> None:
    app = create_app()
    with app.app_context():
        from app.extensions import db

        bind = db.engine
        # restore_database.ps1 names the host it just restored. Stop if the app
        # resolved a different database, instead of creating tables in it.
        expected_host = (os.environ.get("ENSURE_EMPTY_AI_SCHEMA_EXPECTED_HOST") or "").strip().lower()
        actual_host = (bind.url.host or "").lower()
        if expected_host and actual_host != expected_host:
            raise SystemExit(
                f"Refusing to run: the app connects to '{actual_host}', "
                f"but the restore targeted '{expected_host}'."
            )
        existing = set(inspect(bind).get_table_names())
        missing = [
            table
            for table in db.metadata.sorted_tables
            if table.name in AI_TABLES and table.name not in existing
        ]
        if not missing:
            print("AI tables from the model list are already present.")
            return
        # Azure allow-lists extensions, so CREATE EXTENSION can fail there. Only
        # create the ones that are missing. vector is required by the AI tables;
        # pg_trgm is optional (production does not have it either).
        with bind.connect() as conn:
            installed = {row[0] for row in conn.execute(text("SELECT extname FROM pg_extension"))}
        for extension, required in (("vector", True), ("pg_trgm", False)):
            if extension in installed:
                continue
            try:
                with bind.begin() as conn:
                    conn.execute(text(f"CREATE EXTENSION IF NOT EXISTS {extension}"))
            except Exception as exc:  # noqa: BLE001
                if required:
                    raise SystemExit(f"Extension '{extension}' is missing and could not be created: {exc}") from exc
                print(f"Skipping optional extension '{extension}': {exc.__class__.__name__}")
        names = ", ".join(table.name for table in missing)
        print(f"Creating empty tables: {names}")
        db.metadata.create_all(bind=bind, tables=missing, checkfirst=True)
        print("Empty AI schema created.")


if __name__ == "__main__":
    main()
