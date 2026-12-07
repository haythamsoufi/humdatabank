"""Audit logging for inline translation review edits (and reverts)."""

from __future__ import annotations

import hashlib
from typing import Any, Iterable, Optional

from flask import current_app, request
from flask_login import current_user

from app.extensions import db
from app.models.system import AdminActionLog
from app.utils.common.datetime_helpers import utcnow

EDIT_ACTION = 'translation_review_edit'
REVERT_ACTION = 'translation_review_revert'

# A reviewer edit goes live immediately, in front of every user of that language.
EDIT_RISK_LEVEL = 'medium'


def msgid_hash(msgid: str) -> str:
    return hashlib.sha256(msgid.encode('utf-8')).hexdigest()[:16]


def _client_info() -> dict:
    return {
        'ip_address': (request.remote_addr or '0.0.0.0')[:45],
        'user_agent': (request.headers.get('User-Agent') or '')[:2000] or None,
    }


def _write(action_type: str, description: str, locale: str, digest: str, old_values: dict, new_values: dict) -> None:
    if not current_user.is_authenticated:
        return
    client = _client_info()
    db.session.add(
        AdminActionLog(
            admin_user_id=int(current_user.id),
            action_type=action_type,
            action_description=description,
            timestamp=utcnow(),
            target_type='translation',
            target_description=f'{locale}:{digest}',
            ip_address=client['ip_address'],
            user_agent=client['user_agent'],
            endpoint=getattr(request, 'endpoint', None),
            old_values=old_values,
            new_values=new_values,
            risk_level=EDIT_RISK_LEVEL,
            requires_review=False,
        )
    )
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning('Failed to write translation review audit log', exc_info=True)


def log_inline_translation_edit(
    *,
    msgid: str,
    locale: str,
    old_value: Optional[str],
    new_value: str,
) -> None:
    digest = msgid_hash(msgid)
    _write(
        EDIT_ACTION,
        f'Inline translation review edit ({locale}) msgid_hash={digest}',
        locale,
        digest,
        {'locale': locale, 'msgid_hash': digest, 'msgstr': old_value},
        {'locale': locale, 'msgid_hash': digest, 'msgstr': new_value},
    )


def log_inline_translation_revert(
    *,
    msgid: str,
    locale: str,
    reverted_edit_id: int,
    old_value: Optional[str],
    new_value: str,
) -> None:
    digest = msgid_hash(msgid)
    _write(
        REVERT_ACTION,
        f'Inline translation review revert ({locale}) msgid_hash={digest}',
        locale,
        digest,
        {'locale': locale, 'msgid_hash': digest, 'msgstr': old_value},
        {'locale': locale, 'msgid_hash': digest, 'msgstr': new_value, 'reverted_edit_id': reverted_edit_id},
    )


def pick_revertible_edit(rows: Iterable[Any]) -> Optional[Any]:
    """Newest edit row that has not been reverted yet. ``rows`` must be ordered newest first."""
    rows = list(rows)
    reverted = set()
    for row in rows:
        if row.action_type == REVERT_ACTION:
            reverted.add((row.new_values or {}).get('reverted_edit_id'))
    for row in rows:
        if row.action_type == EDIT_ACTION and row.id not in reverted:
            return row
    return None


def find_revertible_edit(msgid: str, locale: str) -> Optional[AdminActionLog]:
    """Latest not-yet-reverted inline edit of this string/locale (its ``old_values`` hold the previous text)."""
    target = f'{locale}:{msgid_hash(msgid)}'
    rows = (
        AdminActionLog.query.filter(
            AdminActionLog.target_type == 'translation',
            AdminActionLog.target_description == target,
            AdminActionLog.action_type.in_((EDIT_ACTION, REVERT_ACTION)),
        )
        .order_by(AdminActionLog.timestamp.desc(), AdminActionLog.id.desc())
        .limit(50)
        .all()
    )
    return pick_revertible_edit(rows)
