"""Global Award imports restrict each country project to the Global Award access group."""

from __future__ import annotations

import pytest

from app.extensions import db
from app.models import AssignedForm, FormTemplate, FormTemplateVersion, Project
from app.models.enums import AssignmentScope, FormTemplateVersionStatusValue
from app.models.projects import ProjectAssignment
from app.models.rbac import ROLE_KIND_GROUP, RbacRole, RbacUserRole
from app.services.assignments.access_service import invalidate_cache, user_can_access_assigned_form
from plugins.global_award.constants import ACCESS_GROUP_CODE, PORTFOLIO, TEMPLATE_NAME
from plugins.global_award.importer.access import restrict_award_projects
from plugins.global_award.importer.sectoral_apply import import_sectoral
from plugins.global_award.plugin import GlobalAwardPlugin
from plugins.global_award.tests.test_sectoral_import import _workbook_bytes
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db


def _published_template(db_session):
    user = create_test_user(db_session)
    template = FormTemplate(created_by=user.id, owned_by=user.id)
    db.session.add(template)
    db.session.flush()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=TEMPLATE_NAME,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id
    return template


def _award_project(db_session, template, *, iso3="TLD", name="Testland", extra_group=None):
    country = create_test_country(db_session, name=name, iso3=iso3, region="Africa")
    project = Project(
        reference=f"GA-{iso3}",
        portfolio=PORTFOLIO,
        title=f"Global Award — {name}",
        country_id=country.id,
        status="Open",
        plan_data={"source": "marc_logframe", "indicators": []},
    )
    db.session.add(project)
    db.session.flush()
    assignment = AssignedForm(
        template_id=template.id,
        period_name=f"{project.reference} · Y1Q1",
        scope=AssignmentScope.project_cycle.value,
        project_id=project.id,
        is_active=True,
    )
    db.session.add(assignment)
    db.session.flush()
    if extra_group is not None:
        assignment.allowed_roles = [extra_group]
    db.session.commit()
    return project, assignment


def test_restrict_ticks_the_group_on_the_project_and_its_reports(db_session):
    template = _published_template(db_session)
    finance = RbacRole(code="group_finance", name="Finance", kind=ROLE_KIND_GROUP)
    db.session.add(finance)
    db.session.flush()
    project, assignment = _award_project(db_session, template, extra_group=finance)
    other = Project(
        reference="NSD-TLD",
        portfolio="NSD",
        title="NSD project",
        country_id=project.country_id,
        status="Open",
    )
    db.session.add(other)
    db.session.commit()

    result = restrict_award_projects()
    db.session.commit()

    group = RbacRole.query.filter_by(code=ACCESS_GROUP_CODE).one()
    settings = ProjectAssignment.query.filter_by(project_id=project.id).one()
    db.session.refresh(assignment)
    assert result["group_created"] is True
    assert settings.role_id_list() == sorted([finance.id, group.id])
    assert {role.id for role in assignment.allowed_roles} == {finance.id, group.id}
    assert ProjectAssignment.query.filter_by(project_id=other.id).first() is None

    again = restrict_award_projects()
    db.session.commit()
    assert again["group_created"] is False
    assert again["projects_restricted"] == 0
    assert again["reports_restricted"] == 0


def test_a_user_outside_the_group_cannot_open_the_report(db_session):
    template = _published_template(db_session)
    _project, assignment = _award_project(db_session, template)
    restrict_award_projects()
    db.session.commit()

    group = RbacRole.query.filter_by(code=ACCESS_GROUP_CODE).one()
    outsider = create_test_user(db.session, email="outsider-ga@example.com")
    insider = create_test_user(db.session, email="insider-ga@example.com")
    manager = create_test_user(db.session, email="manager-ga@example.com", role="system_manager")
    db.session.add(RbacUserRole(user_id=insider.id, role_id=group.id))
    db.session.commit()
    invalidate_cache()

    assert user_can_access_assigned_form(outsider, assignment.id) is False
    assert user_can_access_assigned_form(insider, assignment.id) is True
    assert user_can_access_assigned_form(manager, assignment.id) is True


def test_sectoral_import_restricts_existing_projects(db_session):
    template = _published_template(db_session)
    testland = create_test_country(db_session, name="Testland", iso3="TLD", region="Africa")
    otherland = create_test_country(db_session, name="Otherland", iso3="OTH", region="Africa")
    assignments = []
    for country in (testland, otherland):
        project = Project(
            reference=f"GA-{country.iso3}",
            portfolio=PORTFOLIO,
            title=f"Global Award — {country.name}",
            country_id=country.id,
            plan_data={"source": "marc_logframe", "indicators": []},
        )
        db.session.add(project)
        db.session.flush()
        assignment = AssignedForm(
            template_id=template.id,
            period_name=f"{project.reference} · Y1Q1",
            scope=AssignmentScope.project_cycle.value,
            project_id=project.id,
            is_active=True,
        )
        db.session.add(assignment)
        assignments.append(assignment)
    db.session.commit()

    preview = import_sectoral(_workbook_bytes(), dry_run=True)
    assert preview["dry_run"] is True
    assert RbacRole.query.filter_by(code=ACCESS_GROUP_CODE).count() == 0
    assert all(not assignment.allowed_roles for assignment in assignments)

    report = import_sectoral(_workbook_bytes())
    group = RbacRole.query.filter_by(code=ACCESS_GROUP_CODE).one()
    assert report["projects_restricted"] == 2
    assert report["reports_restricted"] == 2
    for assignment in assignments:
        db.session.refresh(assignment)
        assert group in assignment.allowed_roles
        settings = ProjectAssignment.query.filter_by(project_id=assignment.project_id).one()
        assert settings.role_id_list() == [group.id]


def test_only_global_award_projects_require_the_group(db_session):
    del db_session
    plugin = GlobalAwardPlugin()

    class FakeProject:
        portfolio = "NSD"

    assert plugin.project_report_audience(FakeProject(), "Y1Q1") == []
    FakeProject.portfolio = PORTFOLIO
    role_ids = plugin.project_report_audience(FakeProject(), "Y1Q1")
    group = RbacRole.query.filter_by(code=ACCESS_GROUP_CODE).one()
    assert role_ids == [group.id]
