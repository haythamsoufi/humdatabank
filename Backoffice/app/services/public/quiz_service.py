# -*- coding: utf-8 -*-
"""Quiz scoring shared by ``/api/v1/quiz/*`` and ``/api/mobile/v1/data/quiz/*``.

One implementation of validation, the additive ``User.quiz_score`` update and the leaderboard
query; each API surface only adapts the result to its own response envelope.

Scores are client-reported (the quiz runs in the app), so the server bounds them: a single
submission is an integer in ``[0, QUIZ_MAX_POINTS_PER_SUBMISSION]`` (``bool`` is rejected, it is an
``int`` subclass in Python) and one user may submit at most ``QUIZ_MAX_SUBMISSIONS_PER_DAY`` scores a
day (shared-store counter), which caps the points obtainable per day.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, List

from flask import current_app

logger = logging.getLogger(__name__)

QUIZ_MAX_POINTS_PER_SUBMISSION = 100
QUIZ_MAX_SUBMISSIONS_PER_DAY = 100
LEADERBOARD_DEFAULT_LIMIT = 20
LEADERBOARD_MAX_LIMIT = 100
NS_QUIZ_DAILY = "quiz_daily"


class QuizScoreError(ValueError):
    """A rejected submission; ``public_message`` is safe to show, ``code`` is machine readable."""

    def __init__(self, public_message: str, code: str = "VALIDATION_ERROR", status: int = 400):
        super().__init__(public_message)
        self.public_message = public_message
        self.code = code
        self.status = status


def validate_quiz_score(raw: Any) -> int:
    """The score as an int in ``[0, QUIZ_MAX_POINTS_PER_SUBMISSION]``; anything else raises."""
    if raw is None:
        raise QuizScoreError("score is required")
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise QuizScoreError(
            f"Invalid score. Must be an integer from 0 to {QUIZ_MAX_POINTS_PER_SUBMISSION}."
        )
    if raw < 0 or raw > QUIZ_MAX_POINTS_PER_SUBMISSION:
        raise QuizScoreError(
            f"Invalid score. Must be an integer from 0 to {QUIZ_MAX_POINTS_PER_SUBMISSION}."
        )
    return raw


def _enforce_daily_submission_cap(user_id: Any) -> None:
    limit = int(current_app.config.get("QUIZ_MAX_SUBMISSIONS_PER_DAY") or QUIZ_MAX_SUBMISSIONS_PER_DAY)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    try:
        from app.utils.auth.auth_state import AuthStateUnavailable, get_auth_state

        count = get_auth_state().incr(NS_QUIZ_DAILY, f"u{user_id}:{day}", 2 * 24 * 3600)
    except AuthStateUnavailable:
        logger.warning("Quiz daily cap store unavailable; not enforcing the cap for user %s", user_id)
        return
    if count > limit:
        raise QuizScoreError(
            "Daily quiz submission limit reached. Please try again tomorrow.",
            code="QUIZ_DAILY_LIMIT",
            status=429,
        )


def add_quiz_points(user, raw_score: Any) -> dict:
    """Validate ``raw_score`` and add it to ``user.quiz_score``.

    Returns ``{'user_id', 'total_score', 'points_added'}``; raises :class:`QuizScoreError`.
    The caller owns the transaction (this flushes, it never commits).
    """
    from app import db

    points = validate_quiz_score(raw_score)
    _enforce_daily_submission_cap(user.id)
    user.quiz_score = (user.quiz_score or 0) + points
    db.session.flush()
    return {"user_id": user.id, "total_score": user.quiz_score, "points_added": points}


def clamp_leaderboard_limit(raw: Any) -> int:
    """``limit`` query value -> ``[1, LEADERBOARD_MAX_LIMIT]`` (invalid -> the default)."""
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        return LEADERBOARD_DEFAULT_LIMIT
    if limit < 1 or limit > LEADERBOARD_MAX_LIMIT:
        return LEADERBOARD_DEFAULT_LIMIT
    return limit


def get_leaderboard(limit: int) -> List[dict]:
    """Top active users by ``quiz_score`` as ``[{'rank', 'name', 'score'}]``."""
    from sqlalchemy import desc

    from app.models import User

    top_users = (
        User.query.filter(User.active == True, User.quiz_score > 0)  # noqa: E712
        .order_by(desc(User.quiz_score), User.name.asc())
        .limit(limit)
        .all()
    )
    items = []
    for rank, user in enumerate(top_users, start=1):
        items.append({
            "rank": rank,
            "name": user.name or (user.email.split("@")[0] if user.email else "User"),
            "score": user.quiz_score or 0,
        })
    return items
