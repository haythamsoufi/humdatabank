"""The saved activation breakdown: what exports show, what they leave out, and clearing it."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormItem, FormSection
from app.models.forms import FormData, RepeatGroupData, RepeatGroupInstance
from plugins.global_award.activations import (
    EMPTY_STORE,
    GATE_KEY,
    LIST_SECTION_KEY,
    NAME_KEY,
    STORE_KEY,
    activation_breakdown_block,
    activation_breakdown_rows,
    api_hidden_item_ids,
    clear_store_when_gate_is_no,
    hidden_store_item_ids,
)
from plugins.global_award.importer.apply import (
    _BASE_CONFIG,
    _Changes,
    _ensure_template,
    _upsert_activations,
)
from plugins.global_award.plugin import GlobalAwardPlugin

pytestmark = pytest.mark.db

LABEL = "How many people were reached?"


@pytest.fixture
def saved(db_session):
    """A Global Award form with one summed question, answered yes, one activation named."""
    template, version = _ensure_template()
    parent = FormSection(
        template_id=template.id, version_id=version.id, name="Cross-cutting", order=1,
        section_type="standard", config={"marc": {"key": "cross-cutting"}},
    )
    db.session.add(parent)
    db.session.flush()
    _upsert_activations(template, version, SimpleNamespace(gates=[]), {"cross-cutting": parent}, _Changes())
    question = FormItem(
        template_id=template.id, section_id=parent.id, version_id=version.id, label=LABEL, order=5,
        item_type="matrix",
        config={**_BASE_CONFIG, "marc": {"key": "id:cross-cutting:export-question", "activation_check": "sum"}},
    )
    db.session.add(question)
    db.session.flush()

    items = FormItem.query.filter_by(version_id=version.id).all()
    by_key = {((item.config or {}).get("marc") or {}).get("key"): item for item in items}
    list_section = next(
        section for section in FormSection.query.filter_by(version_id=version.id)
        if ((section.config or {}).get("marc") or {}).get("key") == LIST_SECTION_KEY
    )

    from tests.factories import create_test_assignment_entity_status, create_test_user

    user = create_test_user(db_session)

    aes = create_test_assignment_entity_status(db_session, template=template, period_name="Y1Q1", commit=False)

    def put(item, value):
        db.session.add(FormData(assignment_entity_status_id=aes.id, form_item_id=item.id, value=value))

    put(by_key[GATE_KEY], "yes")
    put(question, json.dumps({"Total_m1_actual": 10}))
    put(by_key[STORE_KEY], json.dumps({
        "names": [{"id": "1", "name": "Floods"}],
        "fields": {str(question.id): {
            "non_activation": {"Total_m1_actual": 4},
            "activations": {"1": {"Total_m1_actual": 6}, "9": {"Total_m1_actual": 99}},
        }},
    }))
    instance = RepeatGroupInstance(
        assignment_entity_status_id=aes.id, section_id=list_section.id, instance_number=1,
        created_by_user_id=user.id, is_hidden=False,
    )
    db.session.add(instance)
    db.session.flush()
    db.session.add(RepeatGroupData(repeat_instance_id=instance.id, form_item_id=by_key[NAME_KEY].id, value="Floods"))
    db.session.flush()
    return SimpleNamespace(aes=aes, gate=by_key[GATE_KEY], store=by_key[STORE_KEY], question=question)


def _value(aes_id, item_id):
    return FormData.query.filter_by(assignment_entity_status_id=aes_id, form_item_id=item_id).one().value


def test_the_breakdown_is_a_table_of_overall_non_activation_and_each_named_activation(saved):
    block = activation_breakdown_block(saved.aes)
    assert block["title"] == "Activation breakdown"
    assert block["columns"] == ["Indicator", "Slice", "Figures"]
    assert block["rows"] == [
        [LABEL, "Overall", "Total_m1_actual: 10"],
        [LABEL, "Non-activation related activities", "Total_m1_actual: 4"],
        # Figures filed under activation 9 are left out: no saved entry is named for it.
        [LABEL, "Floods", "Total_m1_actual: 6"],
    ]


def test_the_plugin_hands_the_table_to_the_exports(saved):
    plugin = GlobalAwardPlugin()
    assert plugin.get_export_blocks(saved.aes)[0]["rows"][2][1] == "Floods"
    assert plugin.get_export_hidden_item_ids(saved.aes) == [saved.store.id]
    assert hidden_store_item_ids(saved.aes) == [saved.store.id]


def test_nothing_is_added_when_the_answer_is_no(saved):
    FormData.query.filter_by(assignment_entity_status_id=saved.aes.id, form_item_id=saved.gate.id).one().value = "no"
    db.session.flush()
    assert activation_breakdown_block(saved.aes) is None
    assert GlobalAwardPlugin().get_export_blocks(saved.aes) == []


def test_answering_no_clears_the_saved_breakdown(saved):
    assert clear_store_when_gate_is_no(saved.aes) is False
    FormData.query.filter_by(assignment_entity_status_id=saved.aes.id, form_item_id=saved.gate.id).one().value = "no"
    db.session.flush()
    GlobalAwardPlugin().after_entry_save(saved.aes, {})
    assert _value(saved.aes.id, saved.store.id) == EMPTY_STORE
    # A second save changes nothing.
    assert clear_store_when_gate_is_no(saved.aes) is False


def test_another_template_is_left_alone(saved):
    other = SimpleNamespace(id=saved.aes.id, assigned_form=SimpleNamespace(template=SimpleNamespace(published_version_id=None)))
    assert activation_breakdown_block(other) is None
    assert hidden_store_item_ids(other) == []
    assert clear_store_when_gate_is_no(other) is False


def test_the_overall_matrix_is_read_from_the_saved_cells(saved):
    row = FormData.query.filter_by(assignment_entity_status_id=saved.aes.id, form_item_id=saved.question.id).one()
    row.value = None
    row.disagg_data = {"Total_m1_actual": 10}
    db.session.flush()
    overall = activation_breakdown_rows(submission_ids=[saved.aes.id], item_id=saved.question.id)[0]
    assert overall["slice"] == "overall"
    assert overall["values"] == {"Total_m1_actual": 10}
    row.disagg_data = {"mode": "matrix", "values": {"Total_m1_actual": 11}}
    db.session.flush()
    wrapped = activation_breakdown_rows(submission_ids=[saved.aes.id], item_id=saved.question.id)[0]
    assert wrapped["values"] == {"Total_m1_actual": 11}


def test_the_api_rows_are_the_overall_the_non_activation_and_each_named_activation(saved):
    rows = activation_breakdown_rows(submission_ids=[saved.aes.id])
    assert [(row["slice"], row["activation_name"], row["values"]) for row in rows] == [
        ("overall", None, {"Total_m1_actual": 10}),
        ("non_activation", None, {"Total_m1_actual": 4}),
        ("activation", "Floods", {"Total_m1_actual": 6}),
    ]
    assert rows[0]["form_item_id"] == saved.question.id
    assert rows[0]["submission_id"] == saved.aes.id
    assert rows[0]["indicator"] == LABEL


def test_the_api_leaves_the_store_item_out_and_hands_over_the_breakdown(saved):
    plugin = GlobalAwardPlugin()
    assert saved.store.id in api_hidden_item_ids()
    assert saved.store.id in plugin.get_api_hidden_item_ids()
    tables = plugin.get_api_data_tables({"submission_id": saved.aes.id})
    assert [row["slice"] for row in tables["activation_breakdown"]] == [
        "overall", "non_activation", "activation",
    ]
    assert plugin.get_api_data_tables({"template_id": -1}) == {}
    assert plugin.get_api_data_tables({"item_id": saved.store.id}) == {}
    assert activation_breakdown_rows(submission_ids=[saved.aes.id], country_ids=[]) == []


def test_the_data_query_leaves_the_store_item_out(saved):
    from unittest.mock import patch

    from flask import current_app

    from app.services.data_retrieval.form import get_form_data_queries, query_form_data

    manager = current_app.plugin_manager
    manager.active_plugins.add("global_award")
    with patch("app.services.data_retrieval.form.get_effective_request_user", return_value=None), \
         patch("app.services.data_retrieval.form.can_view_non_public_form_items", return_value=True):
        assigned, _public = get_form_data_queries(query_form_data(submission_id=saved.aes.id))
        item_ids = {row.form_item_id for row in assigned.all()}
    assert saved.question.id in item_ids
    assert saved.store.id not in item_ids


def test_the_explorer_lists_the_split_and_keeps_the_country_on_the_row(saved):
    from plugins.global_award.analysis.data import _activation_table

    table = _activation_table(
        [{"id": saved.aes.entity_id, "country": "Testland"}],
        [{"aes_id": saved.aes.id, "project_id": saved.aes.entity_id, "slot": "Y1Q1"}],
    )
    assert [row["slice"] for row in table["rows"]] == [
        "Overall", "Non-activation related activities", "Floods",
    ]
    assert table["rows"][2]["country"] == "Testland"
    assert table["rows"][2]["cycle"] == "Y1Q1"
    assert table["rows"][2]["figures"] == "Total_m1_actual: 6"
