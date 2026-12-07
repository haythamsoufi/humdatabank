"""Review (approve / reject / reopen) and deletion of public submissions (PL-12)."""

from __future__ import annotations

from app.models.enums import PublicSubmissionStatus
from app.utils.common.datetime_helpers import utcnow

_S = PublicSubmissionStatus

# A decision is made once; changing it requires reopening to ``pending`` first so the
# reviewer trail (reviewed_by / reviewed_at) always reflects an explicit step.
ALLOWED_SUBMISSION_TRANSITIONS: dict = {
    _S.pending: frozenset({_S.approved, _S.rejected}),
    _S.approved: frozenset({_S.pending}),
    _S.rejected: frozenset({_S.pending}),
}


class InvalidSubmissionTransition(ValueError):
    """Raised when a status change is not allowed from the submission's current status."""


def _as_status(value) -> PublicSubmissionStatus:
    if isinstance(value, PublicSubmissionStatus):
        return value
    return PublicSubmissionStatus(str(value))


def apply_review_decision(submission, new_status, reviewer_id, *, now=None) -> PublicSubmissionStatus:
    """Validate and apply a status change, recording reviewer and timestamp.

    The caller must have locked the row (``lock_public_submission``) so that the
    status checked here is the current one.
    """
    target = _as_status(new_status)
    current = _as_status(submission.status)
    if target not in ALLOWED_SUBMISSION_TRANSITIONS.get(current, frozenset()):
        raise InvalidSubmissionTransition(
            f"Cannot change a {current.value} submission to {target.value}."
        )
    submission.status = target
    if target == PublicSubmissionStatus.pending:
        submission.reviewed_by_user_id = None
        submission.reviewed_at = None
    else:
        submission.reviewed_by_user_id = reviewer_id
        submission.reviewed_at = now or utcnow()
    return target


def delete_public_submission_cascade(submission) -> dict:
    """Delete a public submission and every child row; return deleted row counts.

    Storage files are removed only after the transaction commits, so a rollback never
    leaves rows pointing at deleted files.
    """
    from app import db
    from app.models import DynamicIndicatorData, DynamicSectionContext, RepeatGroupData, RepeatGroupInstance
    from app.services.assignments.entity_removal import (
        delete_storage_files_after_commit,
        document_storage_paths,
    )

    documents = submission.submitted_documents.all()
    paths = document_storage_paths(documents)
    counts = {"submitted_documents": len(documents)}

    instance_ids = [
        row[0]
        for row in db.session.query(RepeatGroupInstance.id).filter_by(public_submission_id=submission.id).all()
    ]
    counts["repeat_data"] = 0
    if instance_ids:
        counts["repeat_data"] = RepeatGroupData.query.filter(
            RepeatGroupData.repeat_instance_id.in_(instance_ids)
        ).delete(synchronize_session=False)
    counts["repeat_instances"] = RepeatGroupInstance.query.filter_by(
        public_submission_id=submission.id
    ).delete(synchronize_session=False)
    counts["dynamic_indicator_data"] = DynamicIndicatorData.query.filter_by(
        public_submission_id=submission.id
    ).delete(synchronize_session=False)
    counts["dynamic_section_contexts"] = DynamicSectionContext.query.filter_by(
        public_submission_id=submission.id
    ).delete(synchronize_session=False)

    db.session.delete(submission)
    delete_storage_files_after_commit(paths)
    return counts
