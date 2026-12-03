"""Programme (project) hooks of the plugin manager: how answers of several plugins combine, and what is dropped."""
import logging
from types import SimpleNamespace

from app.plugins.manager import PluginManager


class _Plugin:
    def __init__(self, **answers):
        self.answers = answers

    def get_portfolio_tabs(self, portfolio_key, projects, monitoring):
        return self.answers.get("tabs", [])

    def get_portfolio_team_permissions(self):
        return self.answers.get("teams", {})

    def get_project_overview_url(self, project, user):
        return self.answers.get("urls", {}).get(project.id)

    def get_project_report_layout(self, assigned_form):
        if self.answers.get("layout_raises"):
            raise RuntimeError("broken plugin")
        return self.answers.get("layout")

    def get_landing_url(self, user):
        return self.answers.get("landing")


def _manager(*plugins):
    manager = PluginManager.__new__(PluginManager)
    manager.logger = logging.getLogger("test-plugin-manager")
    ordered = {f"p{i}": plugin for i, plugin in enumerate(plugins)}
    manager._integrating_plugins = lambda: ordered
    return manager


def test_programme_tabs_keep_core_ids_and_the_first_plugin_per_id():
    first = _Plugin(tabs=[
        {"id": "deadlines", "label": "Deadlines", "url": "/a"},
        {"id": "monitoring", "label": "Mine", "html": "<p>x</p>"},   # core's own tab: dropped
        {"id": "", "label": "No id", "url": "/b"},                    # no id: dropped
        {"id": "empty", "label": "Nothing to show"},                  # no url or html: dropped
    ])
    second = _Plugin(tabs=[{"id": "deadlines", "label": "Other", "url": "/c"}, {"id": "map", "label": "Map", "url": "/d"}])
    tabs = _manager(first, second).get_portfolio_tabs("NSD", [], {})
    assert [(t["id"], t["url"]) for t in tabs] == [("deadlines", "/a"), ("map", "/d")]


def test_programme_team_permissions_first_plugin_wins():
    manager = _manager(_Plugin(teams={"NSD": "admin.nsd_funds.manage"}), _Plugin(teams={"NSD": "other", "DREF": "dref.team"}))
    assert manager.get_portfolio_team_permissions() == {"NSD": "admin.nsd_funds.manage", "DREF": "dref.team"}


def test_project_page_urls_first_plugin_wins_per_project():
    projects = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
    manager = _manager(_Plugin(urls={1: "/nsd/1"}), _Plugin(urls={1: "/other/1", 2: "/other/2"}))
    assert manager.get_project_overview_urls(projects, user=None) == {1: "/nsd/1", 2: "/other/2"}


def test_report_layout_skips_a_broken_plugin():
    manager = _manager(_Plugin(layout_raises=True), _Plugin(layout="plain"))
    assert manager.get_project_report_layout(SimpleNamespace(project_id=1)) == "plain"
    assert _manager(_Plugin()).get_project_report_layout(SimpleNamespace(project_id=1)) is None


def test_landing_first_answer_wins():
    assert _manager(_Plugin(), _Plugin(landing="/x"), _Plugin(landing="/y")).get_landing_url(None) == "/x"


def test_a_programme_team_follows_its_own_programme_only(monkeypatch):
    from app.services.organization.authorization_service import AuthorizationService

    held = {"admin.nsd_funds.manage"}
    monkeypatch.setattr(AuthorizationService, "has_rbac_permission", staticmethod(lambda user, code: code in held))
    monkeypatch.setattr(AuthorizationService, "portfolio_team_permission",
                        staticmethod(lambda key: {"NSD": "admin.nsd_funds.manage"}.get(key)))
    assert AuthorizationService.can_follow_portfolio(object(), "NSD") is True
    assert AuthorizationService.can_follow_portfolio(object(), "DREF") is False
    held.add("admin.projects.view_all")
    assert AuthorizationService.can_follow_portfolio(object(), "DREF") is True
