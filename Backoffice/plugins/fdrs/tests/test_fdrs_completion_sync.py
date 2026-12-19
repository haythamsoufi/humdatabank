"""FDRS sync recomputes stored assignment completion rates."""
from __future__ import annotations

import os
import sys

_fdrs_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_backoffice_dir = os.path.dirname(os.path.dirname(_fdrs_dir))
for _p in (
    os.path.join(_backoffice_dir, "scripts", "imports"),
    os.path.join(_fdrs_dir, "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fdrs_completion_sync import (  # noqa: E402
    assignment_ids_for_completion_refresh,
    refresh_fdrs_completion_rates,
)


def test_data_api_refresh_covers_synced_years_only():
    assignment_rows = [
        {"period_name": "2024", "iso3": "YEM", "assignment_entity_status_id": 10},
        {"period_name": "2025", "iso3": "YEM", "assignment_entity_status_id": 3050},
        {"period_name": "2025", "iso3": "MDG", "assignment_entity_status_id": 11},
    ]
    ids = assignment_ids_for_completion_refresh(
        assignment_rows=assignment_rows,
        import_rows=[{"assignment_entity_status_id": "3050"}],
        years=[2025],
    )
    assert ids == [11, 3050]


def test_file_import_refresh_uses_row_assignment_ids():
    ids = assignment_ids_for_completion_refresh(
        import_rows=[
            {"assignment_entity_status_id": "42"},
            {"assignment_entity_status_id": 42},
            {"assignment_entity_status_id": ""},
            {"item_id": "9"},
        ],
    )
    assert ids == [42]


def test_dry_run_does_not_refresh():
    called = []
    stats = refresh_fdrs_completion_rates(
        [3050],
        dry_run=True,
        refresh_fn=lambda aes_id: called.append(aes_id) or 79.1,
    )
    assert called == []
    assert stats == {
        "completion_refreshed": 0,
        "completion_changed": 0,
        "completion_errors": 0,
    }


def test_refresh_rewrites_a_stale_stored_rate(app, db_session):
    from app.services.assignments.completion_service import AssignmentCompletionService
    from tests.factories import create_test_assignment_entity_status

    with app.app_context():
        aes = create_test_assignment_entity_status(db_session, status="approved")
        aes.completion_rate = 65.0
        db_session.commit()
        aes_id = aes.id
        template_id = aes.assigned_form.template_id
        version_id = aes.assigned_form.template.published_version_id
        expected = round(
            AssignmentCompletionService.compute_for_assignment(
                aes_id, template_id, version_id
            ).completion_rate,
            1,
        )

        stats = refresh_fdrs_completion_rates([aes_id])
        db_session.refresh(aes)
        assert stats["completion_refreshed"] == 1
        assert stats["completion_changed"] == 1
        assert stats["completion_errors"] == 0
        assert float(aes.completion_rate) == expected
        assert float(aes.completion_rate) != 65.0
