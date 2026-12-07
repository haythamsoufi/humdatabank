"""Vocabulary for data-type form items and the optional standard-indicator link."""
import pytest

from app.models.item_types import (
    assign_stored_field_type,
    bank_link_compatible,
    bank_type_to_item_type,
    bank_types_compatible_with,
    can_link_indicator,
    canonical_field_type,
    data_type_of,
    expand_item_type_list,
    family,
    is_scalar_item_type,
    legacy_api_type,
    normalize_legacy,
    widget_family_of,
)
from app.models.form_items import FormItem


@pytest.mark.unit
class TestNormalizeLegacy:
    def test_scalar_and_structural_pass_through(self):
        assert normalize_legacy("number") == "number"
        assert normalize_legacy("matrix") == "matrix"
        assert normalize_legacy("plugin_nsd_list") == "plugin_nsd_list"
        assert normalize_legacy("document") == "document_field"

    def test_legacy_indicator_uses_type_column(self):
        assert normalize_legacy("indicator", "number", bank_id=12) == "number"
        assert normalize_legacy("indicator", "YesNo") == "yesno"
        assert normalize_legacy("indicator", "count") == "number"
        assert normalize_legacy("indicator", "string") == "text"
        assert normalize_legacy("question", "single_choice") == "single_choice"

    def test_unknown_legacy_type_is_none(self):
        assert normalize_legacy("indicator", None) is None
        assert normalize_legacy("question", "not-a-type") is None

    def test_empty(self):
        assert normalize_legacy(None) is None
        assert normalize_legacy("") is None


@pytest.mark.unit
class TestFamilyAndBankMapping:
    def test_family(self):
        assert family("indicator") == "field"
        assert family("number") == "field"
        assert family("matrix") == "matrix"
        assert family("document_field") == "document"
        assert family("image") == "image"
        assert family("plugin_x") == "plugin"
        assert family("nope") is None

    def test_bank_type_mapping(self):
        assert bank_type_to_item_type("integer") == "number"
        assert bank_type_to_item_type("boolean") == "yesno"
        assert bank_type_to_item_type("percentage") == "percentage"
        assert bank_type_to_item_type("date") == "date"
        assert bank_type_to_item_type(None) is None

    def test_compatibility(self):
        assert bank_link_compatible("number", "integer") is True
        assert bank_link_compatible("yesno", "boolean") is True
        assert bank_link_compatible("text", "number") is False
        assert bank_link_compatible("indicator", "number", "number") is True
        assert "integer" in bank_types_compatible_with("number")
        assert "boolean" in bank_types_compatible_with("yesno")

    def test_link_allowed_on_every_item_that_holds_data(self):
        for kind in ("number", "text", "single_choice", "indicator", "question",
                     "matrix", "document_field", "plugin_nsd_list"):
            assert can_link_indicator(kind) is True, kind
        # Display-only items hold no value.
        assert can_link_indicator("blank") is False
        assert can_link_indicator("question", "blank") is False
        assert can_link_indicator("image") is False
        assert can_link_indicator("nope") is False

    def test_structural_items_accept_any_bank_type(self):
        assert bank_link_compatible("matrix", "number") is True
        assert bank_link_compatible("document_field", "text") is True
        assert bank_link_compatible("plugin_nsd_list", "percentage") is True
        assert bank_link_compatible("image", "number") is False
        assert bank_link_compatible("blank", "text") is False
        # Data fields still need a matching measurement type.
        assert bank_link_compatible("number", "text") is False

    def test_canonical_and_assign(self):
        assert canonical_field_type("Integer") == "number"
        assert canonical_field_type("nope", fallback="text") == "text"

        class Item:
            item_type = None
            type = None

        item = Item()
        assert assign_stored_field_type(item, "percentage") == "percentage"
        assert item.item_type == "percentage"
        assert item.type == "percentage"

    def test_scalar_helper(self):
        assert is_scalar_item_type("Number") is True
        assert is_scalar_item_type("indicator") is False


