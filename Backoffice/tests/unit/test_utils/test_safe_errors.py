"""User-facing error sanitization must hide driver, SQL, and traceback dumps."""

from __future__ import annotations

import pytest

from app.utils.common.safe_errors import (
    DEADLOCK_RETRY_MESSAGE,
    INTERNAL_ERROR_MESSAGE,
    looks_like_internal_error,
    sanitize_client_payload,
    summarize_exception_for_client,
    user_facing_error_text,
)

pytestmark = [pytest.mark.unit]

DEADLOCK_DUMP = (
    '(psycopg2.errors.DeadlockDetected) deadlock detected DETAIL: Process 3003768 '
    "waits for ShareLock on transaction 7457252; blocked by process 3003632. "
    "HINT: See server log for query details. CONTEXT: while updating tuple (1897,4) "
    'in relation "form_data" [SQL: UPDATE form_data SET imputed_value=%(imputed_value)s '
    "WHERE form_data.id = %(form_data_id)s] [parameters: {'form_data_id': 295704}] "
    "(Background on this error at: https://sqlalche.me/e/21/e3q8)"
)


class TestLooksLikeInternalError:
    def test_sqlalchemy_deadlock_dump_is_internal(self):
        assert looks_like_internal_error(DEADLOCK_DUMP) is True

    def test_operator_copy_is_not_internal(self):
        assert looks_like_internal_error("Select at least one reporting year.") is False
        assert looks_like_internal_error("Please select a country from the list.") is False
        assert looks_like_internal_error("Sync cancelled by user.") is False


class TestUserFacingErrorText:
    def test_deadlock_dump_becomes_retry_message(self):
        assert user_facing_error_text(DEADLOCK_DUMP) == DEADLOCK_RETRY_MESSAGE

    def test_safe_message_is_preserved(self):
        assert user_facing_error_text("Invalid batch_size: must be >= 100") == (
            "Invalid batch_size: must be >= 100"
        )

    def test_traceback_becomes_generic(self):
        text = 'Traceback (most recent call last):\n  File "C:\\app\\sync.py", line 9, in run'
        assert user_facing_error_text(text) == INTERNAL_ERROR_MESSAGE

    def test_exception_object_deadlock(self):
        assert summarize_exception_for_client(RuntimeError(DEADLOCK_DUMP)) == DEADLOCK_RETRY_MESSAGE


class TestSanitizeClientPayload:
    def test_nested_job_error_is_sanitized(self):
        payload = {
            "success": True,
            "job": {"status": "failed", "error": DEADLOCK_DUMP, "message": "Failed"},
            "stats": {"documents_sync_error": DEADLOCK_DUMP},
        }
        cleaned = sanitize_client_payload(payload)
        assert cleaned["job"]["error"] == DEADLOCK_RETRY_MESSAGE
        assert cleaned["stats"]["documents_sync_error"] == DEADLOCK_RETRY_MESSAGE
        assert "psycopg2" not in str(cleaned)
        assert "UPDATE form_data" not in str(cleaned)
