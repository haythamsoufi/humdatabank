"""The FDRS sync repairs network-support matrices that do not read the national society list."""
from __future__ import annotations

import os
import sys

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
for p in (backoffice_dir, fdrs_scripts):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_template_check import (  # noqa: E402
    ensure_network_support_matrix_config,
    plan_network_support_matrix_fix,
)


def _good_config(**over):
    mc = {
        "type": "matrix",
        "row_mode": "list_library",
        "lookup_list_id": "national_society",
        "list_display_column": "name",
        "list_filters": [],
        "columns": [{"name": "Funding Received", "type": "number"}],
    }
    mc.update(over)
    return mc


def test_correct_matrix_needs_no_fix():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="national_society", list_display_column="name", matrix_config=_good_config()
    )
    assert plan["needs_fix"] is False
    assert plan["problems"] == []


def test_missing_custom_list_is_flagged():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="1",
        list_display_column="National Society Name",
        matrix_config=_good_config(lookup_list_id=1, list_display_column="National Society Name"),
        lookup_list_exists=False,
    )
    assert plan["needs_fix"] is True
    assert any("does not exist" in p for p in plan["problems"])
    assert any("display column" in p for p in plan["problems"])


def test_drift_between_columns_and_config_copy_is_flagged():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="national_society",
        list_display_column="name",
        matrix_config=_good_config(lookup_list_id=1),
    )
    assert plan["needs_fix"] is True


def test_hybrid_row_mode_is_accepted():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="national_society",
        list_display_column="name",
        matrix_config=_good_config(row_mode="hybrid"),
    )
    assert plan["needs_fix"] is False


def test_americas_filter_is_flagged():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="national_society",
        list_display_column="name",
        matrix_config=_good_config(list_filters=[{"column": "region", "operator": "equals", "value": "Americas"}]),
    )
    assert plan["needs_fix"] is True
    assert any("list_filters" in p for p in plan["problems"])


def test_filters_on_the_item_column_are_flagged():
    plan = plan_network_support_matrix_fix(
        lookup_list_id="national_society",
        list_display_column="name",
        matrix_config=_good_config(),
        list_filters_json=[{"column": "region", "operator": "equals", "value": "Americas"}],
    )
    assert plan["needs_fix"] is True


def _matrix_item(db_session, template, section, label, **config_over):
    from tests.factories import create_test_item

    mc = _good_config(lookup_list_id=1, list_display_column="National Society Name")
    mc.update(config_over)
    return create_test_item(
        db_session,
        section,
        template,
        item_type="matrix",
        label=label,
        config={"matrix_config": mc},
        lookup_list_id="1",
        list_display_column="National Society Name",
    )


def test_ensure_repoints_item_to_national_society_list(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        item = _matrix_item(db_session, template, section, "Support received")
        other = _matrix_item(db_session, template, section, "Support given")

        stats = ensure_network_support_matrix_config(
            template_id=template.id, items=[(item.id, "received"), (other.id, "given")]
        )

        assert stats["checked"] == 2
        assert stats["fixed"] == 2
        db_session.refresh(item)
        assert item.lookup_list_id == "national_society"
        assert item.list_display_column == "name"
        assert item.config["matrix_config"]["lookup_list_id"] == "national_society"
        assert item.config["matrix_config"]["list_display_column"] == "name"
        assert item.config["matrix_config"]["list_filters"] == []
        assert item.list_filters_json is None
        # Everything else in the config is kept.
        assert item.config["matrix_config"]["columns"] == [{"name": "Funding Received", "type": "number"}]

        again = ensure_network_support_matrix_config(
            template_id=template.id, items=[(item.id, "received"), (other.id, "given")]
        )
        assert again["fixed"] == 0


def test_ensure_dry_run_changes_nothing(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        item = _matrix_item(db_session, template, section, "Support received")

        stats = ensure_network_support_matrix_config(
            template_id=template.id, items=[(item.id, "received")], dry_run=True
        )

        assert stats["fixed"] == 0
        assert stats["findings"] and stats["findings"][0]["problems"]
        db_session.refresh(item)
        assert item.lookup_list_id == "1"


def test_ensure_clears_americas_filter(app, db_session):
    from tests.factories import create_test_item, create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        filters = [{"column": "region", "operator": "equals", "value": "Americas"}]
        item = create_test_item(
            db_session,
            section,
            template,
            item_type="matrix",
            label="Support given",
            config={"matrix_config": _good_config(list_filters=filters)},
            lookup_list_id="national_society",
            list_display_column="name",
            list_filters_json=filters,
        )

        stats = ensure_network_support_matrix_config(template_id=template.id, items=[(item.id, "given")])

        assert stats["fixed"] == 1
        db_session.refresh(item)
        assert item.config["matrix_config"]["list_filters"] == []
        assert item.list_filters_json is None
        assert item.lookup_list_id == "national_society"


def test_ensure_reports_missing_item(app, db_session):
    from tests.factories import create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        stats = ensure_network_support_matrix_config(template_id=template.id, items=[(99999999, "x")])
        assert stats["missing_items"] == [99999999]
        assert stats["fixed"] == 0
