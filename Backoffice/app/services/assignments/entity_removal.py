"""Removal of assignment entity rows and their dependent data (PL-3, PL-13).

Design choice (PL-3): removal stays a *hard delete* guarded by status rules rather than
a soft delete. A soft delete would need a ``deleted_at`` column on
``assignment_entity_status`` and a filter in every one of the ~dozens of AES queries
(dashboards, exports, metrics); the risk of a missed filter exposing "removed" data is
worse than the guard. Instead:

* entities in ``ENTITY_REMOVAL_PROTECTED_STATUSES`` (submitted / approved /
  sent_for_review) are refused unless the caller explicitly forces the removal AND
  holds ``admin.assignments.delete`` (see ``can_force_entity_removal``);
* the deleted row counts are returned so callers can put them in the audit entry;
* uploaded files are removed from storage only after the DB transaction commits
  (``delete_storage_files_after_commit``), so a rollback never orphans DB rows
  pointing at missing files.
"""

from __future__ import annotations

import logging
from typing import Iterable

from app.models.enums import AssignmentEntityStatusValue

logger = logging.getLogger(__name__)

FORCE_REMOVAL_PERMISSION = "admin.assignments.delete"

ENTITY_REMOVAL_PROTECTED_STATUSES = frozenset(
    {
        AssignmentEntityStatusValue.submitted.value,
        AssignmentEntityStatusValue.approved.value,
        AssignmentEntityStatusValue.sent_for_review.value,
    }
)


def _status_text(aes) -> str:
    status = getattr(aes, "status", None)
    return status.value if hasattr(status, "value") else str(status or "")


def is_protected_for_removal(aes) -> bool:
    """True when removing ``aes`` would destroy submitted / approved / in-review data."""
    return _status_text(aes) in ENTITY_REMOVAL_PROTECTED_STATUSES


def can_force_entity_removal(user) -> bool:
    """Only holders of ``admin.assignments.delete`` (or system managers) may force."""
    from app.services.organization.authorization_service import AuthorizationService

    return bool(AuthorizationService.has_rbac_permission(user, FORCE_REMOVAL_PERMISSION))


def document_storage_paths(documents: Iterable) -> list[tuple[str, str]]:
    """``(category, rel_path)`` pairs for the main file and thumbnail of each document."""
    from app.services.platform import storage_service as _storage

    paths: list[tuple[str, str]] = []
    for doc in documents:
        for rel in (getattr(doc, "storage_path", None), getattr(doc, "thumbnail_relative_path", None)):
            if rel:
                paths.append((_storage.submitted_document_rel_storage_category(rel), rel))
    return paths


def _delete_storage_files(paths: list[tuple[str, str]]) -> None:
    from app.services.platform import storage_service as _storage

    for category, rel in paths:
        try:
            _storage.delete(category, rel)
        except Exception as exc:  # best effort: the DB commit already succeeded
            logger.warning("Post-commit storage delete failed for %s/%s: %s", category, rel, exc)


def delete_storage_files_after_commit(paths: Iterable[tuple[str, str]]) -> None:
    """Queue storage deletions to run only after the request transaction commits."""
    paths = list(paths)
    if not paths:
        return
    from app.utils.database.transactions import register_post_commit

    register_post_commit(_delete_storage_files, paths)


def delete_assignment_entity_status_with_children(aes) -> dict:
    """Delete an AssignmentEntityStatus and all dependent rows; return deleted row counts.

    Removes FormData, notes, DynamicIndicatorData, DynamicSectionContext, repeat
    instances/data and SubmittedDocument rows, then the AES itself. Storage files of
    the deleted ``SubmittedDocument`` rows are scheduled for deletion after commit.
    """
    from app import db
    from app.models import AssignmentEntityStatusNote, SubmittedDocument
    from app.models.forms import (
        DynamicIndicatorData,
        DynamicSectionContext,
        FormData,
        RepeatGroupData,
        RepeatGroupInstance,
    )

    counts = {
        "form_data": 0,
        "notes": 0,
        "dynamic_indicator_data": 0,
        "dynamic_section_contexts": 0,
        "repeat_instances": 0,
        "repeat_data": 0,
        "submitted_documents": 0,
    }
    counts["form_data"] = FormData.query.filter_by(
        assignment_entity_status_id=aes.id
    ).delete(synchronize_session=False)
    counts["notes"] = AssignmentEntityStatusNote.query.filter_by(
        assignment_entity_status_id=aes.id
    ).delete(synchronize_session=False)
    counts["dynamic_indicator_data"] = DynamicIndicatorData.query.filter_by(
        assignment_entity_status_id=aes.id
    ).delete(synchronize_session=False)
    counts["dynamic_section_contexts"] = DynamicSectionContext.query.filter_by(
        assignment_entity_status_id=aes.id
    ).delete(synchronize_session=False)

    instances = RepeatGroupInstance.query.filter_by(assignment_entity_status_id=aes.id).all()
    if instances:
        instance_ids = [inst.id for inst in instances]
        counts["repeat_data"] = RepeatGroupData.query.filter(
            RepeatGroupData.repeat_instance_id.in_(instance_ids)
        ).delete(synchronize_session=False)
        for inst in instances:
            db.session.delete(inst)
        counts["repeat_instances"] = len(instances)

    documents = SubmittedDocument.query.filter_by(assignment_entity_status_id=aes.id).all()
    paths = document_storage_paths(documents)
    counts["submitted_documents"] = SubmittedDocument.query.filter_by(
        assignment_entity_status_id=aes.id
    ).delete(synchronize_session=False)
    delete_storage_files_after_commit(paths)

    db.session.delete(aes)
    return counts


def merge_counts(total: dict, part: dict) -> dict:
    """Add ``part`` row counts into ``total`` (in place) and return it."""
    for key, value in part.items():
        total[key] = int(total.get(key, 0)) + int(value or 0)
    return total
