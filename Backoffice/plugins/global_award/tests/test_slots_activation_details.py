"""The slots form asks each activation's annex questions under that activation's name."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormItem, FormSection
from plugins.global_award.activations import GATE_KEY, NAME_KEYS
from plugins.global_award.importer.apply import (
    P1A_SLOT_KEYS,
    P3_NAME_KEY,
    P3_SLOT_KEY,
    _Changes,
    _archive_removed,
    _bind_pillar3,
    _ensure_template,
    _slot_detail_key,
    _upsert_activations,
    _upsert_pillar3,
    _upsert_slot_activation_details,
    activation_layout,
)
from plugins.global_award.importer.workbook import GateQuestion, SectionGate

pytestmark = pytest.mark.db

HAZARDS = (
    "Activation (Select one from the hazard list (24 types: Flood; Cyclone, Other with specification))"
)


def _question(code, text, measurement, skip="", disaggregation="Activation"):
    return GateQuestion(
        code=code,
        text=text,
        measurement_type=measurement,
        skip_logic=skip,
        required=True,
        disaggregation=disaggregation,
        unit="Not applicable",
    )


def _parsed():
    return SimpleNamespace(
        indicators=[],
        sections=[
            SimpleNamespace(key="objective-3"),
            SimpleNamespace(key="cross-cutting"),
            SimpleNamespace(key=P3_SLOT_KEY),
            SimpleNamespace(key=P1A_SLOT_KEYS[1]),
            SimpleNamespace(key=P1A_SLOT_KEYS[2]),
        ],
        gates=[
            SectionGate(
                code="P3",
                section_key="objective-3",
                questions=[
                    _question("P3-1", "Pillar 3 this quarter?", "Yes/No"),
                    _question("P3-2", "Activation name.", "Text", "If P3-1 = Yes"),
                    _question("P3-3", "Hazard or type of crisis.", "Select one", "Per activation", HAZARDS),
                    _question("P3-4", "Did delivery start this quarter?", "Yes/No", "Per activation"),
                    _question("P3-5", "Date the activation request was received.", "Date", "If P3-4 = Yes"),
                    _question("P3-7", "Which sectors did this activation cover?", "Select multiple", "Per activation"),
                ],
            ),
            SectionGate(
                code="P1A",
                section_key="cross-cutting",
                questions=[
                    _question("P1A-1", "Pillar 1A this quarter?", "Yes/No"),
                    _question("P1A-2", "Activation name.", "Text", "If P1A-1 = Yes"),
                    _question("P1A-3", "Hazard or type of crisis.", "Select one", "Per activation", HAZARDS),
                    _question("P1A-4", "Did delivery start this quarter?", "Yes/No", "Per activation"),
                    _question("P1A-5", "Date the activation request was received.", "Date", "If P1A-4 = Yes"),
                    _question("P1A-8", "Which sectors did this activation cover?", "Select multiple", "Per activation"),
                    _question(
                        "P1A-9",
                        "How many unique people were reached through this activation?",
                        "Number",
                        "Per activation",
                        "Activation; sex (male/female); month",
                    ),
                ],
            ),
        ],
    )


def _by_key(version_id, key):
    return next(
        item
        for item in FormItem.query.filter_by(version_id=version_id, archived=False)
        if ((item.config or {}).get("marc") or {}).get("key") == key
    )


def _condition_ids(rule):
    raw = rule.relevance_condition if hasattr(rule, "relevance_condition") else rule
    return {
        str(cond.get("item_id"))
        for cond in json.loads(raw or "{}").get("conditions", [])
    }


def _section(version_id, key):
    return next(
        section
        for section in FormSection.query.filter_by(version_id=version_id, archived=False)
        if ((section.config or {}).get("marc") or {}).get("key") == key
    )


@pytest.fixture
def slots_form(db_session):
    template, version = _ensure_template("Global Award slots details test")
    sections = {}
    for key, name, order in (
        ("objective-3", "3. Response within Complex Emergencies", 1),
        ("cross-cutting", "Cross-cutting", 2),
    ):
        section = FormSection(
            template_id=template.id,
            version_id=version.id,
            name=name,
            order=order,
            section_type="standard",
            config={"marc": {"key": key}},
        )
        db.session.add(section)
        db.session.flush()
        sections[key] = section
    parsed = _parsed()
    changes = _Changes()
    with activation_layout("slots"):
        pillar3 = _upsert_pillar3(template, version, parsed, sections, changes)
        _bind_pillar3(parsed, sections, pillar3)
        _upsert_activations(template, version, parsed, sections, changes)
        _upsert_slot_activation_details(template, version, parsed, sections, pillar3, changes)
        db.session.flush()
        _archive_removed(version, parsed, changes)
        db.session.flush()
    return SimpleNamespace(version=version, parsed=parsed)


def test_pillar1a_questions_sit_in_activation_subsections(slots_form):
    version_id = slots_form.version.id
    gate = _by_key(version_id, GATE_KEY)
    first_group = _section(version_id, P1A_SLOT_KEYS[1])
    second_group = _section(version_id, P1A_SLOT_KEYS[2])
    first_name = _by_key(version_id, NAME_KEYS[1])
    second_name = _by_key(version_id, NAME_KEYS[2])
    first_hazard = _by_key(version_id, _slot_detail_key("P1A-3", 1))
    second_hazard = _by_key(version_id, _slot_detail_key("P1A-3", 2))
    first_date = _by_key(version_id, _slot_detail_key("P1A-5", 1))
    second_date = _by_key(version_id, _slot_detail_key("P1A-5", 2))
    first_started = _by_key(version_id, _slot_detail_key("P1A-4", 1))
    second_started = _by_key(version_id, _slot_detail_key("P1A-4", 2))
    first_sectors = _by_key(version_id, _slot_detail_key("P1A-8", 1))
    people = _by_key(version_id, _slot_detail_key("P1A-9", 1))

    assert gate.order == int(gate.order)
    assert first_name.section_id == first_hazard.section_id == first_group.id
    assert second_name.section_id == second_hazard.section_id == second_group.id
    assert first_name.order < first_hazard.order
    assert first_name.layout_column_width == 6
    assert first_hazard.layout_column_width == 6
    assert first_started.layout_column_width == 6
    assert first_date.layout_column_width == 6
    assert first_sectors.layout_column_width == 6
    assert people.layout_column_width == 12
    assert first_hazard.label == "Hazard or type of crisis."
    assert "Flood" in (first_hazard.options_json or [])
    assert str(gate.id) in _condition_ids(first_group)
    assert str(gate.id) in _condition_ids(second_group)
    assert str(first_name.id) in _condition_ids(second_group)
    assert first_hazard.relevance_condition is None
    assert first_name.relevance_condition is None
    assert second_name.relevance_condition is None
    assert str(second_name.id) in _condition_ids(second_hazard)
    assert str(second_name.id) in _condition_ids(second_date)
    assert str(second_started.id) in _condition_ids(second_date)
    assert str(first_started.id) in _condition_ids(first_date)
    assert str(second_name.id) not in _condition_ids(first_date)
    assert str(second_date.id) not in _condition_ids(first_date)
    assert people.item_type == "matrix"
    assert first_group.archived is False
    assert first_hazard.archived is False


def test_pillar3_questions_sit_in_the_pillar3_subsection(slots_form):
    version_id = slots_form.version.id
    group = _section(version_id, P3_SLOT_KEY)
    name = _by_key(version_id, P3_NAME_KEY)
    hazard = _by_key(version_id, "id:gate:p3-3")
    started = _by_key(version_id, "id:gate:p3-4")
    request_date = _by_key(version_id, "id:gate:p3-5")
    sectors = _by_key(version_id, "id:gate:p3-7")
    gate = next(
        item
        for item in FormItem.query.filter_by(version_id=version_id, archived=False)
        if ((item.config or {}).get("marc") or {}).get("key") == "id:objective-3:pillar3-gate"
    )

    assert gate.order == int(gate.order)
    assert name.section_id == hazard.section_id == group.id
    assert name.order < hazard.order < started.order < request_date.order
    assert name.layout_column_width == 6
    assert hazard.layout_column_width == 6
    assert request_date.layout_column_width == 6
    assert sectors.layout_column_width == 6
    assert hazard.label == "Hazard or type of crisis."
    assert str(gate.id) in _condition_ids(group)
    assert hazard.relevance_condition is None
    assert str(started.id) in _condition_ids(request_date)
