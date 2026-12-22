"""Unit tests for app.routes.admin.form_builder.helpers.item_updaters.

All update functions modify item attributes in place - no db.session needed.
FormItem objects are created directly as Python objects (no DB required).
The app fixture (session-scoped) provides Flask app context for current_app access.
"""
import json
import pytest
from unittest.mock import MagicMock, patch
from werkzeug.datastructures import ImmutableMultiDict

pytestmark = [pytest.mark.unit]

from app.routes.admin.form_builder.helpers.item_updaters import (
    is_conditions_meaningful,
    _update_indicator_fields,
    _update_question_fields,
    _update_document_field_fields,
    _update_matrix_fields,
    _update_image_fields,
    _update_item_config,
    _update_plugin_fields,
)

_BASE = 'app.routes.admin.form_builder.helpers.item_updaters'


def _make_indicator():
    """Create an indicator FormItem without DB."""
    from app.models import FormItem
    item = FormItem(
        item_type='indicator',
        section_id=1,
        template_id=1,
        version_id=1,
        label='Test Indicator',
        type='number',
        unit='count',
        order=1,
    )
    item.config = {
        'is_required': False,
        'layout_column_width': 12,
        'layout_break_after': False,
        'allowed_disaggregation_options': ['total'],
        'age_groups_config': None,
        'allow_data_not_available': False,
        'allow_not_applicable': False,
        'indirect_reach': False,
    }
    return item


def _make_question():
    """Create a question FormItem without DB."""
    from app.models import FormItem
    item = FormItem(
        item_type='question',
        section_id=1,
        template_id=1,
        version_id=1,
        label='Test Question',
        type='text',
        order=1,
    )
    item.config = {}
    return item


def _make_doc_field():
    """Create a document_field FormItem without DB."""
    from app.models import FormItem
    item = FormItem(
        item_type='document_field',
        section_id=1,
        template_id=1,
        version_id=1,
        label='Test Doc Field',
        type='document',
        order=1,
    )
    item.config = {}
    return item


def _make_matrix():
    """Create a matrix FormItem without DB."""
    from app.models import FormItem
    item = FormItem(
        item_type='matrix',
        section_id=1,
        template_id=1,
        version_id=1,
        label='Test Matrix',
        type='matrix',
        order=1,
    )
    item.config = {}
    return item


def _make_plugin_item():
    """Create a plugin FormItem without DB."""
    from app.models import FormItem
    item = FormItem(
        item_type='plugin_interactive_map',
        section_id=1,
        template_id=1,
        version_id=1,
        label='Test Plugin',
        type='plugin',
        order=1,
    )
    item.config = {}
    return item


# ---------------------------------------------------------------------------
# is_conditions_meaningful — pure logic, no DB needed
# ---------------------------------------------------------------------------

class TestIsConditionsMeaningful:
    def test_none_returns_false(self):
        assert is_conditions_meaningful(None) is False

    def test_empty_string_returns_false(self):
        assert is_conditions_meaningful("") is False

    def test_empty_dict_returns_false(self):
        assert is_conditions_meaningful({}) is False

    def test_dict_with_empty_conditions_returns_false(self):
        assert is_conditions_meaningful({"conditions": []}) is False

    def test_dict_with_no_conditions_key_returns_false(self):
        assert is_conditions_meaningful({"other": "value"}) is False

    def test_valid_conditions_dict_returns_true(self):
        data = {"conditions": [{"item_id": "1", "value": "yes"}]}
        assert is_conditions_meaningful(data) is True

    def test_valid_conditions_json_string_returns_true(self):
        data = json.dumps({"conditions": [{"item_id": "1"}]})
        assert is_conditions_meaningful(data) is True

    def test_invalid_json_returns_false(self):
        assert is_conditions_meaningful("{not-valid") is False

    def test_non_dict_json_returns_false(self):
        assert is_conditions_meaningful(json.dumps([1, 2, 3])) is False

    def test_non_list_conditions_returns_false(self):
        assert is_conditions_meaningful({"conditions": "not-a-list"}) is False

    def test_conditions_array_with_items_returns_true(self):
        data = {"conditions": [{"item_id": "5"}]}
        assert is_conditions_meaningful(json.dumps(data)) is True


# ---------------------------------------------------------------------------
# _update_indicator_fields
# ---------------------------------------------------------------------------

