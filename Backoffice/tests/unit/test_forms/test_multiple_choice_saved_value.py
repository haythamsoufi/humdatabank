"""Saved multiple-choice answers are stored as a JSON array and must reappear checked."""
from types import SimpleNamespace

import pytest
from flask import render_template


def _field():
    return SimpleNamespace(
        id=3138,
        options=["WASH", "Shelter and settlements", "Health"],
        config={},
        lookup_list_id=None,
        list_display_column=None,
        list_filters_json=None,
        display_options=None,
    )


def _render(app, existing_q_value):
    with app.test_request_context("/"):
        return render_template(
            "forms/entry_form/partials/_question_multiple_choice.html",
            field=_field(),
            existing_q_value=existing_q_value,
            can_edit=True,
            _unique_opts=False,
        )


@pytest.mark.unit
def test_json_array_saved_value_checks_each_selected_option(app):
    html = _render(app, '["WASH", "Shelter and settlements"]')

    assert 'value="WASH"' in html
    assert html.count("checked") == 2
    assert 'value="Health"' in html
    health = html.split('value="Health"', 1)[1].split(">", 1)[0]
    assert "checked" not in health


@pytest.mark.unit
def test_single_saved_option_still_checks_that_option(app):
    html = _render(app, "WASH")

    wash = html.split('value="WASH"', 1)[1].split(">", 1)[0]
    shelter = html.split('value="Shelter and settlements"', 1)[1].split(">", 1)[0]
    assert "checked" in wash
    assert "checked" not in shelter
