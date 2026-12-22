"""Global Award and NSD settings use the shared Excel import tab."""
import pytest


def _page(client, path):
    resp = client.get(path)
    if resp.status_code == 404:
        pytest.skip("plugin is not active in this test app")
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


@pytest.fixture
def import_plugins_active(app):
    """The test database does not activate every plugin. Turn these on in memory only."""
    manager = app.plugin_manager
    wanted = ("global_award", "nsd_projects")
    added = [plugin_id for plugin_id in wanted if plugin_id not in manager.active_plugins]
    for plugin_id in added:
        manager.active_plugins.add(plugin_id)
    yield
    for plugin_id in added:
        manager.active_plugins.discard(plugin_id)


@pytest.mark.unit
def test_global_award_import_tab_uses_the_standard_dropzone(import_plugins_active, logged_in_sm_client):
    html = _page(logged_in_sm_client, "/admin/plugins/global_award/settings?tab=import")
    assert 'data-tab="import"' in html
    # One upload slot per workbook: the logframe and the sectoral interventions.
    assert 'id="ga-import-subtabs"' in html
    assert 'id="ga-import-panel-logframe"' in html
    assert 'id="ga-import-panel-sectoral"' in html
    assert 'id="ga-logframe-dropzone"' in html
    assert 'id="ga-sectoral-dropzone"' in html
    assert html.count('name="slot"') >= 2
    assert "Files on disk" in html
    assert "Last import" in html
    assert "Change logs" in html
    assert 'type="file"' in html
    assert "excel-io-dropzone" in html
    assert "Import this file" in html or "No logframe workbook is on disk yet" in html


@pytest.mark.unit
def test_nsd_import_tab_uses_the_standard_dropzone(import_plugins_active, logged_in_sm_client):
    html = _page(logged_in_sm_client, "/admin/plugins/nsd_projects/settings?tab=import")
    assert 'data-tab="import"' in html
    assert 'id="nsd-import-dropzone"' in html
    assert "Files on disk" in html
    assert "Last import" in html
    assert "Change logs" in html
    assert "excel-io-dropzone" in html
    assert 'id="nsdi-file"' not in html
    assert "data-delete-url=" in html
