"""The slots form asks each activation's annex questions under that activation's name."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormItem, FormSection
from plugins.global_award.activations import GATE_KEY, NAME_KEYS
from plugins.global_award.importer.apply import (
    P3_NAME_KEY,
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
        sections=[SimpleNamespace(key="objective-3"), SimpleNamespace(key="cross-cutting")],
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


def _condition_ids(item):
    return {
        str(cond.get("item_id"))
        for cond in json.loads(item.relevance_condition or "{}").get("conditions", [])
    }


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


def test_pillar1a_questions_sit_under_each_activation_name(slots_form):
    version_id = slots_form.version.id
    first_name = _by_key(version_id, NAME_KEYS[1])
    second_name = _by_key(version_id, NAME_KEYS[2])
    first_hazard = _by_key(version_id, _slot_detail_key("P1A-3", 1))
    second_hazard = _by_key(version_id, _slot_detail_key("P1A-3", 2))
    first_date = _by_key(version_id, _slot_detail_key("P1A-5", 1))
    second_date = _by_key(version_id, _slot_detail_key("P1A-5", 2))
    first_started = _by_key(version_id, _slot_detail_key("P1A-4", 1))
    people = _by_key(version_id, _slot_detail_key("P1A-9", 1))

    assert first_name.order < first_hazard.order < second_name.order < second_hazard.order
    assert first_hazard.label.endswith("first activation")
    assert second_hazard.label.endswith("second activation")
    assert "Flood" in (first_hazard.options_json or [])
    assert str(first_name.id) in _condition_ids(first_hazard)
    assert str(second_name.id) in _condition_ids(second_hazard)
    assert str(first_started.id) in _condition_ids(first_date)
    assert str(second_date.id) not in _condition_ids(first_date)
    assert people.item_type == "matrix"
    assert first_hazard.archived is False
    assert second_hazard.archived is False


def test_pillar3_questions_sit_under_the_pillar3_name(slots_form):
    version_id = slots_form.version.id
    name = _by_key(version_id, P3_NAME_KEY)
    hazard = _by_key(version_id, "id:gate:p3-3")
    started = _by_key(version_id, "id:gate:p3-4")
    request_date = _by_key(version_id, "id:gate:p3-5")

    assert name.order < hazard.order < started.order < request_date.order
    assert hazard.label == "Hazard or type of crisis."
    assert str(name.id) in _condition_ids(hazard)
    assert str(started.id) in _condition_ids(request_date)
    assert _by_key(version_id, GATE_KEY) is not None
