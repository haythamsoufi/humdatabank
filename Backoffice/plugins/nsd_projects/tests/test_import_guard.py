"""The NSD master import and its settings page are System Manager only."""
import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def nsd_active(app):
    """The test database does not activate every plugin. Turn this one on in memory only."""
    manager = app.plugin_manager
    manager.active_plugins.add("nsd_projects")
    yield
    manager.active_plugins.discard("nsd_projects")


def test_system_manager_can_open_the_import(nsd_active, logged_in_sm_client):
    page = logged_in_sm_client.get("/admin/plugins/nsd_projects/settings?tab=import")
    assert page.status_code == 200, page.status_code
    assert b'data-tab="import"' in page.data
    sample = logged_in_sm_client.get("/admin/nsd-import/sample")
    assert sample.status_code == 200


def test_plugin_manager_who_is_not_a_system_manager_is_refused(nsd_active, logged_in_client):
    page = logged_in_client.get("/admin/plugins/nsd_projects/settings?tab=import")
    assert page.status_code in (302, 403)
    upload = logged_in_client.post(
        "/admin/nsd-import/upload",
        data="{}",
        content_type="application/json",
    )
    assert upload.status_code == 403
    delete = logged_in_client.post("/admin/nsd-import/stored/" + ("a" * 32) + "/delete")
    assert delete.status_code in (302, 403)
