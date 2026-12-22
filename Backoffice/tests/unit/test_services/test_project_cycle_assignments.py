"""Unit tests for per-project cycle assignment helpers."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.models.enums import AssignmentScope
from app.models.projects import Project
from app.services.assignments.access_service import campaign_only
from app.services.projects.service import (
    CYCLE_PERIOD_SEP,
    cycle_custom_name_is_generated,
    cycle_period_name,
    ensure_project_cycle_assignment,
    parse_cycle_slot,
    project_cycle_report_title,
)
from tests.factories import create_test_country, create_test_template

pytestmark = pytest.mark.unit


def test_assignment_scope_values():
    assert AssignmentScope.campaign.value == "campaign"
    assert AssignmentScope.project_cycle.value == "project_cycle"


def test_cycle_period_name_truncates_long_reference():
    long_ref = "X" * 95
    name = cycle_period_name(long_ref, "Y1Q1")
    assert len(name) <= 100
    assert name.endswith(f"{CYCLE_PERIOD_SEP}Y1Q1")


def test_parse_cycle_slot_variants():
    assert parse_cycle_slot("Y3Q4") == "Y3Q4"
    assert parse_cycle_slot(f"REF{CYCLE_PERIOD_SEP}Y3Q4") == "Y3Q4"


def test_campaign_only_helper_exists():
    # Import smoke — full query filter covered in integration when DB is available
    assert callable(campaign_only)


def test_generated_cycle_custom_name_matches_the_stored_period():
    form = SimpleNamespace(
        custom_name=f"GA-BGD{CYCLE_PERIOD_SEP}Y1Q1",
        period_name=f"GA-BGD{CYCLE_PERIOD_SEP}Y1Q1",
        project=None,
    )
    assert cycle_custom_name_is_generated(form) is True
    form.custom_name = "Bangladesh Q1"
    assert cycle_custom_name_is_generated(form) is False


def _project(db_session, country, reference="GA-BGD", title="Global Award"):
    project = Project(
        reference=reference,
        title=title,
        country_id=country.id,
        status="Open",
        portfolio="Global Award",
        fund="CBF",
    )
    db_session.add(project)
    db_session.commit()
    return project


def test_new_cycle_assignment_does_not_store_the_code_as_its_name(db_session, app):
    country = create_test_country(db_session)
    template = create_test_template(db_session)
    project = _project(db_session, country)

    assignment, _aes = ensure_project_cycle_assignment(
        project,
        template.id,
        "Y1Q1",
        period_start=date(2026, 9, 17),
        period_end=date(2026, 12, 20),
    )
    db_session.commit()

    assert assignment.period_name == f"GA-BGD{CYCLE_PERIOD_SEP}Y1Q1"
    assert assignment.custom_name is None
    with app.app_context():
        assert assignment.display_name == "Global Award Sep - Dec"
        assert project_cycle_report_title(assignment) == "Global Award Sep - Dec"


def test_reimport_clears_a_generated_cycle_custom_name(db_session, app):
    country = create_test_country(db_session)
    template = create_test_template(db_session)
    project = _project(db_session, country, "GA-KEN")
    assignment, _aes = ensure_project_cycle_assignment(project, template.id, "Y1Q1")
    assignment.custom_name = f"GA-KEN{CYCLE_PERIOD_SEP}Y1Q1"
    assignment.period_start = date(2026, 9, 17)
    assignment.period_end = date(2026, 12, 20)
    db_session.commit()

    again, _aes = ensure_project_cycle_assignment(
        project,
        template.id,
        "Y1Q1",
        period_start=date(2026, 9, 17),
        period_end=date(2026, 12, 20),
    )
    db_session.commit()

    assert again.id == assignment.id
    assert again.custom_name is None
    with app.app_context():
        assert again.display_name == "Global Award Sep - Dec"


def test_a_real_custom_name_is_kept_on_reimport(db_session):
    country = create_test_country(db_session)
    template = create_test_template(db_session)
    project = _project(db_session, country, "GA-NPL")
    assignment, _aes = ensure_project_cycle_assignment(project, template.id, "Y1Q1")
    assignment.custom_name = "Nepal first report"
    db_session.commit()

    again, _aes = ensure_project_cycle_assignment(project, template.id, "Y1Q1")
    db_session.commit()

    assert again.custom_name == "Nepal first report"
    assert again.display_name == "Nepal first report"
