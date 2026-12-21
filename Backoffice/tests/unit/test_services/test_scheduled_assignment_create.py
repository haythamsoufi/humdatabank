"""Scheduled campaign assignment create processor."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from app.models.assignments import (
    AssignedForm,
    AssignmentEntityStatus,
    ScheduledAssignmentCreate,
)
from app.services.assignments.scheduled_create import (
    process_due_scheduled_assignment_creates,
    schedule_campaign_assignment_create,
)
from app.utils.common.datetime_helpers import naive_utc, utcnow
from tests.factories import create_test_admin, create_test_country, create_test_template

pytestmark = [pytest.mark.unit]


def _payload(template_id, country_id, period_name, **overrides):
    data = {
        "template_id": template_id,
        "period_name": period_name,
        "country_ids": [country_id],
        "send_notifications": False,
        "notify_admins": False,
        "confirm_duplicate": False,
    }
    data.update(overrides)
    return data


def _schedule_due(db_session, admin, template, country, period_name, **payload_overrides):
    row = schedule_campaign_assignment_create(
        _payload(template.id, country.id, period_name, **payload_overrides),
        utcnow() + timedelta(days=1),
        actor_user_id=admin.id,
    )
    row.scheduled_for = naive_utc(utcnow() - timedelta(minutes=1))
    db_session.commit()
    return row


class TestProcessDueScheduledAssignmentCreates:
    def test_creates_assignment_and_entities(self, app, db_session):
        admin = create_test_admin(db_session)
        template = create_test_template(db_session)
        country = create_test_country(db_session)
        row = _schedule_due(db_session, admin, template, country, "DueSchedulePeriod")

        with patch(
            "app.services.assignments.scheduled_create.start_assignment_notification_job"
        ) as start_job:
            processed = process_due_scheduled_assignment_creates()

        assert processed == 1
        start_job.assert_not_called()
        db_session.refresh(row)
        assert row.status == "completed"
        assignment = AssignedForm.query.filter_by(
            template_id=template.id, period_name="DueSchedulePeriod"
        ).one()
        assert row.created_assignment_id == assignment.id
        assert AssignmentEntityStatus.query.filter_by(
            assigned_form_id=assignment.id, entity_id=country.id
        ).count() == 1

    def test_queues_notifications_when_requested(self, app, db_session):
        admin = create_test_admin(db_session)
        template = create_test_template(db_session)
        country = create_test_country(db_session)
        row = _schedule_due(
            db_session,
            admin,
            template,
            country,
            "DueNotifyPeriod",
            send_notifications=True,
            notify_admins=True,
        )

        with patch(
            "app.services.assignments.scheduled_create.start_assignment_notification_job"
        ) as start_job:
            processed = process_due_scheduled_assignment_creates()

        assert processed == 1
        start_job.assert_called_once()
        db_session.refresh(row)
        assert row.status == "completed"

    def test_queues_notifications_without_creator(self, app, db_session):
        admin = create_test_admin(db_session)
        template = create_test_template(db_session)
        country = create_test_country(db_session)
        row = _schedule_due(
            db_session,
            admin,
            template,
            country,
            "DueNoCreatorPeriod",
            send_notifications=True,
        )
        row.created_by_user_id = None
        db_session.commit()

        with patch(
            "app.services.assignments.scheduled_create.start_assignment_notification_job"
        ) as start_job:
            processed = process_due_scheduled_assignment_creates()

        assert processed == 1
        start_job.assert_called_once()
        db_session.refresh(row)
        assert row.status == "completed"

    def test_marks_failed_when_template_unpublished(self, app, db_session):
        admin = create_test_admin(db_session)
        template = create_test_template(db_session)
        country = create_test_country(db_session)
        row = _schedule_due(db_session, admin, template, country, "DueUnpublishedPeriod")
        template.published_version_id = None
        db_session.commit()

        processed = process_due_scheduled_assignment_creates()
        assert processed == 0
        db_session.refresh(row)
        assert row.status == "failed"
        assert row.last_error
        assert AssignedForm.query.filter_by(period_name="DueUnpublishedPeriod").first() is None
        assert ScheduledAssignmentCreate.query.get(row.id).status == "failed"