class TestUpdateIndicatorFields:
    def test_no_indicator_bank_change(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.getlist.return_value = ['total']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

    def test_indicator_bank_change_updates_fields(self, app):
        indicator = _make_indicator()
        new_bank = MagicMock()
        new_bank.name = "New Indicator"
        new_bank.type = "percentage"
        new_bank.unit = "percent"
        new_bank.indicator_type_id = 5
        new_bank.indicator_unit_id = 6
        new_bank.id = 999

        form = MagicMock()
        form.indicator_bank_id.data = 999
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.getlist.return_value = ['total']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = new_bank
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=False):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.label == "New Indicator"

    def test_label_override_applied(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = ImmutableMultiDict([
            ('indicator_label_override', 'Custom Label'),
            ('allowed_disaggregation_options', 'total'),
        ])

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.label == 'Custom Label'

    def test_empty_label_override_reverts_to_bank_name(self, app):
        indicator = _make_indicator()
        indicator.indicator_bank = MagicMock()
        indicator.indicator_bank.name = "Bank Name"
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = ImmutableMultiDict([
            ('indicator_label_override', ''),
            ('allowed_disaggregation_options', 'total'),
        ])

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

    def test_definition_override(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.__contains__ = lambda s, k: k in ['definition', 'allowed_disaggregation_options']
        request_form.getlist.side_effect = lambda k: ['My definition'] if k == 'definition' else ['total']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.definition == 'My definition'

    def test_empty_definition_clears(self, app):
        indicator = _make_indicator()
        indicator.definition = "Old def"
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.__contains__ = lambda s, k: k in ['definition', 'allowed_disaggregation_options']
        request_form.getlist.side_effect = lambda k: [''] if k == 'definition' else ['total']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.definition is None

    def test_label_translations_filtered(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None

        lt = json.dumps({"en": "English Label", "xx": "Unknown Label"})
        request_form = ImmutableMultiDict([
            ('label_translations', lt),
            ('allowed_disaggregation_options', 'total'),
        ])

        app.config['SUPPORTED_LANGUAGES'] = ['en']
        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.label_translations == {"en": "English Label"}

    def test_label_translations_cleared_on_empty(self, app):
        indicator = _make_indicator()
        indicator.label_translations = {"en": "old"}
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = ImmutableMultiDict([
            ('label_translations', ''),
            ('allowed_disaggregation_options', 'total'),
        ])

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.label_translations is None

    def test_definition_translations(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None

        dt = json.dumps({"en": "English Def"})
        request_form = ImmutableMultiDict([
            ('definition_translations', dt),
            ('allowed_disaggregation_options', 'total'),
        ])

        app.config['SUPPORTED_LANGUAGES'] = ['en']
        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.definition_translations == {"en": "English Def"}

    def test_disaggregation_forced_to_total_when_not_supported(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['age', 'gender']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.getlist.return_value = ['age', 'gender']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = MagicMock()
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=False):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.config['allowed_disaggregation_options'] == ['total']

    def test_default_value_updated(self, app):
        indicator = _make_indicator()
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.getlist.return_value = ['total']
        request_form.get.side_effect = lambda k, d=None: '42' if k == 'default_value' else d

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.config.get('default_value') == '42'

    def test_config_initialized_when_none(self, app):
        indicator = _make_indicator()
        indicator.config = None
        form = MagicMock()
        form.indicator_bank_id.data = indicator.indicator_bank_id
        form.allowed_disaggregation_options.data = ['total']
        form.age_groups_config.data = None
        request_form = MagicMock()
        request_form.getlist.return_value = ['total']
        request_form.get.return_value = None

        with patch(f'{_BASE}.IndicatorBank') as MockIB:
            MockIB.query.get.return_value = None
            with patch('app.utils.indicators.indicator_utils.supports_disaggregation', return_value=True):
                _update_indicator_fields(indicator, form, request_form)

        assert indicator.config is not None
        assert 'allowed_disaggregation_options' in indicator.config


# ---------------------------------------------------------------------------
# _update_question_fields
# ---------------------------------------------------------------------------

def _make_question_form(label="Q1", definition="", question_type='text',
                        unit=None, options_json_data=None):
    form = MagicMock()
    form.definition.data = definition
    form.label.data = label
    form.question_type.data = question_type
    form.unit = MagicMock()
    form.unit.data = unit
    form.prefix = None
    form.options_json = MagicMock()
    form.options_json.data = options_json_data
    return form


class TestUpdateQuestionFields:
    def test_updates_basic_fields(self, app):
        question = _make_question()
        form = _make_question_form(label="My label", definition="My definition")
        _update_question_fields(question, form, {})
        assert question.definition == "My definition"
        assert question.label == "My label"
        assert question.type == 'text'

    def test_blank_question_allows_empty_label(self, app):
        question = _make_question()
        form = _make_question_form(label="", question_type='blank')
        _update_question_fields(question, form, {})
        assert question.label == ""

    def test_non_blank_question_gets_default_label(self, app):
        question = _make_question()
        form = _make_question_form(label="", question_type='text')
        _update_question_fields(question, form, {})
        assert question.label == 'Question'

    def test_single_choice_with_manual_options(self, app):
        question = _make_question()
        options = [{"label": "Yes", "value": "yes"}, {"label": "No", "value": "no"}]
        form = _make_question_form(label="Q1", question_type='single_choice',
                                   options_json_data=json.dumps(options))
        _update_question_fields(question, form, {'options_source': 'manual'})
        assert question.options_json == options
        assert question.lookup_list_id is None

    def test_single_choice_with_invalid_options_json(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice',
                                   options_json_data="invalid-json")
        _update_question_fields(question, form, {'options_source': 'manual'})
        assert question.options_json is None

    def test_calculated_with_plugin_lookup_list(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': 'reporting_currency',
            'list_display_column': 'code'
        }
        _update_question_fields(question, form, request_form)
        assert question.lookup_list_id == 'reporting_currency'
        assert question.list_display_column == 'code'
        assert question.options_json is None

    def test_calculated_with_db_lookup_list(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='multiple_choice')
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': '5',
            'list_display_column': 'name'
        }

        with patch(f'{_BASE}.LookupList') as MockLL:
            mock_ll = MagicMock()
            mock_ll.columns_config = [{'name': 'name'}]
            MockLL.query.get.return_value = mock_ll
            _update_question_fields(question, form, request_form)

        assert question.lookup_list_id == 5

    def test_calculated_with_unknown_db_lookup_list(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': '999',
        }

        with patch(f'{_BASE}.LookupList') as MockLL:
            MockLL.query.get.return_value = None
            _update_question_fields(question, form, request_form)

        assert question.lookup_list_id is None

    def test_label_translations(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1")
        lt = json.dumps({"en": "English Q"})
        request_form = {'label_translations': lt}
        app.config['SUPPORTED_LANGUAGES'] = ['en', 'fr']
        _update_question_fields(question, form, request_form)
        assert question.label_translations == {"en": "English Q"}

    def test_options_translations(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        ot = json.dumps([{"en": "Yes", "fr": "Oui"}, {"en": "No", "fr": "Non"}])
        _update_question_fields(question, form, {'options_source': 'manual', 'options_translations_json': ot})
        assert question.options_translations is not None

    def test_filters_json_for_calculated_list(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        filters = json.dumps([{"field": "active", "value": "true"}])
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': 'my_list',
            'list_filters_json': filters
        }
        _update_question_fields(question, form, request_form)
        assert question.list_filters_json is not None

    def test_invalid_filter_json_is_cleared(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': 'my_list',
            'list_filters_json': 'invalid-json'
        }
        _update_question_fields(question, form, request_form)
        assert question.list_filters_json is None

    def test_definition_translations(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1")
        dt = json.dumps({"en": "English Def"})
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_question_fields(question, form, {'definition_translations': dt})
        assert question.definition_translations == {"en": "English Def"}

    def test_columns_config_display_column_default(self, app):
        question = _make_question()
        form = _make_question_form(label="Q1", question_type='single_choice')
        request_form = {
            'options_source': 'calculated',
            'lookup_list_id': '10',
        }

        with patch(f'{_BASE}.LookupList') as MockLL:
            mock_ll = MagicMock()
            mock_ll.columns_config = [{'name': 'first_col'}]
            MockLL.query.get.return_value = mock_ll
            _update_question_fields(question, form, request_form)

        assert question.list_display_column == 'first_col'


# ---------------------------------------------------------------------------
# _update_document_field_fields
# ---------------------------------------------------------------------------

def _make_doc_form(label="Doc", description="", max_documents=None):
    form = MagicMock()
    form.label.data = label
    form.description.data = description
    form.max_documents = MagicMock()
    form.max_documents.data = max_documents
    return form


class TestUpdateDocumentFieldFields:
    def test_updates_label_and_description(self, app):
        doc = _make_doc_field()
        form = _make_doc_form(label="Document Label", description="Document Description", max_documents=5)
        _update_document_field_fields(doc, form, {})
        assert doc.label == "Document Label"
        assert doc.description == "Document Description"
        assert doc.config['max_documents'] == 5

    def test_max_documents_from_request_form(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {'max_documents': '3'})
        assert doc.config['max_documents'] == 3

    def test_invalid_max_documents_is_none(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {'max_documents': 'not-a-number'})
        assert doc.config['max_documents'] is None

    def test_document_type_from_form(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        form.document_type = MagicMock()
        form.document_type.data = "report"
        _update_document_field_fields(doc, form, {})
        assert doc.config['document_type'] == 'report'

    def test_document_type_from_request_form(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        del form.document_type
        _update_document_field_fields(doc, form, {'document_type': 'contract'})
        assert doc.config['document_type'] == 'contract'

    def test_show_year_true_clears_preset_period(self, app):
        doc = _make_doc_field()
        doc.config = {'preset_period': '2024', 'preset_period_use_assignment': True}
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {'show_year': 'true'})
        assert doc.config['show_year'] is True
        assert 'preset_period' not in doc.config
        assert 'preset_period_use_assignment' not in doc.config

    def test_preset_period_assignment_mode(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {
            'show_year': '',
            'preset_period_mode_value': 'assignment'
        })
        assert doc.config['preset_period_use_assignment'] is True
        assert doc.config['preset_period'] is None

    def test_preset_period_custom_mode(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {
            'show_year': '',
            'preset_period_mode': 'custom',
            'preset_period': '2025'
        })
        assert doc.config['preset_period_use_assignment'] is False
        assert doc.config['preset_period'] == '2025'

    def test_config_initialized_when_none(self, app):
        doc = _make_doc_field()
        doc.config = None
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {})
        assert doc.config is not None
        assert 'show_language' in doc.config

    def test_display_options_set(self, app):
        doc = _make_doc_field()
        form = _make_doc_form()
        _update_document_field_fields(doc, form, {
            'show_language': 'on',
            'show_document_type': 'true',
            'show_public_checkbox': '1',
            'allow_single_year': 'true',
            'allow_year_range': 'on',
            'allow_month_range': '1',
            'cross_assignment_period_reuse': 'true',
        })
        assert doc.config['show_language'] is True
        assert doc.config['show_document_type'] is True
        assert doc.config['show_public_checkbox'] is True
        assert doc.config['allow_single_year'] is True
        assert doc.config['allow_year_range'] is True
        assert doc.config['allow_month_range'] is True
        assert doc.config['cross_assignment_period_reuse'] is True


# ---------------------------------------------------------------------------
# _update_matrix_fields
# ---------------------------------------------------------------------------

def _make_matrix_form(label="M", description="", matrix_config_data=None):
    form = MagicMock()
    form.label.data = label
    form.description.data = description
    form.matrix_config = MagicMock()
    form.matrix_config.data = matrix_config_data
    return form


class TestUpdateMatrixFields:
    def test_updates_label_and_description(self, app):
        matrix = _make_matrix()
        form = _make_matrix_form(label="Matrix Label", description="Matrix Desc")
        _update_matrix_fields(matrix, form, {})
        assert matrix.label == "Matrix Label"
        assert matrix.description == "Matrix Desc"

    def test_matrix_config_parsed_and_stored(self, app):
        matrix = _make_matrix()
        mc = {"type": "matrix", "rows": ["Row1", "Row2"], "columns": [{"name": "Col1"}]}
        form = _make_matrix_form(matrix_config_data=json.dumps(mc))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {})
        assert matrix.config['matrix_config']['type'] == 'matrix'
        assert matrix.config['matrix_config']['rows'] == ["Row1", "Row2"]

    def test_invalid_matrix_config_is_ignored(self, app):
        matrix = _make_matrix()
        matrix.config = {'existing': True}
        form = _make_matrix_form(matrix_config_data="invalid-json")
        _update_matrix_fields(matrix, form, {})
        # Invalid JSON is skipped for matrix_config, but other form fields may still update config
        assert 'existing' in matrix.config
        assert 'matrix_config' not in matrix.config

    def test_list_library_mode_sets_lookup_fields(self, app):
        matrix = _make_matrix()
        mc = {
            "type": "matrix",
            "row_mode": "list_library",
            "lookup_list_id": 10,
            "list_display_column": "name",
            "list_filters": [{"field": "active"}],
            "columns": []
        }
        form = _make_matrix_form(matrix_config_data=json.dumps(mc))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {})
        assert matrix.lookup_list_id == 10
        assert matrix.list_display_column == "name"

    def test_manual_mode_clears_lookup_fields(self, app):
        matrix = _make_matrix()
        matrix.lookup_list_id = 5
        matrix.list_display_column = "name"
        mc = {"type": "matrix", "row_mode": "manual", "columns": []}
        form = _make_matrix_form(matrix_config_data=json.dumps(mc))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {})
        assert matrix.lookup_list_id is None
        assert matrix.list_display_column is None

    def test_label_translations_stored(self, app):
        matrix = _make_matrix()
        form = _make_matrix_form()
        lt = json.dumps({"en": "Matrix En"})
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {'label_translations': lt})
        assert matrix.label_translations == {"en": "Matrix En"}

    def test_column_name_translations_normalized(self, app):
        matrix = _make_matrix()
        mc = {
            "type": "matrix",
            "columns": [
                {"name": "Col1", "name_translations": {"en": "English Col", "xx": "Invalid"}}
            ]
        }
        form = _make_matrix_form(matrix_config_data=json.dumps(mc))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {})
        stored_cols = matrix.config['matrix_config']['columns']
        assert stored_cols[0].get('name_translations') == {"en": "English Col"}

    def test_description_translations_stored(self, app):
        matrix = _make_matrix()
        form = _make_matrix_form()
        dt = json.dumps({"en": "Desc En"})
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {'description_translations': dt})
        assert matrix.description_translations == {"en": "Desc En"}

    def test_runtime_column_flags_are_kept_when_builder_omits_them(self, app):
        matrix = _make_matrix()
        matrix.config = {
            'matrix_config': {
                'columns': [
                    {'name': 'yes', 'type': 'tick', 'exclusive_group': 'yes_no'},
                    {'name': 'cost_usd', 'type': 'number_decimal', 'include_in_row_total': False},
                    {'name': 'pct', 'type': 'number_decimal', 'total_must_equal': 100},
                ]
            }
        }
        mc = {
            'type': 'matrix',
            'columns': [
                {'name': 'yes', 'type': 'tick'},
                {'name': 'cost_usd', 'type': 'number_decimal'},
                {'name': 'pct', 'type': 'number_decimal'},
            ],
        }
        form = _make_matrix_form(matrix_config_data=json.dumps(mc))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_matrix_fields(matrix, form, {})
        cols = {col['name']: col for col in matrix.config['matrix_config']['columns']}
        assert cols['yes']['exclusive_group'] == 'yes_no'
        assert cols['cost_usd']['include_in_row_total'] is False
        assert cols['pct']['total_must_equal'] == 100

    def test_additional_config_fields_updated_via_item_config(self, app):
        """Shared layout/data flags are written by _update_item_config, not _update_matrix_fields."""
        matrix = _make_matrix()
        form = _make_form_with_config(allow_dna=True, allow_na=True, indirect_reach=True)
        _update_item_config(matrix, form, {})
        assert matrix.config['allow_data_not_available'] is True
        assert matrix.config['allow_not_applicable'] is True
        assert matrix.config['indirect_reach'] is True


