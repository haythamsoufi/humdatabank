"""Import and template rules against the test database: safe template builder, unchanged answers, contact access."""
import datetime as dt
from collections import defaultdict
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormData, FormItem
from app.models.core import UserEntityPermission
from app.models.projects import Project
from plugins.nsd_projects import schedule as nsd_schedule
from plugins.nsd_projects.ensure_templates import _published, describe, ensure_cbf_report_templates
from plugins.nsd_projects.importer import layout, restrictions
from plugins.nsd_projects.importer.apply import Run
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db

QUARTER = layout.TEMPLATE_NAMES["CBF quarter"]


@pytest.fixture
def nsd(db_session):
    country = create_test_country(db_session, name="Nsdland", iso3="NSX", region="Test")
    reports = ensure_cbf_report_templates()
    project = Project(reference="NSD-T-1", country_id=country.id, portfolio="NSD", fund="CBF", status="Open",
                      title="Test project")
    db.session.add(project)
    db.session.commit()
    return SimpleNamespace(country=country, reports=reports, project=project)


def _run():
    r = Run.__new__(Run)
    r.stats = defaultdict(int)
    r._touched = False
    r.uid = None
    r.inactive_contacts = defaultdict(list)
    r.ambiguous_contacts = defaultdict(list)
    r.revoked = []
    return r


def test_templates_are_created_published_with_pdf_and_a_second_run_changes_nothing(nsd):
    assert {r.outcome for r in nsd.reports} == {"created"}
    assert all(r.pdf_export for r in nsd.reports)
    again = ensure_cbf_report_templates()
    assert {r.outcome for r in again} == {"unchanged"}, describe(again)


def test_an_existing_template_is_left_unchanged(nsd):
    _, version = _published(QUARTER)
    item = FormItem.query.filter_by(version_id=version.id, label="OPTIONAL Comments").one()
    item.archived = True
    db.session.commit()

    result = {r.key: r for r in ensure_cbf_report_templates()}
    assert result["CBF quarter"].outcome == "unchanged"
    assert FormItem.query.filter_by(version_id=version.id, label="OPTIONAL Comments", archived=False).count() == 0


def test_an_unchanged_answer_keeps_its_time(nsd):
    aes = nsd_schedule.ensure_project_aes(nsd.project, "Y1Q1")
    db.session.commit()
    _, version = _published(QUARTER)
    item = FormItem.query.filter_by(version_id=version.id, label="Author(s)").one()
    r = _run()
    r.put(aes, item, value="Ana", when=dt.datetime(2026, 1, 5))
    db.session.commit()
    r.put(aes, item, value="Ana")
    db.session.commit()
    fd = FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=item.id).one()
    assert fd.submitted_at == dt.datetime(2026, 1, 5)
    assert r.stats["values"] == 1 and r.stats["values_unchanged"] == 1


def test_users_sheet_assigns_named_groups_and_country_and_skips_the_rest(nsd, db_session):
    from app.models.rbac import RbacRole, RbacUserRole

    focal = create_test_user(db_session, email="focal.nsd@example.org", name="Old")
    inactive = create_test_user(db_session, email="off.nsd@example.org", active=False)
    nsd.project.focal_email = "focal.nsd@example.org"
    nsd.project.manager_email = "new.pm@example.org"
    db.session.commit()

    r = _run()
    r.book = SimpleNamespace(rows={"Users": [
        {"email": "focal.nsd@example.org", "name": "Focal Person", "access_groups": "NSD Focal Points"},
        {"email": "new.pm@example.org", "name": "PM", "access_groups": "NSD PMs"},
        {"email": "off.nsd@example.org", "name": "Off", "access_groups": "NSD Focal Points"},
        {"email": "bad.nsd@example.org", "name": "Bad", "access_groups": "System Managers"},
        {"email": "plain.nsd@example.org", "name": "Plain", "access_groups": ""},
    ]})
    r.lk = SimpleNamespace(access_groups=restrictions.ensure_nsd_access_groups(),
                           editor_role=restrictions.ensure_editor_role(),
                           pm_overview_role=restrictions.ensure_pm_overview_role(), user_ids={})
    r.messages = []
    r.apply_users()
    db.session.commit()

    def grants(user):
        return {(g.entity_type, g.entity_id) for g in UserEntityPermission.query.filter_by(user_id=user.id)}

    def groups(user):
        return {
            code for (code,) in db.session.query(RbacRole.code).join(RbacUserRole, RbacUserRole.role_id == RbacRole.id)
            .filter(RbacUserRole.user_id == user.id)
        }

    focal = db.session.get(type(focal), focal.id)
    assert focal.name == "Focal Person"
    assert "group_nsd_focal_points" in groups(focal)
    assert "group_nsd_pms" not in groups(focal)
    assert grants(focal) == {("country", nsd.country.id)}

    pm = db.session.query(type(focal)).filter_by(email="new.pm@example.org").one()
    assert "group_nsd_pms" in groups(pm)
    assert grants(pm) == {("country", nsd.country.id)}

    assert db.session.get(type(inactive), inactive.id).active is False
    assert "off.nsd@example.org" in r.inactive_contacts
    plain = db.session.query(type(focal)).filter_by(email="plain.nsd@example.org").one()
    assert "group_nsd_focal_points" not in groups(plain)
    assert "group_nsd_pms" not in groups(plain)
    assert db.session.query(type(focal)).filter_by(email="bad.nsd@example.org").first() is None
    assert r.stats["users_rejected"] == 1
