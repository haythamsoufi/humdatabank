"""Template/form-item API payload: data-type-first items and bound indicator text."""
from types import SimpleNamespace

import pytest

from app.routes.api import templates as templates_api


def _bank(**overrides):
    base = dict(
        id=10,
        name="People reached",
        name_translations={"fr": "Personnes atteintes"},
        definition="People NS programmes reached.",
        definition_translations={"fr": "Personnes touchées."},
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _item(**overrides):
    bank = overrides.pop("bank", None)
    base = dict(
        item_type="number",
        legacy_api_item_type="question",
        data_type="number",
        indicator_bank_id=bank.id if bank else None,
        indicator_bank=bank,
        uses_indicator_name=False,
        uses_indicator_definition=False,
        is_indicator=False,
        is_question=True,
        is_document_field=False,
        is_field=True,
        is_sub_item=False,
        is_linked_indicator=bool(bank),
        label="Stored label",
        definition="Stored definition",
        definition_translations=None,
        description=None,
        description_translations=None,
        options=[],
        options_translations=None,
        lookup_list_id=None,
        list_display_column=None,
        list_filters_json=None,
        unit="People",
        allowed_disaggregation_options=["total"],
        validation_condition=None,
        validation_message=None,
        validation_message_translations=None,
        allow_data_not_available=False,
        allow_not_applicable=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _plain_indicator_name(monkeypatch):
    monkeypatch.setattr(
        templates_api, "get_localized_indicator_name", lambda bank: bank.name if bank else None
    )


def test_kind_fields_keep_the_legacy_type_and_expose_data_type_and_link():
    bank = _bank()
    item = _item(bank=bank, legacy_api_item_type="indicator", is_indicator=True, is_question=False)

    kind = templates_api._item_kind_fields(item)

    assert kind["type"] == "indicator"
    assert kind["data_type"] == "number"
    assert kind["indicator_bank_id"] == 10
    assert kind["use_indicator_name"] is False


def test_kind_fields_fall_back_to_item_type_for_structural_items():
    item = _item(legacy_api_item_type=None, item_type="matrix", data_type=None)

    assert templates_api._item_kind_fields(item)["type"] == "matrix"


def test_a_linked_choice_field_reports_its_bank_link_in_the_question_branch():
    bank = _bank()
    item = _item(bank=bank, item_type="single_choice", data_type="single_choice")

    data = templates_api._add_item_type_fields({"label": item.label}, item)

    assert data["options"] == []
    assert data["indicator_bank_name"] == "People reached"


def test_unbound_item_keeps_its_stored_label_and_translations():
    bank = _bank()
    item = _item(bank=bank)
    data = {"label": "Stored label", "label_translations": {"fr": "Mon libellé"}}

    templates_api._add_item_type_fields(data, item)

    assert data["label"] == "Stored label"
    assert data["label_translations"] == {"fr": "Mon libellé"}
    assert data["definition"] == "Stored definition"


def test_bound_name_and_definition_send_the_bank_text_and_translations():
    bank = _bank()
    item = _item(bank=bank, uses_indicator_name=True, uses_indicator_definition=True)
    data = {"label": "Stale snapshot", "label_translations": None}

    templates_api._add_item_type_fields(data, item)

    assert data["label"] == "People reached"
    assert data["label_translations"] == {"fr": "Personnes atteintes"}
    assert data["definition"] == "People NS programmes reached."
    assert data["definition_translations"] == {"fr": "Personnes touchées."}


def test_bound_definition_on_a_document_field_replaces_its_description():
    bank = _bank()
    item = _item(
        bank=bank,
        item_type="document_field",
        legacy_api_item_type="document_field",
        data_type=None,
        is_question=False,
        is_document_field=True,
        is_field=False,
        description="Stale description",
        uses_indicator_definition=True,
    )
    data = {"label": item.label}

    templates_api._add_item_type_fields(data, item)

    assert data["description"] == "People NS programmes reached."
    assert data["description_translations"] == {"fr": "Personnes touchées."}
    assert "definition" not in data
