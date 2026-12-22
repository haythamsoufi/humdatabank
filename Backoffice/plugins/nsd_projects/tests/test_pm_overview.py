"""The entry-form My projects link opens the NSD project list, not the assignments grid."""
import pytest

from app.extensions import db
from app.models.projects import Project
from plugins.nsd_projects.ensure_templates import ensure_cbf_report_templates
from tests.factories import create_test_country

pytestmark = pytest.mark.db


@pytest.fixture
def nsd_active(app):
    manager = app.plugin_manager
    manager.active_plugins.add("nsd_projects")
    yield
    manager.active_plugins.discard("nsd_projects")


def test_pm_overview_lists_nsd_projects_named_for_the_user(nsd_active, logged_in_sm_client, db_session):
    ensure_cbf_report_templates()
    country = create_test_country(db_session, name="Pmland", iso3="PMX", region="Test")
    email = "test_sm@example.com"
    mine = Project(
        reference="NSD-PM-MINE", country_id=country.id, portfolio="NSD", fund="CBF", status="Open",
        title="My NSD project", manager_email=email, manager_name="Test Manager",
    )
    other = Project(
        reference="NSD-PM-OTHER", country_id=country.id, portfolio="Health", fund="CBF", status="Open",
        title="Not an NSD project", manager_email=email,
    )
    db.session.add_all([mine, other])
    db.session.commit()

    page = logged_in_sm_client.get("/nsd-funds/pm-overview")

    assert page.status_code == 200
    assert "/admin/assignments" not in (page.headers.get("Location") or "")
    assert b"My NSD project" in page.data
    assert b"NSD-PM-MINE" in page.data
    assert b"Not an NSD project" not in page.data
    assert b'href="/nsd-funds/projects/NSD-PM-MINE"' in page.data


def test_pm_project_page_renders_for_a_visible_project(nsd_active, logged_in_sm_client, db_session):
    ensure_cbf_report_templates()
    country = create_test_country(db_session, name="Pmland", iso3="PMX", region="Test")
    project = Project(
        reference="NSD-PM-MINE", country_id=country.id, portfolio="NSD", fund="CBF", status="Open",
        title="My NSD project", manager_email="test_sm@example.com", manager_name="Test Manager",
    )
    db.session.add(project)
    db.session.commit()

    page = logged_in_sm_client.get("/nsd-funds/projects/NSD-PM-MINE")

    assert page.status_code == 200
    assert b"My NSD project" in page.data
    assert b"NSD-PM-MINE" in page.data
    assert b"Project Information" in page.data
