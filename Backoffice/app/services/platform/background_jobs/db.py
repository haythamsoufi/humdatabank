"""Session and status helpers shared by every background job.

Long-running work keeps uncommitted rows on the request session. Job progress
and cancel checks use a separate session so SQLAlchemy does not autoflush
that work.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy.orm import Session, sessionmaker

from app.extensions import db


def status_str(value: Any) -> str:
    if hasattr(value, "value"):
        return str(value.value)
    return str(value or "")


@contextmanager
def isolated_job_session() -> Iterator[Session]:
    """Session scoped to background-job rows, isolated from the request session."""
    session = sessionmaker(bind=db.engine)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
