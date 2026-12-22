"""Which template variables update an entry-form label while the form is filled."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.utils.forms.live_label_variables import (
    assignment_is_live_source,
    build_live_label_bindings,
    collect_live_label_variables,
    lookup_config_is_live_candidate,
    source_item_is_live_text,
    template_uses_live_variable,
    visible_label_template,
)

pytestmark = pytest.mark.unit


def _text_item(item_id=1852):
    return SimpleNamespace(
        id=item_id,
        archived=False,
        is_question=True,
        type="text",
        item_type="text",
        label="Name",
        display_label="Name",
        config={},
    )


def _live_config(**overrides):
    config = {
        "variable_type": "lookup",
        "source_template_id": 47,
        "source_assignment_period": "__current__",
        "source_form_item_id": 1852,
        "entity_scope": "same",
        "default_value": "Activation 1",
    }
    config.update(overrides)
    return config


def test_same_form_current_text_lookup_is_a_live_candidate():
    assert lookup_config_is_live_candidate(_live_config(), template_id=47)


@pytest.mark.parametrize("overrides", [
    {"source_assignment_period": "__previous__"},
    {"source_assignment_period": "Y1Q1"},
    {"entity_scope": "any"},
    {"source_template_id": 99},
    {"matrix_column_name": "m1_actual"},
    {"match_by_indicator_bank": True},
    {"variable_type": "metadata"},
    {"source_form_item_id": None},
])
def test_other_lookups_are_not_live_candidates(overrides):
    assert not lookup_config_is_live_candidate(_live_config(**overrides), template_id=47)


def test_only_a_single_line_text_question_can_drive_a_live_label():
    assert source_item_is_live_text(_text_item())
    assert not source_item_is_live_text(SimpleNamespace(
        archived=False, is_question=True, type="textarea", item_type="textarea",
    ))
    assert not source_item_is_live_text(SimpleNamespace(
        archived=False, is_question=False, type="text", item_type="matrix",
    ))


def test_preview_counts_as_the_assignment_being_edited():
    preview = SimpleNamespace(id=0, assigned_form=SimpleNamespace(template_id=47, period_name="Preview"))
    assert assignment_is_live_source(preview, template_id=47)


def test_a_lookup_that_lands_on_another_assignment_is_not_live():
    current = SimpleNamespace(
        id=4925,
        entity_type="project",
        entity_id=10,
        assigned_form=SimpleNamespace(template_id=47, period_name="Y1Q1"),
    )
    other = SimpleNamespace(id=1)
    query = MagicMock()
    query.filter_by.return_value.first.side_effect = [SimpleNamespace(id=8), other]
    with patch("app.models.AssignedForm") as assigned_form, patch("app.models.AssignmentEntityStatus") as aes:
        assigned_form.query = query
        aes.query = query
        assert not assignment_is_live_source(current, template_id=47)


def test_collect_keeps_only_live_text_lookups():
    preview = SimpleNamespace(id=0)
    items = {1852: _text_item(), 1802: SimpleNamespace(
        id=1802, archived=False, is_question=True, type="yesno", item_type="yesno",
    )}
    live = collect_live_label_variables(
        {
            "activation_1_name": _live_config(),
            "gate": _live_config(source_form_item_id=1802),
            "last_round": _live_config(source_assignment_period="__previous__"),
        },
        template_id=47,
        items_by_id=items,
        assignment_entity_status=preview,
    )
    assert live == {
        "activation_1_name": {"source_item_id": 1852, "default_value": "Activation 1"},
    }


def test_short_label_wins_and_live_tokens_are_marked():
    field = SimpleNamespace(
        id=1900,
        label="How many people were reached? — Activation 1",
        display_label="How many people were reached? — Activation 1",
        config={"entry_display_label": "[activation_1_name]"},
        _live_label_template=None,
    )
    assert visible_label_template(field) == "[activation_1_name]"
    assert template_uses_live_variable("[activation_1_name]", ["activation_1_name"])
    assert not template_uses_live_variable("[[activation_1_name]+1]", ["activation_1_name"])

    section = SimpleNamespace(fields_ordered=[field, _text_item()])
    bindings = build_live_label_bindings(
        sections=[section],
        variable_configs={"activation_1_name": _live_config()},
        resolved_variables={"activation_1_name": None},
        template_id=47,
        assignment_entity_status=SimpleNamespace(id=0),
    )
    assert field._live_label_template == "[activation_1_name]"
    assert bindings["labels"] == [{"item_id": 1900, "template": "[activation_1_name]"}]
    assert bindings["variables"]["activation_1_name"]["source_item_id"] == 1852
