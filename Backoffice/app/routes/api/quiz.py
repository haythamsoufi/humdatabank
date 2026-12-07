from app.utils.database.transactions import request_transaction_rollback
# Backoffice/app/routes/api/quiz.py
"""
Quiz API endpoints.
Part of the /api/v1 blueprint.
"""

from flask import request, current_app
from flask_login import login_required, current_user

# Import the API blueprint from parent
from app.routes.api import api_bp

# Import models
from app.utils.auth.auth import require_api_key
from app.services.security.api_key_permissions import USERS_READ
from app.utils.security.rate_limiting import api_rate_limit

# Import utility functions
from app.utils.api.api_helpers import json_response, api_error, get_json_safe
from app.utils.api.api_responses import require_json_keys
from app import db  # noqa: F401  (kept importable: tests patch `app.routes.api.quiz.db`)
from app.models import User  # noqa: F401
from app.services.public.quiz_service import (
    QuizScoreError,
    add_quiz_points,
    clamp_leaderboard_limit,
    get_leaderboard,
)
from app.utils.http.request_validation import enforce_csrf_json


@api_bp.route('/quiz/submit-score', methods=['POST'])
@login_required
def submit_quiz_score():
    """Submit quiz score for the current user.
    Authentication: Session (logged-in user). User identity is required to attribute the score.
    """
    try:
        csrf_error = enforce_csrf_json()
        if csrf_error:
            return csrf_error

        data = get_json_safe()
        err = require_json_keys(data, ['score'])
        if err:
            return err

        # Shared validation + additive update (also used by the mobile route).
        user = current_user
        if not user:
            return api_error('User not authenticated', 401)
        try:
            result = add_quiz_points(user, data.get('score', 0))
        except QuizScoreError as exc:
            return api_error(exc.public_message, exc.status, extra={'error_code': exc.code})

        return json_response({
            'success': True,
            'message': 'Score submitted successfully',
            'total_score': result['total_score'],
            'points_added': result['points_added']
        })

    except Exception as e:
        current_app.logger.error(f"Error submitting quiz score: {e}", exc_info=True)
        request_transaction_rollback()
        return api_error('Failed to submit score', 500)


@api_bp.route('/quiz/leaderboard', methods=['GET'])
@require_api_key(capability=USERS_READ)
@api_rate_limit()
def get_quiz_leaderboard():
    """Get top users on the quiz leaderboard.
    Authentication: API key in Authorization header (Bearer token).
    Returns top users by quiz_score.
    """
    try:
        leaderboard = get_leaderboard(clamp_leaderboard_limit(request.args.get('limit')))

        return json_response({
            'success': True,
            'leaderboard': leaderboard,
            'total': len(leaderboard)
        })

    except Exception as e:
        current_app.logger.error(f"Error fetching leaderboard: {e}", exc_info=True)
        return api_error('Failed to fetch leaderboard', 500)
