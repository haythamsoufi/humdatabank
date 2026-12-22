"""The saved activation breakdown: what the Explorer and the API read."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormItem, FormSection
from app.models.forms import FormData, RepeatGroupData, RepeatGroupInstance
from plugins.global_award.activations import (
    GATE_KEY,
    NAME_KEYS,
    _LEGACY_NAME_KEY,
    _LEGACY_STORE_KEY,
    activation_breakdown_block,
    activation_breakdown_rows,
)
from plugins.global_award.importer.apply import (
    _BASE_CONFIG,
    _Changes,
    _ensure_template,
    _upsert_activation_splits,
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
    sections = {"cross-cutting": parent}
    _upsert_activations(template, version, SimpleNamespace(gates=[]), sections, _Changes())
    question = FormItem(
        template_id=template.id, section_id=parent.id, version_id=version.id, label=LABEL, order=5,
        item_type="matrix",
        config={
            **_BASE_CONFIG,
            "matrix_config": {"columns": [{"name": "m1_actual", "type": "number_whole"}], "rows": ["Total"]},
            "marc": {"key": "id:cross-cutting:export-question", "activation_check": "sum"},
        },
    )
    db.session.add(question)
    db.session.flush()
    _upsert_activation_splits(template, version, sections, _Changes())
    db.session.flush()

    items = FormItem.query.filter_by(version_id=version.id, archived=False).all()
    by_key = {((item.config or {}).get("marc") or {}).get("key"): item for item in items}

    from tests.factories import create_test_assignment_entity_status

    aes = create_test_assignment_entity_status(db_session, template=template, period_name="Y1Q1", commit=False)

    def put(item, value=None, disagg=None):
        db.session.add(FormData(
            assignment_entity_status_id=aes.id,
            form_item_id=item.id,
            value=value,
            disagg_data=disagg,
        ))

    put(by_key[GATE_KEY], "yes")
    put(question, json.dumps({"Total_m1_actual": 10}))
    put(by_key["id:cross-cutting:export-question:non_activation"], disagg={"Total_m1_actual": 4})
    put(by_key[NAME_KEYS[1]], "Floods")
    put(by_key["id:cross-cutting:export-question:activation_1"], disagg={"Total_m1_actual": 6})
    db.session.flush()
    return SimpleNamespace(
        aes=aes,
        gate=by_key[GATE_KEY],
        question=question,
        first=by_key["id:cross-cutting:export-question:activation_1"],
    )


def test_the_breakdown_is_a_table_of_overall_non_activation_and_each_named_activation(saved):
    block = activation_breakdown_block(saved.aes)
    assert block["title"] == "Activation breakdown"
    assert block["columns"] == ["Indicator", "Slice", "Figures"]
    assert block["rows"] == [
        [LABEL, "Overall", "Total_m1_actual: 10"],
        [LABEL, "Non-activation related activities", "Total_m1_actual: 4"],
        [LABEL, "Floods", "Total_m1_actual: 6"],
    ]


def test_nothing_is_added_when_the_answer_is_no(saved):
    FormData.query.filter_by(assignment_entity_status_id=saved.aes.id, form_item_id=saved.gate.id).one().value = "no"
    db.session.flush()
    assert activation_breakdown_block(saved.aes) is None


def test_another_template_is_left_alone(saved):
    other = SimpleNamespace(id=saved.aes.id, assigned_form=SimpleNamespace(template=SimpleNamespace(published_version_id=None)))
    assert activation_breakdown_block(other) is None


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


def test_the_api_hands_over_the_breakdown(saved):
    plugin = GlobalAwardPlugin()
    tables = plugin.get_api_data_tables({"submission_id": saved.aes.id})
    assert [row["slice"] for row in tables["activation_breakdown"]] == [
        "overall", "non_activation", "activation",
    ]
    assert plugin.get_api_data_tables({"template_id": -1}) == {}
    assert activation_breakdown_rows(submission_ids=[saved.aes.id], country_ids=[]) == []
    assert plugin.get_entry_form_assets(saved.aes.assigned_form.template_id) == []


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
    assert table["rows"][2]["figures"] == "Total 6"


def test_excel_export_carries_the_activation_name_and_its_table(saved):
    import io

    import openpyxl

    from app.services.imports.excel_service import ExcelService

    output, _filename = ExcelService.build_assignment_workbook(saved.aes)
    workbook = openpyxl.load_workbook(io.BytesIO(output.getvalue()))
    joined = "\n".join(
        " | ".join("" if cell is None else str(cell) for cell in row)
        for sheet in workbook.worksheets
        for row in sheet.iter_rows(values_only=True)
    )
    assert "Floods" in joined
    assert saved.first.label in joined


@pytest.mark.parametrize("storage", ["json", "companion"])
def test_archived_activation_data_remains_reportable(saved, db_session, app, monkeypatch, storage):
    from openpyxl import load_workbook

    from app.services.imports.excel_service import ExcelService
    from tests.factories import create_test_user

    aes = saved.aes
    template = aes.assigned_form.template
    version_id = template.published_version_id
    repeat_section = FormSection(
        template_id=template.id, version_id=version_id,
        name="Former activations", section_type="repeat", order=2, archived=True,
    )
    db_session.add(repeat_section)
    db_session.flush()

    def historical_item(key, section_id, label, order):
        item = FormItem(
            template_id=template.id, version_id=version_id, section_id=section_id,
            item_type="text", label=label, order=order, archived=True,
            config={"marc": {"key": key}},
        )
        db_session.add(item)
        db_session.flush()
        return item

    name = historical_item(_LEGACY_NAME_KEY, repeat_section.id, "Activation name", 1)
    store = historical_item(_LEGACY_STORE_KEY, saved.question.section_id, "Activation store", 20)
    key = saved.question.config["marc"]["key"]
    companion = historical_item(f"{key}:activation", saved.question.section_id, "Activation figures", 21)
    name_slot = next(item for item in FormItem.query.filter_by(version_id=version_id, archived=False)
                     if (item.config or {}).get("marc", {}).get("key") == NAME_KEYS[1])
    FormData.query.filter_by(assignment_entity_status_id=aes.id).filter(
        FormData.form_item_id.in_([name_slot.id, saved.first.id])
    ).delete(synchronize_session=False)
    user = create_test_user(db_session, role="admin")
    for number, label in ((1, "Storm"), (2, "Flood"), (3, "Heat"), (4, "Hidden")):
        instance = RepeatGroupInstance(
            assignment_entity_status_id=aes.id, section_id=repeat_section.id, instance_number=number,
            instance_label=f"Entry {number}", is_hidden=(number == 4), created_by_user_id=user.id,
        )
        db_session.add(instance)
        db_session.flush()
        db_session.add(RepeatGroupData(repeat_instance_id=instance.id, form_item_id=name.id, value=label))
        if storage == "companion":
            db_session.add(RepeatGroupData(
                repeat_instance_id=instance.id, form_item_id=companion.id, disagg_data={"Total_m1_actual": number},
            ))
    if storage == "json":
        db_session.add(FormData(
            assignment_entity_status_id=aes.id, form_item_id=store.id,
            value=json.dumps({
                "names": [{"id": "1", "name": "Stale name"}],
                "fields": {str(saved.question.id): {
                    "non_activation": {"Total_m1_actual": 4},
                    "activations": {str(n): {"Total_m1_actual": n} for n in range(1, 5)},
                }},
            }),
        ))
    empty_slot = FormData(assignment_entity_status_id=aes.id, form_item_id=name_slot.id, value="")
    db_session.add(empty_slot)
    db_session.flush()

    def rows():
        return activation_breakdown_rows(submission_ids=[aes.id], template_id=str(template.id))

    assert [
        (row["slice"], row["activation_name"], row["values"]["Total_m1_actual"]) for row in rows()
    ] == [
        ("overall", None, 10), ("non_activation", None, 4),
        ("activation", "Storm", 1), ("activation", "Flood", 2), ("activation", "Heat", 3),
    ]

    plugin = GlobalAwardPlugin()
    assert plugin.get_api_data_tables({"submission_id": aes.id})["activation_breakdown"] == rows()
    assert store.id in plugin.get_export_hidden_item_ids(aes)
    assert store.id in plugin.get_api_hidden_item_ids()
    block, = plugin.get_export_blocks(aes)
    assert any("Heat" in row for row in block["rows"])
    monkeypatch.setattr(app, "plugin_manager", SimpleNamespace(
        export_hidden_item_ids=plugin.get_export_hidden_item_ids,
        export_blocks=plugin.get_export_blocks,
    ), raising=False)
    workbook, _ = ExcelService.build_assignment_workbook(aes)
    excel = load_workbook(workbook)
    assert "Repeat entries" not in excel.sheetnames
    assert any("Heat" in row for row in excel[block["title"]].iter_rows(values_only=True))
    assert store.id not in ExcelService.extract_field_values(excel)

    empty_slot.value = "New storm"
    db_session.add(FormData(
        assignment_entity_status_id=aes.id, form_item_id=saved.first.id, disagg_data={"Total_m1_actual": 8},
    ))
    db_session.flush()
    assert [row["activation_name"] for row in rows() if row["slice"] == "activation"] == ["New storm"]
    assert plugin.get_export_blocks(aes) == []
