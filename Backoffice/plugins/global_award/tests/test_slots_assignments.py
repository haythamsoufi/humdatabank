"""Production keeps one Global Award assignment per cycle; staging assigns both forms."""

from __future__ import annotations

import pytest

from app.extensions import db
from app.models import AssignedForm, FormTemplate, FormTemplateVersion, Project
from app.models.enums import AssignmentScope, FormTemplateVersionStatusValue
from plugins.global_award.constants import PORTFOLIO, TEMPLATE_NAME, TEMPLATE_NAME_SLOTS
from plugins.global_award.importer.apply import _assign_award_cycles, slots_assignments_allowed
from plugins.global_award.importer.schedule import official_cycles
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db


def _published(db_session, name):
    user = create_test_user(db_session)
    template = FormTemplate(created_by=user.id, owned_by=user.id)
    db.session.add(template)
    db.session.flush()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=name,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id
    return template


def _project(db_session):
    country = create_test_country(db_session, name="Guardland", iso3="GRD", iso2="GR", region="Africa")
    project = Project(
        reference="GA-GRD",
        portfolio=PORTFOLIO,
        title="Global Award",
        country_id=country.id,
        status="Open",
        plan_data={"source": "marc_logframe", "indicators": []},
    )
    db.session.add(project)
    db.session.flush()
    return project


def _assignment_count(project, template):
    return AssignedForm.query.filter_by(
        project_id=project.id,
        template_id=template.id,
        scope=AssignmentScope.project_cycle.value,
    ).count()


def test_slots_assignments_are_skipped_in_production(app):
    previous = app.config.get("FLASK_CONFIG")
    try:
        app.config["FLASK_CONFIG"] = "production"
        assert slots_assignments_allowed() is False
        app.config["FLASK_CONFIG"] = "staging"
        assert slots_assignments_allowed() is True
        app.config["FLASK_CONFIG"] = "development"
        assert slots_assignments_allowed() is True
        app.config["FLASK_CONFIG"] = "testing"
        assert slots_assignments_allowed() is True
    finally:
        app.config["FLASK_CONFIG"] = previous


def test_production_import_assigns_only_the_official_form(app, db_session):
    official = _published(db_session, TEMPLATE_NAME)
    slots = _published(db_session, TEMPLATE_NAME_SLOTS)
    project = _project(db_session)
    db.session.commit()
    cycles = official_cycles()
    previous = app.config.get("FLASK_CONFIG")
    try:
        app.config["FLASK_CONFIG"] = "staging"
        warnings = []
        count, _removed, assigned = _assign_award_cycles([project], official, slots, cycles, warnings)
        db.session.commit()
        assert assigned is True
        assert count == len(cycles) * 2
        assert _assignment_count(project, official) == len(cycles)
        assert _assignment_count(project, slots) == len(cycles)

        app.config["FLASK_CONFIG"] = "production"
        warnings = []
        count, _removed, assigned = _assign_award_cycles([project], official, slots, cycles, warnings)
        db.session.commit()
        assert assigned is False
        assert count == len(cycles)
        assert _assignment_count(project, official) == len(cycles)
        assert _assignment_count(project, slots) == 0
        assert any("Production created reporting assignments only" in warning for warning in warnings)
    finally:
        app.config["FLASK_CONFIG"] = previous
