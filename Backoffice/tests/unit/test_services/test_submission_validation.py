"""Server-side answer checks run on submit (app/services/forms/submission_validation.py)."""

from unittest.mock import patch

import pytest

from app.models import FormData, RepeatGroupData, RepeatGroupInstance
from app.services.forms.submission_validation import find_submission_issues, matrix_payload_issues
from tests.factories import (
    create_test_assignment_entity_status,
    create_test_item,
    create_test_section,
    create_test_template,
    create_test_user,
)


@pytest.fixture
def form(db_session, app):
    with app.test_request_context("/"):
        template = create_test_template(db_session)
        aes = create_test_assignment_entity_status(db_session, template=template)
        yield _Form(db_session, template, aes)


class _Form:
    def __init__(self, db_session, template, aes):
        self.db, self.template, self.aes = db_session, template, aes
        self.sections = []

    def section(self, section_type="standard", name="Staff"):
        section = create_test_section(
            self.db, self.template, section_type=section_type, name=name
        )
        section.fields_ordered = []
        self.sections.append(section)
        return section

    def item(self, section, *, label="Volunteers", required=True, item_type="indicator", **kwargs):
        config = {"is_required": required, **kwargs.pop("config", {})}
        item = create_test_item(
            self.db, section, self.template, item_type=item_type, label=label, config=config, **kwargs
        )
        section.fields_ordered = [*section.fields_ordered, item]
        return item

    def answer(self, item, *, value=None, disagg_data=None, **flags):
        row = FormData(assignment_entity_status_id=self.aes.id, form_item_id=item.id, **flags)
        if disagg_data is not None:
            row.disagg_data = disagg_data
        else:
            row.value = value
        self.db.add(row)
        self.db.commit()
        return row

    def entry(self, section, number, answers=None, *, hidden=False):
        instance = RepeatGroupInstance(
            assignment_entity_status_id=self.aes.id, section_id=section.id, instance_number=number,
            created_by_user_id=create_test_user(self.db).id, is_hidden=hidden,
        )
        self.db.add(instance)
        self.db.commit()
        for item, value in (answers or {}).items():
            row = RepeatGroupData(repeat_instance_id=instance.id, form_item_id=item.id)
            row.value = value
            self.db.add(row)
        self.db.commit()
        return instance

    def issues(self, **kwargs):
        return find_submission_issues(self.aes, sections=self.sections, **kwargs)

    def codes(self, **kwargs):
        return [issue.code for issue in self.issues(**kwargs)]


class TestRequired:
    def test_missing_answer_names_section_and_field(self, form):
        item = form.item(form.section())
        (issue,) = form.issues()
        assert (issue.code, issue.item_id) == ("required", item.id)
        assert issue.message == "Staff: Volunteers is required"

    @pytest.mark.parametrize("answer", [
        {"value": "0"},
        {"value": None, "data_not_available": True},
        {"value": None, "not_applicable": True},
        {"disagg_data": {"mode": "total", "values": {"total": 0}}},
    ])
    def test_zero_and_availability_flags_answer_it(self, form, answer):
        form.answer(form.item(form.section()), **answer)
        assert form.codes() == []

    def test_optional_and_hidden_items_are_not_required(self, form):
        section = form.section()
        form.item(section, required=False)
        hidden = form.item(section, label="Hidden")
        assert form.codes(hidden_field_ids={hidden.id}) == []

    def test_hidden_section_is_skipped(self, form):
        section = form.section()
        form.item(section)
        assert form.codes(hidden_section_ids={section.id}) == []

    def test_document_needs_an_upload_or_a_reusable_one(self, form):
        item = form.item(form.section(), item_type="document_field", label="Annual report",
                         config={"cross_assignment_period_reuse": True})
        lookup = "app.services.forms.submission_validation.repository_satisfied_field_ids"
        with patch(lookup, return_value=set()):
            assert form.codes() == ["required_document"]
        with patch(lookup, return_value={item.id}):
            assert form.codes() == []


