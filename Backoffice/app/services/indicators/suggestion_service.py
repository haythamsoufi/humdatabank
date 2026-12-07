# -*- coding: utf-8 -*-
"""Persist an indicator suggestion (shared by ``POST /api/v1/indicator-suggestions`` and the mobile
``POST /api/mobile/v1/data/indicator-suggestions``).

Validation and abuse throttles stay per surface (the v1 key-authenticated API and the anonymous mobile
route have different limits); creating the row and sending the notification mails is identical and lives
here so the two cannot drift.
"""
from __future__ import annotations

import logging

from app import db

logger = logging.getLogger(__name__)

SUGGESTION_COLUMNS = (
    'submitter_name', 'submitter_email', 'suggestion_type', 'indicator_id', 'indicator_name',
    'definition', 'type', 'unit', 'sector', 'sub_sector', 'emergency', 'related_programs',
    'reason', 'additional_notes',
)


def persist_suggestion(values: dict):
    """Insert the suggestion, flush for its id, and send the confirmation/admin mails (best effort).

    ``values`` holds already-validated column values; unknown keys are ignored. The caller owns the
    transaction (this flushes, it never commits). A mail failure never fails the submission.
    """
    from app.models import IndicatorSuggestion

    suggestion = IndicatorSuggestion(**{k: values.get(k) for k in SUGGESTION_COLUMNS if k in values})
    db.session.add(suggestion)
    db.session.flush()

    try:
        from app.services.email.service import (
            send_admin_notification_email,
            send_suggestion_confirmation_email,
        )

        send_suggestion_confirmation_email(suggestion)
        send_admin_notification_email(suggestion)
    except Exception as email_error:
        logger.error('Failed to send emails for suggestion %s: %s', suggestion.id, email_error)
    return suggestion