# ---------------------------------------------------------------------------
# _update_item_config
# ---------------------------------------------------------------------------

def _make_form_with_config(is_required=False, width='12', break_after=False,
                           allow_dna=False, allow_na=False, allow_disability=False,
                           indirect_reach=False, privacy='ifrc_network'):
    form = MagicMock()
    form.is_required = MagicMock()
    form.is_required.data = is_required
    form.layout_column_width = MagicMock()
    form.layout_column_width.data = width
    form.layout_break_after = MagicMock()
    form.layout_break_after.data = break_after
    form.allow_data_not_available = MagicMock()
    form.allow_data_not_available.data = allow_dna
    form.allow_not_applicable = MagicMock()
    form.allow_not_applicable.data = allow_na
    form.allow_disability_questions = MagicMock()
    form.allow_disability_questions.data = allow_disability
    form.indirect_reach = MagicMock()
    form.indirect_reach.data = indirect_reach
    form.privacy = MagicMock()
    form.privacy.data = privacy
    return form


class TestUpdateItemConfig:
    def test_initializes_empty_config(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = None
        form = _make_form_with_config(is_required=True, width='6', privacy='ifrc_network')
        _update_item_config(item, form, {})
        assert item.config is not None
        assert item.config['is_required'] is True
        assert item.config['layout_column_width'] == '6'

    def test_allow_over_100_from_request_form(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config(privacy='public')
        _update_item_config(item, form, {'allow_over_100': 'true'})
        assert item.config['allow_over_100'] is True

    def test_allow_over_100_from_config_json(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config()
        _update_item_config(item, form, {'config': json.dumps({'allow_over_100': True})})
        assert item.config['allow_over_100'] is True

    # -----------------------------------------------------------------------
    # Checkbox absence / preserve-existing behaviour
    #
    # FormData omits unchecked HTML checkboxes, so the backend must distinguish
    # between "user unchecked" (value explicitly False in config JSON) and
    # "field not relevant to this request" (key absent entirely).
    #
    # Fields that require explicit serialization from the frontend:
    #   exclude_from_completion_rate, allow_over_100, allow_other,
    #   unique_options_in_section, use_as_repeat_entry_title,
    #   limit_entries_to_option_count
    #
    # Each field: absent request → preserve existing / absent request → set via config JSON.
    # -----------------------------------------------------------------------

    @pytest.mark.parametrize('field,initial', [
        ('exclude_from_completion_rate', True),
        ('allow_over_100',              True),
        ('allow_other',                 True),
        ('unique_options_in_section',   True),
        ('use_as_repeat_entry_title',   True),
        ('limit_entries_to_option_count', True),
    ])
    def test_config_bool_absent_preserves_existing_true(self, app, field, initial):
        """When a config-JSON checkbox field is absent from the request the stored value is kept.

        This covers the case where the frontend payload doesn't include the field
        (e.g. it is not applicable to the current item type and the modal doesn't
        render its checkbox), so the backend must not silently reset it to False.
        """
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='text', order=1)
        item.config = {field: initial}
        form = _make_form_with_config()
        _update_item_config(item, form, {})   # nothing in request — field absent
        assert item.config[field] is True, (
            f"'{field}' should be preserved as True when absent from request; "
            f"got {item.config[field]!r}"
        )

    @pytest.mark.parametrize('field', [
        'exclude_from_completion_rate',
        'allow_over_100',
        'allow_other',
        'unique_options_in_section',
        'use_as_repeat_entry_title',
        'limit_entries_to_option_count',
    ])
    def test_config_bool_explicit_false_in_config_json_saves_false(self, app, field):
        """An explicit False in the config JSON (sent by the frontend for unchecked boxes) saves False.

        The frontend serializes all config-panel checkboxes into the 'config' JSON hidden
        field before submission so the backend always receives the current state — checked
        or unchecked.  This test asserts that the False value is respected.
        """
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='text', order=1)
        item.config = {field: True}   # previously True
        form = _make_form_with_config()
        _update_item_config(item, form, {'config': json.dumps({field: False})})
        assert item.config[field] is False, (
            f"'{field}' should be False when config JSON sends False; "
            f"got {item.config[field]!r}"
        )

    @pytest.mark.parametrize('field', [
        'exclude_from_completion_rate',
        'allow_over_100',
        'allow_other',
        'unique_options_in_section',
        'use_as_repeat_entry_title',
        'limit_entries_to_option_count',
    ])
    def test_config_bool_explicit_true_in_direct_field_saves_true(self, app, field):
        """Direct request field (checkbox=on) takes priority over config JSON."""
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='text', order=1)
        item.config = {field: False}
        form = _make_form_with_config()
        _update_item_config(item, form, {field: 'on'})
        assert item.config[field] is True

    def test_exclude_from_completion_rate_false_in_config_json_saves_false(self, app):
        """Regression: unchecking 'Exclude from completion rate' in the modal must save False.

        Before the fix, absent-from-request preserved the existing True value even when
        the user had unchecked the box (because FormData drops unchecked checkboxes).
        The frontend now serialises the checkbox state into the config JSON field, so this
        test exercises the full round-trip: previous=True, config JSON sends False → saved False.
        """
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='textarea', order=1)
        item.config = {'exclude_from_completion_rate': True}
        form = _make_form_with_config()
        # Simulate what the frontend sends after the user unchecks the box
        payload = {'config': json.dumps({'exclude_from_completion_rate': False})}
        _update_item_config(item, form, payload)
        assert item.config['exclude_from_completion_rate'] is False

    def test_privacy_normalized_to_ifrc_network_for_unknown_value(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config(privacy='unknown_value')
        _update_item_config(item, form, {})
        assert item.config['privacy'] == 'ifrc_network'

    def test_privacy_public_accepted(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config(privacy='public')
        _update_item_config(item, form, {})
        assert item.config['privacy'] == 'public'

    def test_layout_width_fallback_from_request_form(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = MagicMock()
        del form.layout_column_width
        form.is_required = MagicMock()
        form.is_required.data = False
        form.layout_break_after = MagicMock()
        form.layout_break_after.data = False
        form.allow_data_not_available = MagicMock()
        form.allow_data_not_available.data = False
        form.allow_not_applicable = MagicMock()
        form.allow_not_applicable.data = False
        form.allow_disability_questions = MagicMock()
        form.allow_disability_questions.data = False
        form.indirect_reach = MagicMock()
        form.indirect_reach.data = False
        form.privacy = MagicMock()
        form.privacy.data = 'ifrc_network'
        _update_item_config(item, form, {'layout_column_width': '4'})
        assert item.config['layout_column_width'] == '4'

    def test_all_flags_set(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config(
            is_required=True, width='12', break_after=True,
            allow_dna=True, allow_na=True, allow_disability=True,
            indirect_reach=True, privacy='public'
        )
        _update_item_config(item, form, {})
        assert item.config['is_required'] is True
        assert item.config['layout_break_after'] is True
        assert item.config['allow_data_not_available'] is True
        assert item.config['allow_not_applicable'] is True
        assert item.config['allow_disability_questions'] is True
        assert item.config['indirect_reach'] is True
        assert item.config['privacy'] == 'public'

    def test_carry_forward_disabled_strips_sources_and_priority(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {
            'carry_forward': True,
            'carry_forward_sources': [{'template_id': '__current__', 'item_id': '__current__'}],
            'carry_forward_priority': 'assignment',
        }
        form = _make_form_with_config()
        _update_item_config(item, form, {
            'carry_forward_sources': json.dumps([
                {'template_id': '__current__', 'item_id': '__current__'},
            ]),
            'carry_forward_priority': 'assignment',
        })
        assert item.config['carry_forward'] is False
        assert 'carry_forward_sources' not in item.config
        assert 'carry_forward_priority' not in item.config

    def test_carry_forward_enabled_persists_sources_and_priority(self, app):
        from app.models import FormItem
        item = FormItem(item_type='indicator', section_id=1, template_id=1, version_id=1,
                        label='I', type='number', order=1)
        item.config = {}
        form = _make_form_with_config()
        sources = [{'template_id': 22, 'item_id': 1314}]
        _update_item_config(item, form, {
            'carry_forward': 'on',
            'carry_forward_sources': json.dumps(sources),
            'carry_forward_priority': 'assignment',
        })
        assert item.config['carry_forward'] is True
        assert item.config['carry_forward_sources'] == sources
        assert item.config['carry_forward_priority'] == 'assignment'

    def test_entry_form_hint_disabled_strips_text_and_translations(self, app):
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='number', order=1)
        item.config = {
            'show_hint': True,
            'hint_text': 'Use whole numbers only.',
            'hint_text_translations': {'en': 'Use whole numbers only.'},
            'hint_style': 'info',
        }
        form = _make_form_with_config()
        _update_item_config(item, form, {})
        assert item.config['show_hint'] is False
        assert 'hint_text' not in item.config
        assert 'hint_text_translations' not in item.config
        assert 'hint_style' not in item.config

    def test_entry_form_hint_enabled_persists_text_and_translations(self, app):
        from app.models import FormItem
        item = FormItem(item_type='matrix', section_id=1, template_id=1, version_id=1,
                        label='M', order=1)
        item.config = {}
        form = _make_form_with_config()
        translations = {'en': 'Number format hint', 'fr': 'Format numérique'}
        # Set SUPPORTED_LANGUAGES explicitly so this test is not sensitive to
        # test execution order (another test sets it to ['en'] only).
        prev = app.config.get('SUPPORTED_LANGUAGES')
        app.config['SUPPORTED_LANGUAGES'] = ['en', 'fr']
        try:
            _update_item_config(item, form, {
                'show_hint': 'on',
                'hint_text': 'Number format hint',
                'hint_text_translations': json.dumps(translations),
                'hint_style': 'tip',
            })
        finally:
            app.config['SUPPORTED_LANGUAGES'] = prev
        assert item.config['show_hint'] is True
        assert item.config['hint_text'] == 'Number format hint'
        assert item.config['hint_text_translations'] == translations
        assert item.config['hint_style'] == 'tip'

    def test_entry_form_hint_default_style_not_stored(self, app):
        from app.models import FormItem
        item = FormItem(item_type='question', section_id=1, template_id=1, version_id=1,
                        label='Q', type='text', order=1)
        item.config = {}
        form = _make_form_with_config()
        _update_item_config(item, form, {
            'show_hint': 'on',
            'hint_text': 'Plain note',
            'hint_style': 'warning',
        })
        assert item.config['show_hint'] is True
        assert 'hint_style' not in item.config


# ---------------------------------------------------------------------------
# _update_plugin_fields
# ---------------------------------------------------------------------------

def _make_plugin_form(label="Plugin", description="", is_required=False,
                      layout_width=12, break_after=False, allow_dna=False,
                      allow_na=False, indirect_reach=False, privacy='ifrc_network'):
    form = MagicMock()
    form.label = MagicMock()
    form.label.data = label
    form.description = MagicMock()
    form.description.data = description
    form.is_required = MagicMock()
    form.is_required.data = is_required
    form.layout_column_width = MagicMock()
    form.layout_column_width.data = layout_width
    form.layout_break_after = MagicMock()
    form.layout_break_after.data = break_after
    form.allow_data_not_available = MagicMock()
    form.allow_data_not_available.data = allow_dna
    form.allow_not_applicable = MagicMock()
    form.allow_not_applicable.data = allow_na
    form.indirect_reach = MagicMock()
    form.indirect_reach.data = indirect_reach
    form.privacy = MagicMock()
    form.privacy.data = privacy
    return form


class TestUpdatePluginFields:
    def test_updates_label_and_description(self, app):
        plugin = _make_plugin_item()
        form = _make_plugin_form(label="Plugin Label", description="Plugin Desc")
        _update_plugin_fields(plugin, form, {})
        assert plugin.label == "Plugin Label"
        assert plugin.description == "Plugin Desc"

    def test_plugin_config_updated(self, app):
        plugin = _make_plugin_item()
        form = _make_plugin_form()
        plugin_cfg = {'zoom': 5}
        _update_plugin_fields(plugin, form, {'plugin_config': json.dumps(plugin_cfg)})
        assert plugin.config['plugin_config'] == plugin_cfg

    def test_allow_over_100_set_via_request(self, app):
        plugin = _make_plugin_item()
        form = _make_plugin_form(privacy='public')
        _update_plugin_fields(plugin, form, {'allow_over_100': 'on'})
        assert plugin.config['allow_over_100'] is True

    def test_config_initialized_when_none(self, app):
        plugin = _make_plugin_item()
        plugin.config = None
        form = _make_plugin_form()
        _update_plugin_fields(plugin, form, {})
        assert plugin.config is not None

    def test_layout_width_from_request_form(self, app):
        plugin = _make_plugin_item()
        form = _make_plugin_form()
        del form.layout_column_width
        _update_plugin_fields(plugin, form, {'layout_column_width': '8'})
        assert plugin.config['layout_column_width'] == 8


def _make_image_item():
    from app.models import FormItem
    return FormItem(
        item_type='image',
        label='Caption',
        description='Alt',
        config={'image': {'alignment': 'center', 'max_width': '100%', 'sources': {}}},
    )


def _make_image_form(label='Caption', description='Alt', image_config_data=None):
    form = MagicMock()
    form.label.data = label
    form.description.data = description
    form.image_config = MagicMock()
    form.image_config.data = image_config_data
    return form


class TestUpdateImageFields:
    def test_updates_label_description_and_config(self, app):
        image = _make_image_item()
        cfg = {
            'image': {
                'alignment': 'right',
                'max_width': '75%',
                'sources': {'en': {'source_type': 'url', 'url': 'https://example.org/a.png'}},
            }
        }
        form = _make_image_form(image_config_data=json.dumps(cfg))
        app.config['SUPPORTED_LANGUAGES'] = ['en']
        _update_image_fields(image, form, {})
        assert image.label == 'Caption'
        assert image.description == 'Alt'
        assert image.config['image']['sources']['en']['url'] == 'https://example.org/a.png'
        assert image.config['is_required'] is False

    def test_label_translations_stored(self, app):
        image = _make_image_item()
        form = _make_image_form()
        app.config['SUPPORTED_LANGUAGES'] = ['en', 'fr']
        _update_image_fields(image, form, {'label_translations': json.dumps({'fr': 'Légende'})})
        assert image.label_translations == {'fr': 'Légende'}


def _fake_bank(bank_type='number', unit='People'):
    bank = MagicMock()
    bank.id = 77
    bank.type = bank_type
    bank.unit = unit
    bank.indicator_type_id = 3
    bank.indicator_unit_id = 4
    return bank


class TestApplyOptionalIndicatorLink:
    """The shared standard-indicator link works on every item kind that holds data."""

    @pytest.mark.parametrize('maker', [_make_matrix, _make_doc_field, _make_plugin_item])
    def test_structural_items_link_to_any_bank_type(self, maker):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = maker()
        with patch(f'{_BASE}.IndicatorBank') as bank_cls, patch(f'{_BASE}.flash') as flash:
            bank_cls.query.get.return_value = _fake_bank('text')
            _apply_optional_indicator_link(item, ImmutableMultiDict({'indicator_bank_id': '77'}))
        assert item.indicator_bank_id == 77
        assert item.indicator_type_id == 3
        assert item.indicator_unit_id == 4
        # Structural items keep no unit of their own.
        assert not item.unit
        flash.assert_not_called()

    def test_empty_value_unlinks(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = _make_matrix()
        item.indicator_bank_id = 77
        _apply_optional_indicator_link(item, ImmutableMultiDict({'indicator_bank_id': ''}))
        assert item.indicator_bank_id is None

    def test_absent_key_keeps_link(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = _make_matrix()
        item.indicator_bank_id = 77
        _apply_optional_indicator_link(item, ImmutableMultiDict({}))
        assert item.indicator_bank_id == 77

    def test_display_only_items_cannot_be_linked(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = _make_image_item()
        item.indicator_bank_id = 77
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            _apply_optional_indicator_link(item, ImmutableMultiDict({'indicator_bank_id': '77'}))
            bank_cls.query.get.assert_not_called()
        assert item.indicator_bank_id is None

    def test_data_field_requires_matching_measurement_type(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = _make_question()
        item.item_type = 'text'
        with patch(f'{_BASE}.IndicatorBank') as bank_cls, patch(f'{_BASE}.flash') as flash:
            bank_cls.query.get.return_value = _fake_bank('number')
            _apply_optional_indicator_link(item, ImmutableMultiDict({'indicator_bank_id': '77'}))
        assert item.indicator_bank_id is None
        flash.assert_called_once()

    def test_data_field_fills_empty_unit(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_optional_indicator_link
        item = _make_question()
        item.item_type = 'number'
        item.type = 'number'
        item.unit = None
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = _fake_bank('integer', unit='People')
            _apply_optional_indicator_link(item, ImmutableMultiDict({'indicator_bank_id': '77'}))
        assert item.indicator_bank_id == 77
        assert item.unit == 'People'


class TestSanitizeBlankBodyHtml:
    def test_preserves_empty_line_between_paragraphs(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        html = (
            'First paragraph.'
            '<div><br></div>'
            '<div><b>Second</b> paragraph.</div>'
        )
        out = sanitize_blank_body_html(html)
        assert 'First paragraph.<br><br><b>Second</b>' in out

    def test_preserves_empty_line_after_unwrapped_first_block(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        # Content re-loaded from DB is often flat text before an empty contenteditable div.
        html = (
            'First paragraph.'
            '<div><br></div>'
            '<div><b>Funding requirement:</b> details.</div>'
        )
        out = sanitize_blank_body_html(html)
        assert 'First paragraph.<br><br><b>Funding requirement:</b>' in out

    def test_collapses_trailing_soft_break_in_block(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        html = 'Line one<br><div>Line two</div>'
        out = sanitize_blank_body_html(html)
        assert out == 'Line one<br>Line two'

    def test_preserves_leading_break_in_block_after_unwrapped_text(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        html = (
            'First paragraph.'
            '<div><br><b>Funding requirement:</b> details.</div>'
        )
        out = sanitize_blank_body_html(html)
        assert 'First paragraph.<br><br><b>Funding requirement:</b>' in out

    def test_idempotent_on_stored_double_break(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        once = 'First.<br><br><b>Second</b>'
        assert sanitize_blank_body_html(once) == once

    def test_preserves_text_colour_painted_onto_bold(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        # execCommand('foreColor') on already-bold text sets style on <b>, not a span.
        html = '<b style="color: rgb(37, 99, 235);">These two indicators</b>'
        out = sanitize_blank_body_html(html)
        assert out == '<b style="color: rgb(37, 99, 235);">These two indicators</b>'

    def test_preserves_text_colour_on_italic_and_link(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        italic = sanitize_blank_body_html('<i style="color:#dc2626">note</i>')
        assert 'color:#dc2626' in italic or 'color: #dc2626' in italic
        link = sanitize_blank_body_html(
            '<a href="https://example.org" style="color:#16a34a">docs</a>'
        )
        assert 'https://example.org' in link
        assert 'color:#16a34a' in link or 'color: #16a34a' in link

    def test_drops_non_colour_css_on_bold(self):
        from app.routes.admin.form_builder.helpers.item_updaters import sanitize_blank_body_html

        html = '<b style="color: rgb(37, 99, 235); background: url(javascript:alert(1))">x</b>'
        out = sanitize_blank_body_html(html)
        assert 'javascript' not in out
        assert 'background' not in out
        assert 'rgb(37, 99, 235)' in out


def _linked_number_field(bank_id=77):
    item = _make_question()
    item.item_type = 'number'
    item.type = 'number'
    item.indicator_bank_id = bank_id
    item.config = {}
    return item


class TestApplyIndicatorReportingSettings:
    """A linked Number/Yes-No/... field carries the old indicator reporting options."""

    def test_saves_disaggregation_and_age_groups(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_reporting_settings
        item = _linked_number_field()
        form = ImmutableMultiDict([
            ('allowed_disaggregation_options', 'total'),
            ('allowed_disaggregation_options', 'sex'),
            ('age_groups_config', '0-4,5+'),
        ])
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = _fake_bank('number', unit='People')
            _apply_indicator_reporting_settings(item, form)
        assert item.config['allowed_disaggregation_options'] == ['total', 'sex']
        assert item.config['age_groups_config'] == '0-4,5+'

    def test_unit_without_disaggregation_forces_total(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_reporting_settings
        item = _linked_number_field()
        form = ImmutableMultiDict([('allowed_disaggregation_options', 'sex'), ('age_groups_config', '0-4')])
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = _fake_bank('number', unit='CHF')
            _apply_indicator_reporting_settings(item, form)
        assert item.config['allowed_disaggregation_options'] == ['total']
        assert item.config['age_groups_config'] is None

    def test_unlinked_field_is_untouched(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_reporting_settings
        item = _make_question()
        item.indicator_bank_id = None
        item.config = {}
        _apply_indicator_reporting_settings(item, ImmutableMultiDict({'allowed_disaggregation_options': 'sex'}))
        assert 'allowed_disaggregation_options' not in item.config

    def test_choice_field_is_untouched_even_when_linked(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_reporting_settings
        item = _linked_number_field()
        item.item_type = 'single_choice'
        item.type = 'single_choice'
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            _apply_indicator_reporting_settings(item, ImmutableMultiDict({'allowed_disaggregation_options': 'sex'}))
            bank_cls.query.get.assert_not_called()
        assert 'allowed_disaggregation_options' not in item.config

    def test_default_value_is_not_this_functions_job(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_reporting_settings
        item = _linked_number_field()
        item.config = {'default_value': '5'}
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = _fake_bank('number', unit='CHF')
            _apply_indicator_reporting_settings(item, ImmutableMultiDict({'default_value': '9'}))
        assert item.config['default_value'] == '5'


class TestApplyDefaultValue:
    """Default value belongs to the data type, whether or not a standard indicator is linked."""

    def _apply(self, item, form):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_default_value
        _apply_default_value(item, ImmutableMultiDict(form))
        return item.config

    @pytest.mark.parametrize('data_type', ['number', 'percentage'])
    @pytest.mark.parametrize('linked', [True, False])
    def test_saves_a_literal_with_or_without_a_link(self, data_type, linked):
        item = _linked_number_field(77 if linked else None)
        item.item_type = data_type
        item.type = data_type

        cfg = self._apply(item, {'default_value': ' 12 '})

        assert cfg['default_value'] == '12'

    def test_saves_a_template_variable(self):
        cfg = self._apply(_linked_number_field(None), {'default_value': '[people_total]'})
        assert cfg['default_value'] == '[people_total]'

    def test_empty_value_clears_it(self):
        item = _linked_number_field(None)
        item.config = {'default_value': '5'}
        assert self._apply(item, {'default_value': ''})['default_value'] is None

    def test_missing_key_keeps_the_stored_value(self):
        item = _linked_number_field(None)
        item.config = {'default_value': '5'}
        assert self._apply(item, {})['default_value'] == '5'

    @pytest.mark.parametrize('data_type', ['text', 'textarea', 'yesno', 'date', 'single_choice'])
    def test_other_types_ignore_a_posted_value(self, data_type):
        item = _linked_number_field(None)
        item.item_type = data_type
        item.type = data_type

        cfg = self._apply(item, {'default_value': '9'})

        assert 'default_value' not in cfg

    def test_changing_to_a_type_without_defaults_drops_the_stored_one(self):
        item = _linked_number_field(None)
        item.item_type = 'text'
        item.type = 'text'
        item.config = {'default_value': '5'}

        assert self._apply(item, {})['default_value'] is None

    def test_linking_or_unlinking_does_not_change_the_default(self):
        item = _linked_number_field(77)
        item.config = {'default_value': '5'}
        item.indicator_bank_id = None

        assert self._apply(item, {})['default_value'] == '5'


class TestUseBankLabelWhenEmpty:
    def test_fills_empty_label_from_bank(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _use_bank_label_when_empty
        item = _linked_number_field()
        item.label = '  '
        bank = _fake_bank('number')
        bank.name = 'People reached'
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = bank
            _use_bank_label_when_empty(item)
        assert item.label == 'People reached'

    def test_keeps_existing_label(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _use_bank_label_when_empty
        item = _linked_number_field()
        item.label = 'Our label'
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            _use_bank_label_when_empty(item)
            bank_cls.query.get.assert_not_called()
        assert item.label == 'Our label'


class TestApplyIndicatorTextBinding:
    def test_binds_label_and_clears_custom_translations(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_text_binding
        item = _linked_number_field()
        item.label = 'Custom'
        item.label_translations = {'fr': 'Perso'}
        bank = _fake_bank('number')
        bank.name = 'People reached'
        bank.definition = 'Reached by NS programmes.'
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = bank
            _apply_indicator_text_binding(item, ImmutableMultiDict({
                'use_indicator_name': 'true',
                'use_indicator_definition': 'true',
            }))
        assert item.config['use_indicator_name'] is True
        assert item.config['use_indicator_definition'] is True
        assert item.label == 'People reached'
        assert item.definition == 'Reached by NS programmes.'
        assert item.label_translations is None
        assert item.definition_translations is None

    def test_custom_text_clears_the_binding(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_text_binding
        item = _linked_number_field()
        item.config = {'use_indicator_name': True}
        item.label = 'Custom heading'
        _apply_indicator_text_binding(item, ImmutableMultiDict({
            'use_indicator_name': 'false',
            'use_indicator_definition': 'false',
        }))
        assert item.config['use_indicator_name'] is False
        assert item.label == 'Custom heading'

    def test_unlinking_clears_the_binding(self):
        from app.routes.admin.form_builder.helpers.item_updaters import _apply_indicator_text_binding
        item = _make_question()
        item.indicator_bank_id = None
        item.config = {'use_indicator_name': True, 'use_indicator_definition': True}
        _apply_indicator_text_binding(item, ImmutableMultiDict({}))
        assert item.config['use_indicator_name'] is False
        assert item.config['use_indicator_definition'] is False


def _reporting_field(data_type, **config):
    item = _linked_number_field()
    item.item_type = data_type
    item.type = data_type
    item.config = {
        'allowed_disaggregation_options': ['total', 'sex', 'age', 'sex_age'],
        'age_groups_config': '0-4,5+',
        'indirect_reach': True,
        **config,
    }
    return item


class TestEnforceIndicatorReportingRules:
    """Sex/age modes and indirect reach are head-counts: number + People/Staff/Volunteers."""

    def _enforce(self, item, bank_type, unit):
        from app.routes.admin.form_builder.helpers.item_updaters import _enforce_indicator_reporting_rules
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            bank_cls.query.get.return_value = _fake_bank(bank_type, unit=unit)
            _enforce_indicator_reporting_rules(item)
        return item.config

    @pytest.mark.parametrize('data_type', ['percentage', 'yesno', 'text', 'date'])
    def test_non_number_indicators_save_total_only_even_in_a_people_unit(self, data_type):
        cfg = self._enforce(_reporting_field(data_type), data_type, 'People')

        assert cfg['allowed_disaggregation_options'] == ['total']
        assert cfg['age_groups_config'] is None
        assert cfg['indirect_reach'] is False

    @pytest.mark.parametrize('unit', ['CHF', 'Households', 'Hours'])
    def test_a_number_in_another_unit_saves_total_only(self, unit):
        cfg = self._enforce(_reporting_field('number'), 'number', unit)

        assert cfg['allowed_disaggregation_options'] == ['total']
        assert cfg['age_groups_config'] is None
        assert cfg['indirect_reach'] is False

    def test_people_keeps_every_mode_age_groups_and_indirect_reach(self):
        cfg = self._enforce(_reporting_field('number'), 'number', 'People')

        assert cfg['allowed_disaggregation_options'] == ['total', 'sex', 'age', 'sex_age']
        assert cfg['age_groups_config'] == '0-4,5+'
        assert cfg['indirect_reach'] is True

    @pytest.mark.parametrize('unit', ['Staff', 'Volunteers'])
    def test_staff_and_volunteers_keep_modes_and_indirect_reach_but_not_age_groups(self, unit):
        cfg = self._enforce(_reporting_field('number'), 'number', unit)

        assert cfg['allowed_disaggregation_options'] == ['total', 'sex', 'age', 'sex_age']
        assert cfg['age_groups_config'] is None
        assert cfg['indirect_reach'] is True

    def test_an_unlinked_field_is_not_touched(self):
        item = _reporting_field('number')
        item.indicator_bank_id = None
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            from app.routes.admin.form_builder.helpers.item_updaters import _enforce_indicator_reporting_rules
            _enforce_indicator_reporting_rules(item)
            bank_cls.query.get.assert_not_called()

        assert item.config['indirect_reach'] is True
        assert item.config['allowed_disaggregation_options'] == ['total', 'sex', 'age', 'sex_age']

    def test_a_linked_choice_field_is_not_touched(self):
        item = _reporting_field('single_choice')
        with patch(f'{_BASE}.IndicatorBank') as bank_cls:
            from app.routes.admin.form_builder.helpers.item_updaters import _enforce_indicator_reporting_rules
            _enforce_indicator_reporting_rules(item)
            bank_cls.query.get.assert_not_called()

        assert item.config['indirect_reach'] is True


def _patched_answer_models(saved, payloads):
    """FormData / RepeatGroupData stand-ins with ``saved`` rows and the given disagg payloads."""
    def _model():
        model = MagicMock()
        model.query.filter.return_value.count.return_value = saved
        model.query.with_entities.return_value.filter.return_value.limit.return_value.all.return_value = [
            (payload,) for payload in payloads
        ]
        return model
    return _model(), _model()


class TestWidgetSwitchNotice:
    """Linking or unlinking a saved field changes its entry widget; say what happens to answers."""

    def _item(self, bank_id):
        item = _linked_number_field(bank_id)
        item.id = 321
        return item

    def _notice(self, item, previous, saved, payloads):
        from app.routes.admin.form_builder.helpers.item_updaters import widget_switch_notice
        form_data, repeat_data = _patched_answer_models(saved, payloads)
        with patch('app.models.forms.FormData', form_data), \
             patch('app.models.forms.RepeatGroupData', repeat_data):
            return widget_switch_notice(item, previous)

    def test_no_notice_when_the_widget_did_not_change(self):
        assert self._notice(self._item(77), 'indicator', 5, []) is None

    def test_no_notice_for_an_item_without_saved_answers(self):
        assert self._notice(self._item(None), 'indicator', 0, []) is None

    def test_unlinking_reports_the_breakdowns_that_will_be_replaced_by_the_total(self):
        breakdown = {'mode': 'sex', 'values': {'male': 1, 'female': 2}}
        total_only = {'mode': 'total', 'values': {'total': 3}}

        message = self._notice(self._item(None), 'indicator', 3, [breakdown, total_only])

        assert 'single value' in message
        # Counted once per model (FormData and RepeatGroupData stand-ins share the payloads).
        assert '2 of them have a sex/age breakdown' in message
        assert 'replaced by the total' in message

    def test_unlinking_without_breakdowns_only_mentions_the_single_value(self):
        message = self._notice(
            self._item(None), 'indicator', 3, [{'mode': 'total', 'values': {'total': 3}}]
        )

        assert 'single value' in message
        assert 'breakdown' not in message

    def test_linking_says_answers_are_kept_as_totals(self):
        message = self._notice(self._item(77), 'question', 4, [])

        assert 'kept' in message
        assert 'totals' in message

    def test_structural_widgets_never_produce_a_notice(self):
        item = _make_matrix()
        item.id = 9

        assert self._notice(item, 'matrix', 5, []) is None
