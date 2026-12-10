"""Importer label aliases and nsd_list checks. Existing stored lists still load."""
from collections import defaultdict
from types import SimpleNamespace

from plugins.nsd_projects.importer.apply import Lookups, Run
from plugins.nsd_projects.plugin import NsdListFieldType


def test_importer_accepts_the_old_and_new_wording():
    lookups = Lookups.__new__(Lookups)
    labels = {name.casefold() for name in lookups._labels_for("Author(s)")}
    assert "author(s)" in labels
    assert "review author(s)" in labels
    renamed = {name.casefold() for name in lookups._labels_for(
        "During the course of your initiative, were there any major changes to the scope, timeline, budget or means of implementation? If so, what adjustments were made and why?"
    )}
    assert "major changes from the original plan" in renamed


def test_nsd_list_keeps_today_values_and_rejects_a_bad_new_row():
    field = NsdListFieldType()
    old = field.normalize_value({"rows": [{"name": "Partner"}]}, {"columns": [{"key": "name", "label": "Name"}]})
    assert old == {"rows": [{"name": "Partner"}]}
    assert field.validate_value(old, {"columns": [{"key": "name"}]}) is None

    config = {"columns": [
        {"key": "type", "label": "Type", "type": "select", "options": ["Donors"], "required": True},
        {"key": "who", "label": "Who", "type": "text"},
    ]}
    bad = field.normalize_value({"rows": [{"type": "Other", "who": ""}]}, config)
    assert field.validate_value(bad, config)
    good = field.normalize_value({"rows": [{"type": "Donors", "who": "Ana"}]}, config)
    assert field.validate_value(good, config) is None


def test_explore_data_context_failure_does_not_raise():
    from plugins.nsd_projects.plugin import NsdProjectsPlugin

    plugin = NsdProjectsPlugin.__new__(NsdProjectsPlugin)

    def boom(*_a, **_k):
        raise RuntimeError("tab context")

    plugin._nsd_panel_context = boom
    ctx = plugin.get_panel_render_context({}, "nsd_funds")
    assert ctx["nsd_my_projects"] == []
    assert ctx["explore_first_tab"] == "nsd_funds"


def _run_with(lookups):
    run = Run.__new__(Run)
    run.lk = lookups
    run.stats = defaultdict(int)
    run.calls = []
    run.put = lambda *a, **k: run.calls.append(("put", k.get("dtype"), k.get("disagg")))
    run.repeat_rows = lambda *a, **k: run.calls.append(("repeat", a[2], a[3]))
    run.note = lambda message: run.calls.append(("note", message))
    return run


def test_follow_up_and_partners_follow_whichever_shape_the_template_has():
    """A new template stores tables. A template built earlier stores a repeat section and nsd_list items."""
    matrix = SimpleNamespace(id=1, item_type="matrix", section_id=1)
    old_list = SimpleNamespace(id=2, item_type="plugin", section_id=2)
    new = Lookups.__new__(Lookups)
    new.templates = {
        "CBF quarter": {
            "items": {"last quarter action points": [matrix], "other": [matrix]},
            "sections": {},
            "sections_by_name": {},
        }
    }
    run = _run_with(new)
    run._follow_up(
        None, "CBF quarter", "Last quarter action points", "Last quarter action points (optional)",
        [{"action": "Call", "follow_up": ""}],
        (("Action Points", "action"), ("Follow up/comments", "follow_up")),
        {"Action point": "action", "Follow up / comments": "follow_up"}, None,
    )
    run._partner_list(None, "CBF quarter", "Other", ["Red Cross"], None, kind="other")
    assert run.calls[0][0] == "put" and run.calls[0][1] == "matrix"
    assert "Action Points" in next(iter(run.calls[0][2].values())) or any(
        "Action Points" in key for key in run.calls[0][2]
    )
    assert run.calls[1][1] == "matrix"

    old = Lookups.__new__(Lookups)
    old.templates = {
        "CBF quarter": {
            "items": {"other partners": [old_list]},
            "sections": {},
            "sections_by_name": {"last quarter action points (optional)": SimpleNamespace(id=9)},
        }
    }
    run = _run_with(old)
    run._follow_up(
        None, "CBF quarter", "Last quarter action points", "Last quarter action points (optional)",
        [{"action": "Call", "follow_up": "Done"}],
        (("Action Points", "action"), ("Follow up/comments", "follow_up")),
        {"Action point": "action", "Follow up / comments": "follow_up"}, None,
    )
    run._partner_list(None, "CBF quarter", "Other", ["Red Cross"], None, kind="other")
    assert run.calls[0][0] == "repeat"
    assert run.calls[0][1] == "Last quarter action points (optional)"
    assert run.calls[0][2] == [{"action": "Call", "follow_up": "Done"}]
    assert run.calls[1][1] == "plugin"
    assert run.calls[1][2] == [{"name": "Red Cross"}]
    assert run.stats["items_skipped"] == 0


def test_a_non_nsd_page_does_not_build_badge_context(monkeypatch):
    import plugins.nsd_projects.badges as badges

    badges._TEMPLATE_IDS = {42}

    def boom():
        raise AssertionError("badge context was built for a non-NSD page")

    monkeypatch.setattr(badges.data, "Ctx", boom)
    aes = SimpleNamespace(assigned_form=SimpleNamespace(template_id=7))
    assert badges.assignment_badges([aes]) == {}
    assert badges.project_report_answers([{"aes_id": 1, "template_id": 7}]) == {}
    badges.clear_template_id_cache()


def test_a_country_grant_failure_does_not_raise(monkeypatch):
    import plugins.nsd_projects.access_on_create as access

    monkeypatch.setattr(access, "_plugin_active", lambda: True)

    class Broken:
        def begin_nested(self):
            raise RuntimeError("grant failed")

    access.grant_for_new_user(None, Broken(), SimpleNamespace(email="a@example.org", id=1))
