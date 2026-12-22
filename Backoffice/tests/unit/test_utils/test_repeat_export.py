"""Ordinary repeat entries are exported without changing their form-item IDs."""

import pytest
from openpyxl import load_workbook

from app.utils.forms.repeat_export import RepeatExportEntry, expand_export_fields


@pytest.mark.unit
def test_repeat_copies_share_the_visibility_id_but_have_separate_answer_keys():
    item = {"id": 10, "label": "Answer", "kind": "question"}
    note = {"id": 11, "label": "Instructions", "kind": "note"}
    entries = [RepeatExportEntry(1, "First"), RepeatExportEntry(4, "Fourth")]

    fields = expand_export_fields([item, note], entries)
    assert [row["id"] for row in fields] == [10, 10, 11]
    assert [row["export_value_key"] for row in fields[:2]] == ["form_item_10_r1", "form_item_10_r4"]
    assert [row["display_label"] for row in fields[:2]] == ["Answer — First", "Answer — Fourth"]
    assert expand_export_fields([item, note], []) == [item, note]


@pytest.mark.db
def test_assignment_exports_preserve_repeat_visibility_and_excel_round_trip(db_session, app, monkeypatch):
    import sys
    from unittest.mock import MagicMock

    from app.models import FormItem, FormSection, IndicatorBank
    from app.models.forms import DynamicIndicatorData, FormData, RepeatGroupData, RepeatGroupInstance
    from app.routes.forms import export
    from app.services.imports.excel_service import ExcelService
    from tests.factories import create_test_assignment_entity_status, create_test_user

    user = create_test_user(db_session, role="admin")
    aes = create_test_assignment_entity_status(db_session, commit=False)
    template = aes.assigned_form.template

    def item(section_type, label, order):
        section = FormSection(
            template_id=template.id, version_id=template.published_version_id,
            section_type=section_type, name=f"{section_type} section", order=order,
        )
        db_session.add(section)
        db_session.flush()
        field = FormItem(
            template_id=template.id, version_id=template.published_version_id, section_id=section.id,
            item_type="text", type="text", label=label, order=1,
        )
        db_session.add(field)
        db_session.flush()
        return field

    repeated = item("repeat", "Repeat answer", 1)
    plain = item("standard", "Editable answer", 2)
    matrix = FormItem(
        template_id=template.id, version_id=template.published_version_id, section_id=repeated.section_id,
        item_type="matrix", label="Repeat matrix", order=2,
        config={"matrix_config": {"rows": ["Total"], "columns": [{"name": "count", "type": "number_whole"}]}},
    )
    archived = FormItem(
        template_id=template.id, version_id=template.published_version_id, section_id=repeated.section_id,
        item_type="text", label="Archived answer", order=3, archived=True,
    )
    dynamic_section = FormSection(
        template_id=template.id, version_id=template.published_version_id, parent_section_id=repeated.section_id,
        section_type="dynamic_indicators", name="Dynamic indicators", order=3,
    )
    indicator = IndicatorBank(name="Dynamic repeat indicator", definition="Fixture", type="number", unit="People")
    db_session.add_all([matrix, archived, dynamic_section, indicator])
    db_session.flush()
    db_session.add(FormData(assignment_entity_status_id=aes.id, form_item_id=plain.id, value="editable"))
    for number, label, value, hidden, na in (
        (1, "First", "visible-repeat-answer", False, False),
        (2, "Second", "stale-repeat-answer", False, True),
        (3, "Hidden", "hidden-instance-answer", True, False),
    ):
        instance = RepeatGroupInstance(
            assignment_entity_status_id=aes.id, section_id=repeated.section_id,
            instance_number=number, instance_label=label, is_hidden=hidden, created_by_user_id=user.id,
        )
        db_session.add(instance)
        db_session.flush()
        db_session.add(RepeatGroupData(
            repeat_instance_id=instance.id, form_item_id=repeated.id, value=value, not_applicable=na,
        ))
        db_session.add(DynamicIndicatorData(
            assignment_entity_status_id=aes.id, section_id=dynamic_section.id, indicator_bank_id=indicator.id,
            added_by_user_id=user.id, repeat_instance_number=number, custom_label=f"Dynamic {label}", value=str(number),
        ))
        if number == 1:
            db_session.add_all([
                RepeatGroupData(
                    repeat_instance_id=instance.id, form_item_id=matrix.id, disagg_data={"Total_count": 65432},
                ),
                RepeatGroupData(
                    repeat_instance_id=instance.id, form_item_id=archived.id, value="archived-instance-answer",
                ),
            ])
    db_session.flush()

    renderer = MagicMock()
    monkeypatch.setitem(sys.modules, "weasyprint", renderer)
    url = f"/forms/assignment_status/{aes.id}/export_pdf"
    with app.test_request_context(url):
        export.build_assignment_pdf_bytes(aes)
        html = renderer.HTML.call_args.kwargs["string"]
        assert "visible-repeat-answer" in html
        assert "stale-repeat-answer" not in html
        assert "hidden-instance-answer" not in html
        assert "archived-instance-answer" not in html
        assert "Dynamic First — First" in html
        assert "Dynamic Hidden" not in html
        assert app.jinja_env.filters["format_number"](65432) in html
        assert "Not applicable" in html
        output, _ = ExcelService.build_assignment_workbook(aes)

    with app.test_request_context(f"{url}?hidden_fields={repeated.id},{matrix.id}"):
        export.build_assignment_pdf_bytes(aes)
        html = renderer.HTML.call_args.kwargs["string"]
        assert "visible-repeat-answer" not in html
        assert "Repeat answer" not in html
        assert "Repeat matrix" not in html

    workbook = load_workbook(output)
    sheet = workbook["Repeat entries"]
    assert [row[2:] for row in sheet.iter_rows(min_row=3, values_only=True)] == [
        (1, "First", "Repeat answer", "visible-repeat-answer"),
        (1, "First", "Repeat matrix", '{"Total_count": 65432}'),
        (2, "Second", "Repeat answer", "Not applicable"),
    ]
    # Even someone manually adding an item ID to the report tab cannot turn it into import data.
    sheet["A3"] = plain.id
    imported = ExcelService.extract_field_values(workbook)
    assert imported[plain.id]["value"] == "editable"
    assert repeated.id not in imported