class TestRepeatEntries:
    def test_required_repeat_section_needs_an_entry(self, form):
        form.item(form.section("repeat", name="Branches"))
        (issue,) = form.issues()
        assert issue.message == "Branches requires at least one entry"

    def test_every_visible_entry_must_answer(self, form):
        section = form.section("repeat", name="Branches")
        item = form.item(section, label="Branch name")
        form.entry(section, 1, {item: "North"})
        form.entry(section, 2)
        form.entry(section, 3, hidden=True)
        (issue,) = form.issues()
        assert (issue.code, issue.instance_number) == ("repeat_required", 2)
        assert issue.message == "Branches: Branch name is required in entry 2"

    def test_documents_inside_entries_are_not_required(self, form):
        section = form.section("repeat")
        form.item(section, item_type="document_field")
        form.entry(section, 1)
        assert form.codes() == []


class TestPercentage:
    def _item(self, form, **config):
        return form.item(form.section(), required=False, type="Percentage", config=config)

    def test_total_over_100(self, form):
        form.answer(self._item(form), value="120")
        assert form.codes() == ["percentage_over_100"]

    def test_allow_over_100(self, form):
        form.answer(self._item(form, allow_over_100=True), value="120")
        assert form.codes() == []

    def test_locked_section_cannot_be_corrected_so_is_not_reported(self, form):
        item = self._item(form)
        form.answer(item, value="120")
        assert form.codes(locked_section_ids={item.section_id}) == []

    def test_breakdown_cells_are_not_limited(self, form):
        form.answer(self._item(form), disagg_data={"mode": "sex", "values": {"direct": {"male": 120}}})
        assert form.codes() == []


class _Matrix:
    id = 7
    label = "Needs"


def _codes(data, **config):
    config.setdefault("rows", ["Food"])
    config.setdefault("columns", [{"name": "people", "type": "number_whole"}])
    return [issue.code for issue in matrix_payload_issues(_Matrix(), data, config)]


class TestMatrix:
    def test_negative_and_decimal_cells(self, app):
        with app.test_request_context("/"):
            assert _codes({"Food_people": -1}) == ["matrix_negative"]
            assert _codes({"Food_people": "2.5"}) == ["matrix_not_whole"]
            assert _codes({"Food_people": "1,200"}) == []

    def test_cells_the_form_no_longer_draws_are_ignored(self, app):
        with app.test_request_context("/"):
            assert _codes({"Removed_people": -1, "_table": "x"}) == []
            assert _codes({"Removed_people": -1}, row_mode="list_library") == ["matrix_negative"]

    def test_variable_columns_are_not_checked(self, app):
        columns = [{"name": "people", "type": "number", "is_variable": True}]
        with app.test_request_context("/"):
            assert _codes({"Food_people": -1}, columns=columns) == []

    @pytest.mark.parametrize("mode, manual, expected", [
        ("strict", 9, ["matrix_row_total"]),
        ("strict", 11, ["matrix_row_total"]),
        ("strict", 10, []),
        ("partial", 9, ["matrix_row_total"]),
        ("partial", 11, []),
        ("none", 1, []),
        ("strict", {"modified": "1", "isModified": False}, []),
    ])
    def test_manual_row_totals(self, app, mode, manual, expected):
        with app.test_request_context("/"):
            assert _codes(
                {"Food_people": 10, "Food_Total": manual},
                row_total_manual_enabled=True, row_total_validation=mode,
            ) == expected

    def test_row_totals_with_looked_up_columns_are_left_to_the_browser(self, app):
        columns = [{"name": "people", "type": "number"}, {"name": "bank", "type": "number", "is_variable": True}]
        with app.test_request_context("/"):
            assert _codes(
                {"Food_people": 10, "Food_Total": 1}, columns=columns,
                row_total_manual_enabled=True, row_total_validation="strict",
            ) == []
