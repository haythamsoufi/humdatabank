"""The importer writes the activation split as ordinary form items.

Names are two text questions, each indicator gets one table per slot, and ordinary
skip logic decides what shows. The overall carries an "equals sum of" validation rule.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import FormItem, FormSection
from app.utils.forms.sum_validation import collect_sum_validation_errors
from plugins.global_award.activations import (
    ACTIVATION_SLOTS,
    GATE_KEY,
    NAME_KEYS,
    NAME_VARIABLES,
    NON_ACTIVATION_SUFFIX,
    slot_key,
)
from plugins.global_award.importer.apply import (
    _BASE_CONFIG,
    _Changes,
    _ensure_template,
    _upsert_activation_splits,
    _upsert_activations,
)

pytestmark = pytest.mark.db

KEY = "id:cross-cutting:test-question"
LABEL = "How many people were reached?"
COLUMNS = [{"name": "m1_actual", "type": "number_whole"}]


def _by_key(version_id, key):
    return next(
        item for item in FormItem.query.filter_by(version_id=version_id, archived=False)
        if ((item.config or {}).get("marc") or {}).get("key") == key
    )


def _conditions(item):
    return [
        (str(cond.get("item_id")), cond.get("condition_type"))
        for cond in json.loads(item.relevance_condition or "{}").get("conditions", [])
        if cond.get("item_id") != "country_iso"
    ]


@pytest.fixture
def stored(db_session):
    """The activation items as the importer writes them, plus one summed question."""
    template, version = _ensure_template()
    parent = FormSection(
        template_id=template.id,
        version_id=version.id,
        name="Cross-cutting",
        order=1,
        section_type="standard",
        config={"marc": {"key": "cross-cutting"}},
    )
    db.session.add(parent)
    db.session.flush()
    sections = {"cross-cutting": parent}
    _upsert_activations(template, version, SimpleNamespace(gates=[]), sections, _Changes())
    question = FormItem(
        template_id=template.id,
        section_id=parent.id,
        version_id=version.id,
        label=LABEL,
        order=5,
        item_type="matrix",
        config={
            **_BASE_CONFIG,
            "matrix_config": {"columns": COLUMNS, "rows": ["Total"]},
            "marc": {"key": KEY, "activation_check": "sum"},
        },
    )
    db.session.add(question)
    db.session.flush()
    _upsert_activation_splits(template, version, sections, _Changes())
    db.session.flush()

    return SimpleNamespace(
        template=template,
        version=version,
        section=parent,
        sections=sections,
        gate=_by_key(version.id, GATE_KEY),
        names={slot: _by_key(version.id, NAME_KEYS[slot]) for slot in ACTIVATION_SLOTS},
        question=question,
        non_activation=_by_key(version.id, f"{KEY}{NON_ACTIVATION_SUFFIX}"),
        slots={slot: _by_key(version.id, slot_key(KEY, slot)) for slot in ACTIVATION_SLOTS},
    )


def test_the_import_adds_no_repeat_section(stored):
    sections = FormSection.query.filter_by(version_id=stored.version.id).all()
    assert [section.section_type for section in sections] == ["standard"]


def test_the_yes_no_gate_has_a_question_type_the_builder_can_read(stored):
    assert stored.gate.type == "yesno"


def test_the_activation_gate_has_no_hint(stored):
    config = stored.gate.config or {}
    assert not config.get("show_hint")
    assert "hint_text" not in config
    assert "hint_style" not in config


def test_names_show_one_after_the_other(stored):
    gate = str(stored.gate.id)
    first = str(stored.names[1].id)
    assert _conditions(stored.names[1]) == [(gate, "is_yes")]
    assert _conditions(stored.names[2]) == [(gate, "is_yes"), (first, "is_not_empty")]


def test_each_table_shows_only_when_it_applies(stored):
    gate = str(stored.gate.id)
    first = str(stored.names[1].id)
    second = str(stored.names[2].id)
    assert _conditions(stored.non_activation) == [(gate, "is_yes")]
    assert _conditions(stored.slots[1]) == [(gate, "is_yes"), (first, "is_not_empty")]
    assert _conditions(stored.slots[2]) == [
        (gate, "is_yes"), (first, "is_not_empty"), (second, "is_not_empty"),
    ]


def test_tables_carry_short_labels_and_no_repeat_settings(stored):
    assert stored.non_activation.config["entry_display_label"] == "Non-activation related activities"
    for slot, table in stored.slots.items():
        assert table.config["entry_display_label"] == f"[{NAME_VARIABLES[slot]}]"
        assert table.label == f"{LABEL} — Activation {slot}"
        assert not {"repeat_with_section_id", "display_after_item_id", "slice_label_mode"} & set(table.config)


def test_activation_name_variables_read_the_current_form(stored):
    variables = stored.version.variables or {}
    for slot, name in stored.names.items():
        config = variables[NAME_VARIABLES[slot]]
        assert config["source_template_id"] == stored.template.id
        assert config["source_assignment_period"] == "__current__"
        assert config["entity_scope"] == "same"
        assert config["source_form_item_id"] == name.id
        assert config["default_value"] == f"Activation {slot}"


def test_the_overall_sums_the_non_activation_and_both_slot_tables(stored):
    rule = json.loads(stored.question.validation_condition)
    gate = str(stored.gate.id)
    assert rule["logic"] == "OR"
    assert [(c["item_id"], c["condition_type"]) for c in rule["conditions"]] == [
        (gate, "is_no"), (gate, "is_empty"), (str(stored.question.id), "equals_sum_of"),
    ]
    assert rule["conditions"][-1]["value_item_ids"] == [
        stored.non_activation.id, stored.slots[1].id, stored.slots[2].id,
    ]


def test_importing_twice_adds_nothing(stored):
    before = FormItem.query.filter_by(version_id=stored.version.id).count()
    _upsert_activations(stored.template, stored.version, SimpleNamespace(gates=[]), stored.sections, _Changes())
    _upsert_activation_splits(stored.template, stored.version, stored.sections, _Changes())
    db.session.flush()
    assert FormItem.query.filter_by(version_id=stored.version.id).count() == before


def test_a_percentage_question_is_split_without_a_sum_check(stored):
    stored.question.config = {
        **stored.question.config,
        "marc": {**stored.question.config["marc"], "activation_check": "repeat"},
    }
    db.session.flush()
    _upsert_activation_splits(stored.template, stored.version, stored.sections, _Changes())
    db.session.flush()
    assert stored.question.validation_condition is None


def _saved_errors(stored, monkeypatch, *, overall, parts, gate="yes"):
    """Run the core submit check over saved rows given as ``{item: figure}``."""
    from app.models import FormData

    rows = [SimpleNamespace(form_item_id=stored.gate.id, value=gate, disagg_data=None)]
    for item, figure in {stored.question: overall, **parts}.items():
        rows.append(SimpleNamespace(
            form_item_id=item.id, value=None, disagg_data={"Total_m1_actual": figure},
        ))
    query = SimpleNamespace(filter_by=lambda **_kwargs: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(FormData, "query", query)
    return collect_sum_validation_errors(SimpleNamespace(id=-1), [stored.section])


def test_submit_accepts_parts_that_add_up(stored, monkeypatch):
    parts = {stored.non_activation: 4, stored.slots[1]: 5, stored.slots[2]: 1}
    assert _saved_errors(stored, monkeypatch, overall=10, parts=parts) == []


def test_submit_names_the_question_when_parts_do_not_add_up(stored, monkeypatch):
    errors = _saved_errors(stored, monkeypatch, overall=10, parts={stored.non_activation: 4})
    assert len(errors) == 1 and LABEL in errors[0]


def test_a_no_answer_needs_no_parts(stored, monkeypatch):
    assert _saved_errors(stored, monkeypatch, overall=10, parts={}, gate="no") == []