@pytest.mark.unit
class TestWidgetAndApiCompat:
    def test_widget_family(self):
        assert widget_family_of("indicator", "number", None) == "indicator"
        assert widget_family_of("question", "number", None) == "question"
        assert widget_family_of("number", "number", 5) == "indicator"
        assert widget_family_of("number", "number", None) == "question"
        assert widget_family_of("single_choice", "single_choice", 5) == "question"
        assert widget_family_of("matrix") == "matrix"

    def test_legacy_api_type(self):
        assert legacy_api_type("number", "number", 9) == "indicator"
        assert legacy_api_type("text", "text", None) == "question"
        assert legacy_api_type("matrix") == "matrix"

    def test_data_type_of(self):
        assert data_type_of("yesno") == "yesno"
        assert data_type_of("indicator", "percentage") == "percentage"
        assert data_type_of("matrix") is None

    def test_expand_list(self):
        widened = expand_item_type_list(["indicator", "matrix"])
        assert "number" in widened
        assert "question" in widened
        assert "matrix" in widened


@pytest.mark.unit
class TestFormItemVocabulary:
    def _item(self, **kwargs):
        item = FormItem.__new__(FormItem)
        FormItem._sa_class_manager.setup_instance(item)
        item.item_type = kwargs.get("item_type", "indicator")
        item.type = kwargs.get("type")
        item.indicator_bank_id = kwargs.get("indicator_bank_id")
        item.config = kwargs.get("config")
        item.order = 1
        item.label = "Label"
        return item

    def test_legacy_rows_keep_widget(self):
        indicator = self._item(item_type="indicator", type="number", indicator_bank_id=3)
        question = self._item(item_type="question", type="text")
        assert indicator.is_indicator is True
        assert indicator.is_linked_indicator is True
        assert indicator.is_field is True
        assert indicator.data_type == "number"
        assert question.is_question is True
        assert question.is_linked_indicator is False
        assert question.question_type.value == "text"

    def test_canonical_linked_number_uses_indicator_widget(self):
        item = self._item(item_type="number", type="number", indicator_bank_id=8)
        assert item.is_indicator is True
        assert item.is_question is False
        assert item.widget_family == "indicator"
        assert item.legacy_api_item_type == "indicator"
        assert item.field_type_for_js == "number"

    def test_canonical_unlinked_number_uses_question_widget(self):
        item = self._item(item_type="number", type="number", indicator_bank_id=None)
        assert item.is_question is True
        assert item.is_indicator is False
        assert item.legacy_api_item_type == "question"
        assert item.field_type_for_js == "number"

    def test_linked_choice_keeps_question_widget(self):
        item = self._item(
            item_type="single_choice",
            type="single_choice",
            indicator_bank_id=4,
        )
        assert item.is_question is True
        assert item.is_linked_indicator is True
        assert item.question_type.value == "single_choice"

    def test_data_type_when_type_column_empty(self):
        item = self._item(item_type="yesno", type=None)
        assert item.data_type == "yesno"
        assert item.field_type_for_js == "yesno"


def test_data_type_label_is_human_readable():
    from app.models.item_types import data_type_label
    assert data_type_label('number') == 'Number'
    assert data_type_label('yesno') == 'Yes / No'
    assert data_type_label('single_choice') == 'Single Choice'
    assert data_type_label('blank') == 'Blank / Note'


@pytest.mark.parametrize('item_type, type_value, expected', [
    ('number', None, True),
    ('percentage', None, True),
    ('text', None, False),
    ('yesno', None, False),
    ('date', None, False),
    ('single_choice', None, False),
    ('matrix', None, False),
    ('document_field', None, False),
    ('indicator', 'number', True),
    ('question', 'percentage', True),
    ('question', 'text', False),
])
def test_supports_default_value_depends_on_the_data_type_only(item_type, type_value, expected):
    from app.models.item_types import supports_default_value
    assert supports_default_value(item_type, type_value) is expected
