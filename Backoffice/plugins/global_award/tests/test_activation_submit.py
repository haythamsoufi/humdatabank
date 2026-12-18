"""The Global Award submit check, run against a stored template and a posted form.

The unit tests in ``test_activations.py`` cover the arithmetic. These cover what a real
POST goes through: the template the importer stores, the activation names read from the
posted repeat entries, and the message for each way a submit can be wrong.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import MultiDict

from app.extensions import db
from app.models import FormItem, FormSection
from plugins.global_award.activations import (
    GATE_KEY,
    LIST_SECTION_KEY,
    STORE_KEY,
    check_posted_form,
    posted_activation_names,
)
from plugins.global_award.importer.apply import (
    _BASE_CONFIG,
    _Changes,
    _ensure_template,
    _upsert_activations,
)

pytestmark = pytest.mark.db

LABEL = "How many people were reached?"
COLUMNS = [{"name": "m1_actual", "type": "number_whole"}]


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
    _upsert_activations(template, version, SimpleNamespace(gates=[]), {"cross-cutting": parent}, _Changes())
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
            "marc": {"key": "id:cross-cutting:test-question", "activation_check": "sum"},
        },
    )
    db.session.add(question)
    db.session.flush()

    def by_key(key):
        return next(
            item for item in FormItem.query.filter_by(version_id=version.id)
            if ((item.config or {}).get("marc") or {}).get("key") == key
        )

    list_section = next(
        section for section in FormSection.query.filter_by(version_id=version.id)
        if ((section.config or {}).get("marc") or {}).get("key") == LIST_SECTION_KEY
    )
    return SimpleNamespace(
        version=version,
        gate=by_key(GATE_KEY),
        store=by_key(STORE_KEY),
        question=question,
        list_section=list_section,
    )


def _store(non_activation, **by_activation):
    return json.dumps({
        "names": [{"id": "1", "name": "Floods"}],
        "fields": {"__ID__": {"non_activation": non_activation, "activations": by_activation}},
    })


def _form(stored, *, gate="yes", overall=10, store=None, names=("Floods",), action="submit"):
    form = MultiDict({"action": action, "form_version_id": str(stored.version.id)})
    form.add(f"field_value[{stored.gate.id}]", gate)
    if overall is not None:
        form.add(f"field_value[{stored.question.id}]", json.dumps({"Total_m1_actual": overall}))
    if store is not None:
        form.add(f"field_value[{stored.store.id}]", store.replace("__ID__", str(stored.question.id)))
    for index, name in enumerate(names, start=1):
        # The entry form posts a text input as ..._field_<item>_<input index>.
        form.add(f"repeat_{stored.list_section.id}_{index}_field_0_0", name)
    return form


def test_a_breakdown_that_adds_up_is_accepted(stored):
    store = _store({"Total_m1_actual": 4}, **{"1": {"Total_m1_actual": 6}})
    assert check_posted_form(_form(stored, store=store)) is None


def test_figures_that_do_not_add_up_name_the_question(stored):
    store = _store({"Total_m1_actual": 4}, **{"1": {"Total_m1_actual": 5}})
    message = check_posted_form(_form(stored, store=store))
    assert message and LABEL in message


def test_a_no_answer_needs_no_breakdown(stored):
    assert check_posted_form(_form(stored, gate="no", store=_store({}))) is None


def test_a_save_that_is_not_a_submit_is_never_blocked(stored):
    bad = _store({"Total_m1_actual": 1})
    for action in ("save", "save_page", ""):
        assert check_posted_form(_form(stored, store=bad, action=action)) is None
    for action in ("submit", "send_for_review", "submit_page"):
        assert check_posted_form(_form(stored, store=bad, action=action))


def test_the_activation_list_comes_from_the_saved_entries_not_the_store(stored):
    # The store claims one activation, but the form posted no entries.
    store = _store({"Total_m1_actual": 10})
    message = check_posted_form(_form(stored, store=store, names=()))
    assert message and "List each activation" in message
    # A blank entry is not an activation either.
    assert check_posted_form(_form(stored, store=store, names=("  ",)))


def test_figures_filed_under_an_activation_that_is_not_listed_do_not_count(stored):
    # Activation 7 has the missing 6, but only entry 1 is posted.
    store = _store({"Total_m1_actual": 4}, **{"7": {"Total_m1_actual": 6}})
    message = check_posted_form(_form(stored, store=store))
    assert message and LABEL in message


def test_a_missing_breakdown_says_to_reload_and_not_to_list_activations(stored):
    message = check_posted_form(_form(stored, store=None))
    assert message and "Reload the page" in message and "List each activation" not in message
    # Nothing entered means nothing to add up.
    assert check_posted_form(_form(stored, store=None, overall=None)) is None
    # A store that cannot be read is the same as none.
    assert "Reload the page" in check_posted_form(_form(stored, store="not json"))


def test_a_name_is_read_with_or_without_the_input_index(stored):
    form = _form(stored, names=())
    form.add(f"repeat_{stored.list_section.id}_1_field_0", "Floods")
    form.add(f"repeat_{stored.list_section.id}_2_field_0_0", "Cyclone")
    assert posted_activation_names(form, stored.list_section.id) == [
        {"id": "1", "name": "Floods"},
        {"id": "2", "name": "Cyclone"},
    ]


def test_a_name_posted_by_two_inputs_is_read_once(stored):
    form = _form(stored, names=())
    key = f"repeat_{stored.list_section.id}_3_field_0_0"
    form.add(key, "")
    form.add(key, "Cyclone")
    assert posted_activation_names(form, stored.list_section.id) == [{"id": "3", "name": "Cyclone"}]


def test_only_this_sections_entries_are_read(stored):
    form = _form(stored, names=("Floods",))
    form.add(f"repeat_{stored.list_section.id + 1}_1_field_0", "Other section")
    form.add(f"repeat_{stored.list_section.id}_2_field_0_emergency_metadata", "x")
    assert posted_activation_names(form, stored.list_section.id) == [{"id": "1", "name": "Floods"}]


def test_another_template_is_ignored(stored):
    form = _form(stored, store=_store({"Total_m1_actual": 1}))
    form["form_version_id"] = "0"
    assert check_posted_form(form) is None
