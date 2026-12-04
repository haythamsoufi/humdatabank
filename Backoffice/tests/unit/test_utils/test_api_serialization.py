"""
Unit tests for api_serialization utilities.

Covers: format_country_info, format_country_info_minimal, format_form_item_info,
format_indicator_details, serialize_assigned_data_item, serialize_public_data_item,
serialize_dynamic_data_item, serialize_repeat_data_item, serialize_dynamic_section_context,
resolve_dynamic_repeat_instance_id,
format_dim_template, format_dim_period, format_dim_submission_assigned,
format_assignment_statuses,
format_dim_submission_public, format_fact_form_value_row, format_bridge_disagg_rows,
build_bridge_disagg_from_flat_rows, build_star_schema_tables.
"""
import pytest
from datetime import datetime
from unittest.mock import MagicMock, patch, PropertyMock

from app.utils.api.api_serialization import (
    format_country_info,
    format_country_info_minimal,
    format_national_society_info,
    format_form_item_info,
    format_indicator_details,
    serialize_assigned_data_item,
    serialize_public_data_item,
    serialize_dynamic_data_item,
    serialize_repeat_data_item,
    serialize_dynamic_section_context,
    resolve_dynamic_repeat_instance_id,
    format_dim_template,
    format_dim_period,
    format_dim_submission_assigned,
    format_assignment_statuses,
    format_dim_submission_public,
    format_fact_form_value_row,
    format_bridge_disagg_rows,
    build_bridge_disagg_from_flat_rows,
    build_star_schema_tables,
    enrich_matrix_cells,
    format_matrix_disagg_as_long_rows,
    _wrap_disagg_dict,
    _resolve_matrix_cell,
    prune_stale_matrix_cell_keys,
    _build_matrix_long_rows_from_values,
    _lookup_matrix_column_label,
    resolve_matrix_join_metadata,
    resolve_assignment_year_placeholders,
    form_items_need_assignment_year_resolution,
    filter_calculated_totals,
    strip_calculated_totals_from_fact_rows,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_country(name='Test Country', iso3='TST', iso2='TS', region='Europe',
                  status='active', preferred_language='en',
                  currency_code='USD', name_translations=None):
    c = MagicMock()
    c.id = 1
    c.name = name
    c.iso3 = iso3
    c.iso2 = iso2
    c.region = region
    c.status = status
    c.preferred_language = preferred_language
    c.currency_code = currency_code
    c.name_translations = name_translations or {}
    c.primary_national_society = None
    return c


def _make_form_item(is_indicator=False, is_question=False, is_document_field=False):
    fi = MagicMock()
    fi.id = 10
    fi.stable_key = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
    fi.version_id = 4
    fi.archived = False
    fi.item_type = 'indicator' if is_indicator else ('question' if is_question else 'document')
    fi.label = 'Test Item'
    fi.order = 1
    fi.display_order = 1
    fi.is_required = True
    fi.layout_column_width = 6
    fi.layout_break_after = False
    fi.is_indicator = is_indicator
    fi.is_question = is_question
    fi.is_document_field = is_document_field
    fi.indicator_bank = None
    fi.unit = None
    fi.is_sub_item = False
    fi.allowed_disaggregation_options = []
    fi.validation_condition = None
    fi.validation_message = None
    fi.allow_data_not_available = False
    fi.allow_not_applicable = False
    fi.allow_disability_questions = False
    fi.type = 'text'
    fi.definition = 'A test definition'
    fi.options = []
    fi.lookup_list_id = None
    fi.list_display_column = None
    fi.list_filters_json = None
    fi.description = 'A document description'
    return fi


# ---------------------------------------------------------------------------
# format_country_info
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatCountryInfo:
    def test_none_returns_none(self, app):
        with app.test_request_context():
            result = format_country_info(None)
            assert result is None

    def test_basic_country_fields(self, app):
        with app.test_request_context():
            country = _make_country()
            result = format_country_info(country)
            assert result['id'] == 1
            assert result['name'] == 'Test Country'
            assert result['iso3'] == 'TST'
            assert result['iso2'] == 'TS'
            assert result['region'] == 'Europe'

    def test_country_without_national_society(self, app):
        with app.test_request_context():
            country = _make_country()
            country.primary_national_society = None
            result = format_country_info(country)
            assert result['national_society_name'] is None

    def test_country_with_national_society(self, app):
        with app.test_request_context():
            country = _make_country()
            ns = MagicMock()
            ns.name = 'Test NS'
            ns.name_translations = {}
            country.primary_national_society = ns
            result = format_country_info(country)
            assert result['national_society_name'] == 'Test NS'

    def test_primary_ns_exception_handled(self, app):
        with app.test_request_context():
            country = _make_country()
            type(country).primary_national_society = PropertyMock(
                side_effect=Exception('DB error')
            )
            result = format_country_info(country)
            # Should not raise; ns defaults to None
            assert result['national_society_name'] is None

    def test_name_translations_included_for_configured_languages(self, app):
        with app.test_request_context():
            app.config['TRANSLATABLE_LANGUAGES'] = ['fr', 'ar']
            country = _make_country(name_translations={'fr': 'Pays Test', 'ar': 'دولة'})
            result = format_country_info(country)
            assert result['multilingual_names']['fr'] == 'Pays Test'
            assert result['multilingual_names']['ar'] == 'دولة'

    def test_multilingual_names_uses_supported_languages_fallback(self, app):
        with app.test_request_context():
            app.config['TRANSLATABLE_LANGUAGES'] = None
            app.config['SUPPORTED_LANGUAGES'] = ['es']
            country = _make_country(name_translations={'es': 'País de prueba'})
            result = format_country_info(country)
            assert 'es' in result['multilingual_names']

    def test_name_translations_not_dict_uses_empty(self, app):
        with app.test_request_context():
            app.config['TRANSLATABLE_LANGUAGES'] = ['fr']
            country = _make_country()
            country.name_translations = 'not-a-dict'
            result = format_country_info(country)
            assert result['multilingual_names']['fr'] is None

    def test_english_excluded_from_multilingual_names(self, app):
        with app.test_request_context():
            app.config['TRANSLATABLE_LANGUAGES'] = ['en', 'fr']
            country = _make_country(name_translations={'en': 'English', 'fr': 'Français'})
            result = format_country_info(country)
            assert 'en' not in result['multilingual_names']
            assert 'fr' in result['multilingual_names']


# ---------------------------------------------------------------------------
# format_country_info_minimal
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatCountryInfoMinimal:
    def test_none_returns_none(self):
        assert format_country_info_minimal(None) is None

    def test_returns_only_minimal_fields(self):
        country = _make_country()
        result = format_country_info_minimal(country)
        assert result == {
            'id': 1,
            'name': 'Test Country',
            'iso3': 'TST',
            'iso2': 'TS',
            'region': 'Europe',
            'secretariat_regional_office_id': country.secretariat_regional_office_id,
        }

    def test_no_national_society_or_translations_in_result(self):
        country = _make_country()
        result = format_country_info_minimal(country)
        assert 'national_society_name' not in result
        assert 'multilingual_names' not in result


# ---------------------------------------------------------------------------
# format_national_society_info
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatNationalSocietyInfo:
    def test_none_returns_none(self, app):
        with app.test_request_context():
            assert format_national_society_info(None) is None

    def test_includes_part_of_list(self, app):
        with app.test_request_context():
            ns = MagicMock()
            ns.id = 7
            ns.name = 'Test NS'
            ns.code = 'TNS'
            ns.description = None
            ns.country_id = 1
            ns.is_active = True
            ns.name_translations = {}
            ns.part_of = ['UP', 'GRBMP']
            ns.country = _make_country()
            result = format_national_society_info(ns)
            assert result['part_of'] == ['UP', 'GRBMP']

    def test_part_of_defaults_to_empty_list(self, app):
        with app.test_request_context():
            ns = MagicMock()
            ns.id = 7
            ns.name = 'Test NS'
            ns.code = 'TNS'
            ns.description = None
            ns.country_id = 1
            ns.is_active = True
            ns.name_translations = {}
            ns.part_of = None
            ns.country = _make_country()
            result = format_national_society_info(ns)
            assert result['part_of'] == []


# ---------------------------------------------------------------------------
# format_form_item_info
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatFormItemInfo:
    def test_none_returns_none(self):
        result = format_form_item_info(None)
        assert result is None

    def test_basic_form_item_no_section_template(self):
        fi = _make_form_item()
        result = format_form_item_info(fi)
        assert result['id'] == 10
        assert result['stable_key'] == fi.stable_key
        assert result['version_id'] == 4
        assert result['archived'] is False
        assert result['label'] == 'Test Item'
        assert result['section'] is None
        assert result['template'] is None
        assert result['assignment'] is None

    def test_with_section(self):
        fi = _make_form_item()
        section = MagicMock()
        section.id = 5; section.name = 'Section A'; section.order = 1; section.section_type = 'standard'
        result = format_form_item_info(fi, section=section)
        assert result['section']['id'] == 5
        assert result['section']['name'] == 'Section A'

    def test_with_template(self):
        fi = _make_form_item()
        template = MagicMock()
        template.id = 99; template.name = 'My Template'; template.description = 'Desc'
        result = format_form_item_info(fi, template=template)
        assert result['template']['id'] == 99
        assert result['template']['name'] == 'My Template'

    def test_with_assignment(self):
        fi = _make_form_item()
        assignment = MagicMock()
        assignment.id = 77
        assignment.period_name = '2024'
        assignment.assigned_at = datetime(2024, 1, 1)
        result = format_form_item_info(fi, assignment=assignment)
        assert result['assignment']['id'] == 77
        assert result['assignment']['period_name'] == '2024'
        assert result['assignment']['assigned_at'] == '2024-01-01T00:00:00'

    def test_with_assignment_no_assigned_at(self):
        fi = _make_form_item()
        assignment = MagicMock()
        assignment.id = 77
        assignment.period_name = '2024'
        assignment.assigned_at = None
        result = format_form_item_info(fi, assignment=assignment)
        assert result['assignment']['assigned_at'] is None

    def test_with_public_assignment(self):
        fi = _make_form_item()
        pub_assignment = MagicMock()
        pub_assignment.id = 55
        pub_assignment.period_name = 'Q1'
        pub_assignment.created_at = datetime(2024, 3, 1)
        result = format_form_item_info(fi, public_assignment=pub_assignment)
        assert result['assignment']['id'] == 55
        assert result['assignment']['created_at'] == '2024-03-01T00:00:00'

    def test_with_public_assignment_no_created_at(self):
        fi = _make_form_item()
        pub_assignment = MagicMock()
        pub_assignment.id = 55
        pub_assignment.period_name = 'Q1'
        pub_assignment.created_at = None
        result = format_form_item_info(fi, public_assignment=pub_assignment)
        assert result['assignment']['created_at'] is None

    def test_indicator_type_adds_bank_details(self):
        fi = _make_form_item(is_indicator=True)
        bank = MagicMock()
        bank.id = 1; bank.type = 'numeric'; bank.unit = 'people'
        bank.definition = 'def'; bank.sector = 'Health'; bank.sub_sector = 'Nutrition'
        bank.emergency = False; bank.related_programs_list = []; bank.archived = False
        fi.indicator_bank = bank

        with patch('app.utils.api.api_serialization.get_localized_indicator_name', return_value='Bank Name'):
            result = format_form_item_info(fi)
        assert 'bank_details' in result
        assert result['bank_details']['type'] == 'numeric'

    def test_indicator_type_without_bank(self):
        fi = _make_form_item(is_indicator=True)
        fi.indicator_bank = None
        with patch('app.utils.api.api_serialization.get_localized_indicator_name', return_value=None):
            result = format_form_item_info(fi)
        assert result['bank_details'] is None

    def test_question_type_adds_question_fields(self):
        fi = _make_form_item(is_question=True)
        result = format_form_item_info(fi)
        assert 'question_type' in result
        assert result['question_type'] == fi.type
        assert 'definition' in result
        assert 'options' in result

    def test_document_field_type_adds_description(self):
        fi = _make_form_item(is_document_field=True)
        result = format_form_item_info(fi)
        assert 'description' in result
        assert result['description'] == 'A document description'


# ---------------------------------------------------------------------------
# format_indicator_details
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatIndicatorDetails:
    def test_none_form_item_returns_none(self):
        assert format_indicator_details(None) is None

    def test_non_indicator_returns_none(self):
        fi = _make_form_item(is_indicator=False)
        fi.is_indicator = False
        assert format_indicator_details(fi) is None

    def test_indicator_with_bank(self):
        fi = _make_form_item(is_indicator=True)
        bank = MagicMock()
        bank.id = 5; bank.type = 'percentage'; bank.unit = '%'
        bank.definition = 'A %'; bank.sector = 'Health'
        bank.sub_sector = 'WASH'; bank.emergency = True
        bank.related_programs_list = ['PROG1']; bank.archived = False
        fi.indicator_bank = bank

        with patch('app.utils.api.api_serialization.get_localized_indicator_name', return_value='Indicator Name'):
            result = format_indicator_details(fi)
        assert result is not None
        assert result['id'] == 10
        assert result['label'] == 'Test Item'
        assert result['bank_details']['type'] == 'percentage'
        assert result['bank_details']['sector'] == 'Health'

    def test_indicator_without_bank(self):
        fi = _make_form_item(is_indicator=True)
        fi.indicator_bank = None
        with patch('app.utils.api.api_serialization.get_localized_indicator_name', return_value=None):
            result = format_indicator_details(fi)
        assert result['bank_details']['id'] is None
        assert result['bank_details']['name'] is None


# ---------------------------------------------------------------------------
# serialize_assigned_data_item
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestSerializeAssignedDataItem:
    def _make_item(self, value=100, data_not_avail=None, not_applic=None):
        item = MagicMock()
        item.id = 1
        item.form_item_id = 10
        item.data_not_available = data_not_avail
        item.not_applicable = not_applic
        item.value = value
        item.submitted_at = datetime(2024, 3, 15)
        item.form_item = None
        item.disagg_data = None
        item.imputed_value = None
        item.prefilled_value = None
        item.prefilled_disagg_data = None
        item.imputed_disagg_data = None

        status = MagicMock()
        status.id = 50
        af = MagicMock()
        af.period_name = '2024'
        af.template_id = 5
        af.template = MagicMock()
        af.template.name = 'Main Template'
        status.assigned_form = af
        status.country = None
        item.assignment_entity_status = status
        return item

    def test_basic_serialization(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                result = serialize_assigned_data_item(item)
        assert result['id'] == 1
        assert result['submission_type'] == 'assigned'
        assert result['value'] == 100
        assert result['data_status'] == 'available'

    def test_percentage_form_item_returns_decimal(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item(value='25')
                form_item = MagicMock()
                form_item.type = 'percentage'
                form_item.field_type_for_js = 'percentage'
                form_item.indicator_bank = None
                item.form_item = form_item
                result = serialize_assigned_data_item(item)
        assert result['value'] == 0.25
        assert result['num_value'] == 0.25

    def test_data_not_available_sets_status(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item(data_not_avail=True)
                result = serialize_assigned_data_item(item)
        assert result['data_status'] == 'data_not_available'
        assert result['value'] is None

    def test_not_applicable_sets_status(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item(not_applic=True)
                result = serialize_assigned_data_item(item)
        assert result['data_status'] == 'not_applicable'
        assert result['value'] is None

    def test_submitted_at_isoformat(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                result = serialize_assigned_data_item(item)
        assert result['submitted_at'] == '2024-03-15T00:00:00'

    def test_submitted_at_none(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.submitted_at = None
                result = serialize_assigned_data_item(item)
        assert result['submitted_at'] is None

    def test_minimal_country_info_used_when_flag_set(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info_minimal', return_value={'id': 1}) as mock_min, \
                 patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 1, 'name': 'full'}):
                item = self._make_item()
                result = serialize_assigned_data_item(item, minimal_country_info=True)
                mock_min.assert_called_once()

    def test_include_full_info_adds_form_item_info(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None), \
                 patch('app.utils.api.api_serialization.format_form_item_info', return_value={'field': 'data'}):
                item = self._make_item()
                form_item = MagicMock()
                form_item.form_section = MagicMock()
                item.form_item = form_item
                result = serialize_assigned_data_item(item, include_full_info=True)
        assert result['form_item_info'] == {'field': 'data'}

    def test_standard_disagg_sex(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = {'mode': 'sex', 'values': {'male': 10, 'female': 20}}
                result = serialize_assigned_data_item(item)
        assert result['disaggregation_data'] is not None
        assert result['disaggregation_data']['mode'] == 'sex'
        assert result['disaggregation_data']['values'] == {
            'total_direct': 30,
            'total_indirect': 0,
            'total': 30,
            'male': 10,
            'female': 20,
        }

    def test_none_disagg_data_returns_none(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = None
                result = serialize_assigned_data_item(item)
        assert result['disaggregation_data'] is None

    def test_non_dict_disagg_returns_none(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = 'not-a-dict'
                result = serialize_assigned_data_item(item)
        assert result['disaggregation_data'] is None

    def test_bad_values_type_uses_empty_dict(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = {'mode': 'sex', 'values': 'bad-values'}
                result = serialize_assigned_data_item(item)
        assert result['disaggregation_data']['values'] == {}

    def test_matrix_flat_format_normalised(self, app):
        """Flat matrix disagg_data (no 'values' key) is wrapped as mode='matrix'."""
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = {'_table': 'ns', '10_SP2': 4107000, '11_SP2': 3000000}
                result = serialize_assigned_data_item(item)
        d = result['disaggregation_data']
        assert d is not None
        assert d['mode'] == 'matrix'
        assert d['values'] == {'10_SP2': 4107000, '11_SP2': 3000000}
        assert '_table' not in d['values']

    def test_disability_merged_disagg(self, app):
        """Disability questions merged into values dict are preserved."""
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = {
                    'mode': 'total',
                    'values': {'total': 100, 'disability': {'disaggregated_by_disability': True}},
                }
                result = serialize_assigned_data_item(item)
        d = result['disaggregation_data']
        assert d['mode'] == 'total'
        assert d['values']['total'] == 100
        assert d['values']['disability'] == {'disaggregated_by_disability': True}

    def test_no_assigned_form_template_name_is_none(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.assignment_entity_status.assigned_form = None
                result = serialize_assigned_data_item(item)
        assert result['template_name'] is None

    def test_imputed_value_included(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.imputed_value = 99
                result = serialize_assigned_data_item(item)
        assert result['imputed_value'] == 99


# ---------------------------------------------------------------------------
# serialize_public_data_item
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestSerializePublicDataItem:
    def _make_item(self, value='answer', data_not_avail=None, not_applic=None):
        item = MagicMock()
        item.id = 2
        item.form_item_id = 20
        item.data_not_available = data_not_avail
        item.not_applicable = not_applic
        item.value = value
        item.form_item = None
        item.disagg_data = None
        item.imputed_value = None
        item.prefilled_value = None
        item.prefilled_disagg_data = None
        item.imputed_disagg_data = None

        submission = MagicMock()
        submission.id = 200
        submission.submitted_at = datetime(2024, 6, 1)
        submission.country = None

        assignment = MagicMock()
        assignment.id = 50
        assignment.period_name = 'Q2 2024'
        assignment.template_id = 5
        assignment.template = MagicMock()
        assignment.template.name = 'Public Template'
        submission.assigned_form = assignment
        item.public_submission = submission
        return item

    def test_basic_serialization(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                result = serialize_public_data_item(item)
        assert result['submission_type'] == 'public'
        assert result['id'] == 2
        assert result['data_status'] == 'available'

    def test_data_not_available_status(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item(data_not_avail=True)
                result = serialize_public_data_item(item)
        assert result['data_status'] == 'data_not_available'

    def test_not_applicable_status(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item(not_applic=True)
                result = serialize_public_data_item(item)
        assert result['data_status'] == 'not_applicable'

    def test_submitted_at_from_submission(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                result = serialize_public_data_item(item)
        assert result['submitted_at'] == '2024-06-01T00:00:00'

    def test_submission_none(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.public_submission = None
                result = serialize_public_data_item(item)
        assert result['submission_id'] is None
        assert result['submitted_at'] is None

    def test_template_name_from_assignment(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                result = serialize_public_data_item(item)
        assert result['template_name'] == 'Public Template'

    def test_include_disagg(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None):
                item = self._make_item()
                item.disagg_data = {'mode': 'age', 'values': {'0-18': 3}}
                result = serialize_public_data_item(item)
        assert result['disaggregation_data']['mode'] == 'age'

    def test_minimal_country_info(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info_minimal', return_value={'id': 2}) as mock_min, \
                 patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 2, 'name': 'full'}):
                item = self._make_item()
                serialize_public_data_item(item, minimal_country_info=True)
                mock_min.assert_called_once()

    def test_include_full_info(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None), \
                 patch('app.utils.api.api_serialization.format_form_item_info', return_value={'fi': 'data'}):
                item = self._make_item()
                fi = MagicMock()
                fi.form_section = MagicMock()
                item.form_item = fi
                result = serialize_public_data_item(item, include_full_info=True)
        assert result['form_item_info'] == {'fi': 'data'}


# ---------------------------------------------------------------------------
# serialize_dynamic_data_item / serialize_repeat_data_item
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestSerializeDynamicDataItem:
    def _make_dynamic_item(self, *, repeat_instance_number=None):
        item = MagicMock()
        item.id = 10
        item.section_id = 55
        item.indicator_bank_id = 619
        item.custom_label = None
        item.repeat_instance_number = repeat_instance_number
        item.value = '42'
        item.data_not_available = False
        item.not_applicable = False
        item.submitted_at = datetime(2024, 6, 1, 12, 0, 0)
        item.prefilled_value = None
        item.imputed_value = None
        item.prefilled_disagg_data = None
        item.imputed_disagg_data = None
        item.disagg_data = None
        item.indicator_bank = None

        aes = MagicMock()
        aes.id = 88
        aes.assigned_form_id = 42
        aes.entity_type = 'country'
        aes.entity_id = 7
        af = MagicMock()
        af.template_id = 33
        af.period_name = '2024'
        aes.assigned_form = af
        item.assignment_entity_status = aes
        item.public_submission = None

        section = MagicMock()
        section.id = 55
        section.stable_key = 'section-uuid'
        section.parent_section_id = 44 if repeat_instance_number is not None else None
        item.section = section
        return item

    def test_section_level_dynamic_fields(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 7}), \
                 patch('app.utils.api.api_serialization._country_for_aes', return_value=MagicMock(iso2='AF', iso3='AFG')):
                result = serialize_dynamic_data_item(self._make_dynamic_item())
        assert result['field_type'] == 'dynamic'
        assert result['form_item_id'] is None
        assert result['section_stable_key'] == 'section-uuid'
        assert result['repeat_instance_number'] is None
        assert result['repeat_instance_id'] is None
        assert result['iso2'] == 'AF'
        assert result['assigned_form_id'] == 42

    def test_percentage_indicator_returns_decimal(self, app):
        item = self._make_dynamic_item()
        item.value = '25'
        bank = MagicMock()
        bank.type = 'percentage'
        item.indicator_bank = bank
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 7}), \
                 patch('app.utils.api.api_serialization._country_for_aes', return_value=MagicMock(iso2='AF', iso3='AFG')):
                result = serialize_dynamic_data_item(item)
        assert result['value'] == 0.25
        assert result['num_value'] == 0.25

    def test_repeat_scoped_dynamic_fields(self, app):
        item = self._make_dynamic_item(repeat_instance_number=2)
        dynamic_context = {
            'section_by_id': {55: item.section},
            'repeat_instance_id_by_key': {
                ('assigned', 88, 44, 2): 901,
            },
        }
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 7}), \
                 patch('app.utils.api.api_serialization._country_for_aes', return_value=MagicMock(iso2='AF', iso3='AFG')):
                result = serialize_dynamic_data_item(item, dynamic_context=dynamic_context)
        assert result['field_type'] == 'repeat_dynamic'
        assert result['repeat_instance_number'] == 2
        assert result['repeat_instance_id'] == 901


@pytest.mark.unit
class TestSerializeRepeatDataItem:
    def test_repeat_static_fields(self, app):
        item = MagicMock()
        item.id = 20
        item.form_item_id = 1403
        item.repeat_instance_id = 901
        item.value = 'yes'
        item.data_not_available = False
        item.not_applicable = False
        item.submitted_at = datetime(2024, 6, 1, 12, 0, 0)
        item.prefilled_value = None
        item.imputed_value = None
        item.prefilled_disagg_data = None
        item.imputed_disagg_data = None
        item.disagg_data = None

        fi = MagicMock()
        fi.stable_key = 'item-uuid'
        fi.type = 'yesno'
        fi.field_type_for_js = 'yesno'
        fi.indicator_bank = None
        item.form_item = fi

        instance = MagicMock()
        instance.section_id = 44
        instance.instance_number = 2
        instance.instance_label = 'Emergency 2'
        section = MagicMock()
        section.stable_key = 'repeat-section-uuid'
        instance.section = section
        aes = MagicMock()
        aes.id = 88
        aes.assigned_form_id = 42
        aes.entity_type = 'country'
        aes.entity_id = 7
        af = MagicMock()
        af.template_id = 33
        af.period_name = '2024'
        aes.assigned_form = af
        instance.assignment_entity_status = aes
        instance.public_submission = None
        item.repeat_instance = instance

        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value={'id': 7}), \
                 patch('app.utils.api.api_serialization._country_for_aes', return_value=MagicMock(iso2='AF', iso3='AFG')):
                result = serialize_repeat_data_item(item)
        assert result['field_type'] == 'repeat_static'
        assert result['section_stable_key'] == 'repeat-section-uuid'
        assert result['form_item_stable_key'] == 'item-uuid'
        assert result['instance_number'] == 2
        assert result['assigned_form_id'] == 42


@pytest.mark.unit
class TestSerializeDynamicSectionContext:
    def test_assigned_context(self):
        ctx = MagicMock()
        ctx.id = 1
        ctx.assignment_entity_status_id = 88
        ctx.public_submission_id = None
        ctx.section_id = 55
        ctx.provider_id = 'emergency_operations'
        ctx.slot = 2
        ctx.context_key = 'MDRBD018'
        ctx.label_snapshot = 'Bangladesh Floods'
        ctx.status = 'active'
        ctx.resolved_at = datetime(2024, 6, 1, 10, 0, 0)
        aes = MagicMock()
        aes.assigned_form_id = 42
        ctx.assignment_entity_status = aes
        result = serialize_dynamic_section_context(ctx)
        assert result['submission_type'] == 'assigned'
        assert result['submission_id'] == 88
        assert result['assigned_form_id'] == 42
        assert result['context_key'] == 'MDRBD018'
        assert result['slot'] == 2


@pytest.mark.unit
class TestSerializeAssignedFieldType:
    def test_static_field_type(self, app):
        with app.test_request_context():
            with patch('app.utils.api.api_serialization.format_country_info', return_value=None), \
                 patch('app.utils.api.api_serialization._country_for_aes', return_value=None):
                item = MagicMock()
                item.id = 1
                item.form_item_id = 10
                item.value = '1'
                item.data_not_available = False
                item.not_applicable = False
                item.submitted_at = None
                item.prefilled_value = None
                item.imputed_value = None
                item.prefilled_disagg_data = None
                item.imputed_disagg_data = None
                item.disagg_data = None
                item.form_item = None
                status = MagicMock()
                status.id = 5
                status.assigned_form = None
                item.assignment_entity_status = status
                result = serialize_assigned_data_item(item, include_full_info=False)
        assert result['field_type'] == 'static'


# ---------------------------------------------------------------------------
# format_dim_template
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatDimTemplate:
    def test_none_returns_none(self):
        assert format_dim_template(None) is None

    def test_with_published_version(self):
        template = MagicMock()
        template.id = 1; template.name = 'T1'
        template.published_version_id = 12
        template.published_version = MagicMock()
        template.published_version.description = 'Published desc'
        result = format_dim_template(template)
        assert result['id'] == 1
        assert result['name'] == 'T1'
        assert result['description'] == 'Published desc'
        assert result['published_version_id'] == 12

    def test_without_published_version_uses_first_version(self):
        template = MagicMock()
        template.id = 2; template.name = 'T2'
        template.published_version = None
        first_ver = MagicMock()
        first_ver.description = 'First version desc'
        template.versions.order_by.return_value.first.return_value = first_ver
        result = format_dim_template(template)
        assert result['description'] == 'First version desc'

    def test_without_published_version_and_no_versions(self):
        template = MagicMock()
        template.id = 3; template.name = 'T3'
        template.published_version = None
        template.versions.order_by.return_value.first.return_value = None
        result = format_dim_template(template)
        assert result['description'] is None


# ---------------------------------------------------------------------------
# format_dim_period
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatDimPeriod:
    def test_none_returns_none(self):
        assert format_dim_period(None) is None

    def test_with_period_start_and_end(self):
        af = MagicMock()
        af.period_name = '2024'
        af.period_id = 10
        af.period_start = datetime(2024, 1, 1)
        af.period_end = datetime(2024, 12, 31)
        af.template_id = 5
        result = format_dim_period(af)
        assert result['period_name'] == '2024'
        assert result['period_start'] == '2024-01-01T00:00:00'
        assert result['period_end'] == '2024-12-31T00:00:00'
        assert result['template_id'] == 5

    def test_without_period_start_and_end(self):
        af = MagicMock()
        af.period_name = 'Q1'
        af.period_id = None
        af.period_start = None
        af.period_end = None
        af.template_id = 1
        result = format_dim_period(af)
        assert result['period_start'] is None
        assert result['period_end'] is None


# ---------------------------------------------------------------------------
# format_dim_submission_assigned
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatDimSubmissionAssigned:
    def test_none_returns_none(self):
        assert format_dim_submission_assigned(None) is None

    def test_with_enum_status(self):
        aes = MagicMock()
        aes.id = 1
        status_enum = MagicMock()
        status_enum.value = 'submitted'
        aes.status = status_enum
        aes.entity_type = 'national_society'
        aes.entity_id = 5
        aes.submitted_at = datetime(2024, 1, 10)
        aes.due_date = datetime(2024, 2, 1)
        aes.assigned_form_id = 99
        aes.status_timestamp = datetime(2024, 1, 12)
        aes.sent_for_review_at = None
        aes.published_at = None
        result = format_dim_submission_assigned(aes)
        assert result['id'] == 1
        assert result['type'] == 'assigned'
        assert result['status'] == 'submitted'
        assert result['submitted_at'] == '2024-01-10T00:00:00'
        assert result['last_modified_at'] == '2024-01-12T00:00:00'

    def test_upcoming_project_cycle_reports_upcoming(self):
        from datetime import date
        from types import SimpleNamespace

        aes = MagicMock()
        aes.id = 9
        aes.status = 'pending'
        aes.entity_type = 'project'
        aes.entity_id = 4
        aes.submitted_at = None
        aes.due_date = None
        aes.assigned_form_id = 11
        aes.assigned_form = SimpleNamespace(
            is_project_cycle=True,
            period_start=date(2099, 4, 1),
            period_end=date(2099, 4, 30),
        )
        result = format_dim_submission_assigned(aes)
        assert result['status'] == 'upcoming'

    def test_with_string_status(self):
        aes = MagicMock()
        aes.id = 2
        aes.status = 'pending'  # plain string, no .value
        aes.entity_type = 'country'
        aes.entity_id = 1
        aes.submitted_at = None
        aes.due_date = None
        aes.assigned_form_id = 10
        result = format_dim_submission_assigned(aes)
        assert result['status'] == 'pending'

    def test_no_submitted_at(self):
        aes = MagicMock()
        aes.id = 3
        aes.status = 'draft'
        aes.submitted_at = None
        aes.due_date = None
        aes.entity_type = 'branch'
        aes.entity_id = 7
        aes.assigned_form_id = 5
        result = format_dim_submission_assigned(aes)
        assert result['submitted_at'] is None
        assert result['due_date'] is None
        assert result['last_modified_at'] is None

    def test_explicit_last_modified_overrides_workflow_timestamps(self):
        aes = MagicMock()
        aes.id = 4
        aes.status = 'in_progress'
        aes.entity_type = 'country'
        aes.entity_id = 1
        aes.submitted_at = datetime(2024, 1, 1)
        aes.due_date = None
        aes.assigned_form_id = 8
        aes.status_timestamp = datetime(2024, 1, 2)
        aes.sent_for_review_at = None
        aes.published_at = None
        result = format_dim_submission_assigned(
            aes, last_modified_at=datetime(2024, 3, 1),
        )
        assert result['last_modified_at'] == '2024-03-01T00:00:00'

    def test_format_assignment_statuses_uses_latest_data_write(self):
        aes = MagicMock()
        aes.id = 4
        aes.status = 'in_progress'
        aes.entity_type = 'country'
        aes.entity_id = 1
        aes.submitted_at = None
        aes.due_date = None
        aes.assigned_form_id = 8
        aes.status_timestamp = datetime(2024, 1, 2)
        aes.sent_for_review_at = None
        aes.published_at = None
        with patch(
            'app.utils.api.api_serialization.assignment_data_last_modified_map',
            return_value={4: datetime(2024, 3, 1)},
        ):
            rows = format_assignment_statuses([aes])
        assert rows[0]['last_modified_at'] == '2024-03-01T00:00:00'

    def test_format_assignment_statuses_keeps_later_workflow_timestamp(self):
        aes = MagicMock()
        aes.id = 5
        aes.status = 'approved'
        aes.entity_type = 'country'
        aes.entity_id = 2
        aes.submitted_at = datetime(2024, 1, 1)
        aes.due_date = None
        aes.assigned_form_id = 9
        aes.status_timestamp = datetime(2024, 4, 1)
        aes.sent_for_review_at = None
        aes.published_at = None
        with patch(
            'app.utils.api.api_serialization.assignment_data_last_modified_map',
            return_value={5: datetime(2024, 2, 1)},
        ):
            rows = format_assignment_statuses([aes])
        assert rows[0]['last_modified_at'] == '2024-04-01T00:00:00'


# ---------------------------------------------------------------------------
# format_dim_submission_public
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatDimSubmissionPublic:
    def test_none_returns_none(self):
        assert format_dim_submission_public(None) is None

    def test_with_submitted_at(self):
        ps = MagicMock()
        ps.id = 10
        ps.status = MagicMock(); ps.status.value = 'complete'
        ps.country_id = 3
        ps.submitted_at = datetime(2024, 5, 20)
        ps.submitter_name = 'John'
        ps.assigned_form_id = 7
        result = format_dim_submission_public(ps)
        assert result['id'] == 10
        assert result['type'] == 'public'
        assert result['status'] == 'complete'
        assert result['submitted_at'] == '2024-05-20T00:00:00'
        assert result['submitter_name'] == 'John'

    def test_without_submitted_at(self):
        ps = MagicMock()
        ps.id = 11
        ps.status = 'pending'
        ps.country_id = 1
        ps.submitted_at = None
        ps.submitter_name = None
        ps.assigned_form_id = 8
        result = format_dim_submission_public(ps)
        assert result['submitted_at'] is None


# ---------------------------------------------------------------------------
# format_fact_form_value_row
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatFactFormValueRow:
    def test_none_returns_none(self):
        assert format_fact_form_value_row(None) is None

    def test_all_fields_mapped(self):
        row = {
            'id': 1, 'form_item_id': 10, 'country_id': 3, 'template_id': 5,
            'period_name': '2024', 'submission_id': 100, 'submission_type': 'assigned',
            'value': 42, 'num_value': 42.0, 'data_status': 'available',
            'submitted_at': '2024-01-01', 'is_missing': False
        }
        result = format_fact_form_value_row(row)
        assert result['id'] == 1
        assert result['form_item_id'] == 10
        assert result['submission_type'] == 'assigned'
        assert result['is_missing'] is False

    def test_missing_key_defaults_to_none(self):
        row = {'id': 5}
        result = format_fact_form_value_row(row)
        assert result['form_item_id'] is None
        assert result['value'] is None

    def test_is_missing_defaults_to_false(self):
        row = {'id': 1}
        result = format_fact_form_value_row(row)
        assert result['is_missing'] is False


# ---------------------------------------------------------------------------
# _wrap_disagg_dict
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestWrapDisaggDict:
    def test_none_returns_none(self):
        assert _wrap_disagg_dict(None) is None

    def test_empty_dict_returns_none(self):
        assert _wrap_disagg_dict({}) is None

    def test_non_dict_returns_none(self):
        assert _wrap_disagg_dict('string') is None
        assert _wrap_disagg_dict(42) is None

    def test_standard_sex_disagg(self):
        dd = {'mode': 'sex', 'values': {'male': 10, 'female': 20}}
        result = _wrap_disagg_dict(dd)
        assert result == {
            'mode': 'sex',
            'values': {
                'total_direct': 30,
                'total_indirect': 0,
                'total': 30,
                'male': 10,
                'female': 20,
            },
        }

    def test_sex_disagg_with_nested_direct_flattens_values(self):
        dd = {
            'mode': 'sex',
            'values': {
                'direct': {'male': 10, 'female': 20},
                'indirect': 5000,
            },
        }
        result = _wrap_disagg_dict(dd)
        assert result['values'] == {
            'total_direct': 30,
            'total_indirect': 5000,
            'total': 5030,
            'male': 10,
            'female': 20,
        }

    def test_sex_age_disagg_with_nested_direct_flattens_values(self):
        dd = {
            'mode': 'sex_age',
            'values': {
                'direct': {'male_0_4': 3, 'female_0_4': 4, 'male_5_17': 5},
                'indirect': 100,
            },
        }
        result = _wrap_disagg_dict(dd)
        assert result['values']['total_direct'] == 12
        assert result['values']['total_indirect'] == 100
        assert result['values']['total'] == 112
        assert result['values']['male_0_4'] == 3
        assert 'direct' not in result['values']
        assert 'indirect' not in result['values']

    def test_total_mode_scalar_direct_flattens_to_total(self):
        dd = {'mode': 'total', 'values': {'direct': 100, 'indirect': 50}}
        result = _wrap_disagg_dict(dd)
        assert result['values'] == {
            'total_direct': 100,
            'total_indirect': 50,
            'total': 150,
        }

    def test_nested_direct_total_recomputed_when_stale_total_present(self):
        dd = {
            'mode': 'age',
            'values': {
                'direct': {'total': 1, '0_4': 10, '5_17': 15},
                'indirect': 50,
            },
        }
        result = _wrap_disagg_dict(dd)
        assert result['values']['total_direct'] == 25
        assert result['values']['total_indirect'] == 50
        assert result['values']['total'] == 75
        assert result['values']['0_4'] == 10
        assert 'direct' not in result['values']
        assert 'indirect' not in result['values']

    def test_standard_age_disagg(self):
        dd = {'mode': 'age', 'values': {'0-17': 5, '18+': 95}}
        result = _wrap_disagg_dict(dd)
        assert result['mode'] == 'age'
        assert result['values'] == {
            'total_direct': 100,
            'total_indirect': 0,
            'total': 100,
            '0-17': 5,
            '18+': 95,
        }

    def test_total_mode_with_disability(self):
        dd = {'mode': 'total', 'values': {'total': 100, 'disability': {'disaggregated_by_disability': True}}}
        result = _wrap_disagg_dict(dd)
        assert result['mode'] == 'total'
        assert result['values']['disability'] == {'disaggregated_by_disability': True}

    def test_bad_values_type_uses_empty_dict(self):
        dd = {'mode': 'sex', 'values': 'bad'}
        result = _wrap_disagg_dict(dd)
        assert result == {'mode': 'sex', 'values': {}}

    def test_matrix_flat_format(self):
        """Flat matrix dict (no 'values' key) -> mode='matrix', reserved '_' keys stripped."""
        dd = {'_table': 'ns', '10_SP2': 4107000, '11_SP2': 3000000}
        result = _wrap_disagg_dict(dd)
        assert result['mode'] == 'matrix'
        assert result['values'] == {'10_SP2': 4107000, '11_SP2': 3000000}
        assert '_table' not in result['values']

    def test_matrix_all_reserved_keys_returns_none_mode(self):
        """All keys start with '_' → values empty → mode is None."""
        dd = {'_table': 'ns', '_meta': 'x'}
        result = _wrap_disagg_dict(dd)
        assert result['mode'] is None
        assert result['values'] == {}

    def test_plugin_arbitrary_json(self):
        """Arbitrary plugin dict without 'values' key is treated like matrix."""
        dd = {'field_a': 1, 'field_b': 'hello'}
        result = _wrap_disagg_dict(dd)
        assert result['mode'] == 'matrix'
        assert result['values'] == {'field_a': 1, 'field_b': 'hello'}

    def test_variable_column_cell_modified_resolved_to_int(self):
        """Variable-column numeric strings are coerced to int."""
        dd = {
            '_table': 'ns',
            '10_SP2': {'original': '1000', 'modified': '1200', 'isModified': True},
            '11_SP2': {'original': '500', 'modified': '500', 'isModified': False},
        }
        result = _wrap_disagg_dict(dd)
        assert result['mode'] == 'matrix'
        assert result['values']['10_SP2'] == 1200
        assert isinstance(result['values']['10_SP2'], int)
        assert result['values']['11_SP2'] == 500
        assert '_table' not in result['values']

    def test_variable_column_cell_null_modified_falls_back_to_original(self):
        """When modified is None/absent, original is used and coerced."""
        dd = {
            '10_SP2': {'original': '999', 'modified': None, 'isModified': False},
        }
        result = _wrap_disagg_dict(dd)
        assert result['values']['10_SP2'] == 999
        assert isinstance(result['values']['10_SP2'], int)

    def test_variable_column_mixed_with_plain_cells(self):
        """Mix of plain scalar cells and variable-column cells is handled correctly."""
        dd = {
            '_table': 'ns',
            '10_SP2': 4107000,
            '11_SP2': {'original': '500', 'modified': '600', 'isModified': True},
        }
        result = _wrap_disagg_dict(dd)
        assert result['values']['10_SP2'] == 4107000
        assert result['values']['11_SP2'] == 600
        assert isinstance(result['values']['11_SP2'], int)


# ---------------------------------------------------------------------------
# _resolve_matrix_cell
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestResolveMatrixCell:
    def test_plain_scalar_returned_unchanged(self):
        assert _resolve_matrix_cell(42) == 42
        assert _resolve_matrix_cell('hello') == 'hello'
        assert _resolve_matrix_cell(None) is None

    def test_numeric_string_scalar_passthrough(self):
        """Submitted variable-column scalars are stored and returned as-is."""
        assert _resolve_matrix_cell('100') == '100'
        assert _resolve_matrix_cell(100) == 100
        assert _resolve_matrix_cell('4,107,000') == '4,107,000'

    def test_modified_preferred_and_coerced_to_int(self):
        assert _resolve_matrix_cell({'original': '100', 'modified': '200', 'isModified': True}) == 200
        assert isinstance(_resolve_matrix_cell({'original': '100', 'modified': '200', 'isModified': True}), int)

    def test_original_used_when_modified_is_none_and_coerced(self):
        assert _resolve_matrix_cell({'original': '100', 'modified': None, 'isModified': False}) == 100

    def test_original_used_when_modified_absent_and_coerced(self):
        assert _resolve_matrix_cell({'original': '100'}) == 100

    def test_float_value_coerced(self):
        assert _resolve_matrix_cell({'original': '3.14', 'modified': '2.71', 'isModified': True}) == 2.71

    def test_thousands_separator_stripped(self):
        assert _resolve_matrix_cell({'original': '1,000', 'modified': '4,107,000', 'isModified': True}) == 4107000

    def test_non_numeric_string_returned_as_string(self):
        assert _resolve_matrix_cell({'original': 'yes', 'modified': 'no', 'isModified': True}) == 'no'

    def test_modified_zero_is_returned_not_skipped(self):
        assert _resolve_matrix_cell({'original': '100', 'modified': 0, 'isModified': True}) == 0

    def test_modified_empty_string_preserved(self):
        assert _resolve_matrix_cell({'original': '100', 'modified': '', 'isModified': True}) == ''


# ---------------------------------------------------------------------------
# prune_stale_matrix_cell_keys
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestPruneStaleMatrixCellKeys:
    FUNDING_CONFIG = {'columns': [{'name': 'ns_fun', 'label': 'National Society Total Funding'}]}

    def test_drops_key_with_old_column_name(self):
        """Regression: item 1403's funding column was renamed NS 2025 Total Funding -> ns_fun."""
        data = {
            'HNS other sources_NS 2025 Total Funding': 0,
            'IFRC Secretariat_ns_fun': 815093,
            'PNSs_ns_fun': 454397,
            'HNS other sources_ns_fun': 336805,
        }
        pruned = prune_stale_matrix_cell_keys(data, self.FUNDING_CONFIG)
        assert pruned == {
            'IFRC Secretariat_ns_fun': 815093,
            'PNSs_ns_fun': 454397,
            'HNS other sources_ns_fun': 336805,
        }

    def test_no_stale_keys_returns_equivalent_dict(self):
        data = {'IFRC Secretariat_ns_fun': 100, 'PNSs_ns_fun': 200}
        assert prune_stale_matrix_cell_keys(data, self.FUNDING_CONFIG) == data

    def test_row_total_suffix_kept_when_enabled(self):
        config = {**self.FUNDING_CONFIG, 'show_row_totals': True}
        data = {'IFRC Secretariat_ns_fun': 100, 'IFRC Secretariat_Total': 100}
        assert prune_stale_matrix_cell_keys(data, config) == data

    def test_row_total_suffix_dropped_when_disabled(self):
        config = {**self.FUNDING_CONFIG, 'show_row_totals': False}
        data = {'IFRC Secretariat_ns_fun': 100, 'IFRC Secretariat_Total': 100}
        assert prune_stale_matrix_cell_keys(data, config) == {'IFRC Secretariat_ns_fun': 100}

    def test_metadata_keys_are_preserved(self):
        data = {'_matrix_change': True, 'IFRC Secretariat_ns_fun': 100}
        assert prune_stale_matrix_cell_keys(data, self.FUNDING_CONFIG) == data

    def test_selectable_header_keys_are_preserved(self):
        data = {
            'col_header|SP1': 'Region A',
            'IFRC Secretariat_ns_fun': 100,
            'stale_unknown_column': 0,
        }
        assert prune_stale_matrix_cell_keys(data, self.FUNDING_CONFIG) == {
            'col_header|SP1': 'Region A',
            'IFRC Secretariat_ns_fun': 100,
        }

    def test_go_unmatched_metadata_keys_are_preserved(self):
        """col_header_go_unmatched|* and row_go_unmatched|* must survive pruning so
        the GO-unmatched flag is still present after the form is saved and reloaded."""
        data = {
            'col_header|EA2': 'MDRAF070',
            'col_header_go_unmatched|EA2': 1,
            'row_go_unmatched|MDRAF070': 1,
            'IFRC Secretariat_ns_fun': 100,
            'stale_unknown_column': 0,
        }
        assert prune_stale_matrix_cell_keys(data, self.FUNDING_CONFIG) == {
            'col_header|EA2': 'MDRAF070',
            'col_header_go_unmatched|EA2': 1,
            'row_go_unmatched|MDRAF070': 1,
            'IFRC Secretariat_ns_fun': 100,
        }

    def test_matrix_without_column_defs_is_left_untouched(self):
        """No columns configured means we can't validate suffixes, so skip pruning entirely."""
        data = {'IFRC Secretariat_anything_goes_here': 100}
        assert prune_stale_matrix_cell_keys(data, {}) == data
        assert prune_stale_matrix_cell_keys(data, None) == data

    def test_empty_or_non_dict_input_returned_unchanged(self):
        assert prune_stale_matrix_cell_keys({}, self.FUNDING_CONFIG) == {}
        assert prune_stale_matrix_cell_keys(None, self.FUNDING_CONFIG) is None

    def test_unresolved_variable_column_codes_never_prune(self):
        """A '[variable]' column code is a template, so its saved keys can't be verified."""
        config = {'columns': [{'name': '[assignment_period] Planned'}]}
        data = {'Row_2026 Planned': 1, 'Row_other': 2}
        assert prune_stale_matrix_cell_keys(data, config) == data

    def test_resolved_variable_column_codes_prune_normally(self):
        config = {'columns': [{'name': '2026 Planned'}]}
        data = {'Row_2026 Planned': 1, 'Row_2025 Planned': 2}
        assert prune_stale_matrix_cell_keys(data, config) == {'Row_2026 Planned': 1}

    def test_unresolved_variable_column_codes_still_parse_cells(self):
        """Cells are not dropped from the API when a template cannot be resolved."""
        config = {'columns': [{'name': '[assignment_period] Planned'}], 'show_row_totals': False}
        rows = _build_matrix_long_rows_from_values({'42_2026 Planned': 7}, config)
        assert rows[0]['row_entity_id'] == 42
        assert rows[0]['column_key'] == '2026 Planned'


# ---------------------------------------------------------------------------
# _lookup_matrix_column_label
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestLookupMatrixColumnLabel:
    def test_explicit_label_wins(self):
        config = {'columns': [{'name': 'ns_fun', 'label': 'NS Funding', 'name_translations': {'en': 'Other'}}]}
        assert _lookup_matrix_column_label(config, 'ns_fun') == 'NS Funding'

    def test_falls_back_to_name_translations_when_no_label(self):
        """Regression: item 1403's funding column has no `label`, only name_translations."""
        config = {'columns': [{
            'name': 'ns_fun',
            'name_translations': {'en': 'National Society Total Funding', 'fr': 'Financement total'},
        }]}
        assert _lookup_matrix_column_label(config, 'ns_fun') == 'National Society Total Funding'

    def test_falls_back_to_any_translation_when_requested_language_missing(self):
        config = {'columns': [{'name': 'ns_fun', 'name_translations': {'fr': 'Financement total'}}]}
        assert _lookup_matrix_column_label(config, 'ns_fun', language='en') == 'Financement total'

    def test_falls_back_to_name_when_no_label_or_translations(self):
        config = {'columns': [{'name': 'ns_fun'}]}
        assert _lookup_matrix_column_label(config, 'ns_fun') == 'ns_fun'

    def test_falls_back_to_raw_key_when_column_not_found(self):
        assert _lookup_matrix_column_label({'columns': []}, 'ns_fun') == 'ns_fun'
        assert _lookup_matrix_column_label(None, 'ns_fun') == 'ns_fun'

    def test_none_column_key_returns_none(self):
        assert _lookup_matrix_column_label({'columns': []}, None) is None

    def test_empty_string_translation_skipped(self):
        config = {'columns': [{'name': 'ns_fun', 'name_translations': {'en': '', 'fr': 'Financement'}}]}
        assert _lookup_matrix_column_label(config, 'ns_fun') == 'Financement'


# ---------------------------------------------------------------------------
# resolve_matrix_join_metadata — totals-visibility flags
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestResolveMatrixJoinMetadataTotalsFlags:
    def test_preserves_explicit_totals_flags(self):
        meta = resolve_matrix_join_metadata({
            'row_mode': 'manual',
            'rows': [{'id': 1, 'label': 'Row'}],
            'columns': [{'name': 'c1'}],
            'show_row_totals': False,
            'show_column_totals': False,
            'row_total_manual_enabled': True,
        })
        assert meta['show_row_totals'] is False
        assert meta['show_column_totals'] is False
        assert meta['row_total_manual_enabled'] is True

    def test_preserves_row_total_position(self):
        meta = resolve_matrix_join_metadata({
            'row_mode': 'manual',
            'columns': [{'name': 'c1'}, {'name': 'c2'}],
            'show_row_totals': True,
            'row_total_position': 1,
        })
        assert meta['row_total_position'] == 1

    def test_preserves_include_calculated_totals_in_api_flag(self):
        """The API-only decoupling flag must survive the same trimming pass as its
        show_row_totals/show_column_totals siblings, since it's this trimmed-down
        meta dict (not the raw matrix_config) that flows into form_items[] and is
        later read by _compute_matrix_calculated_total_rows."""
        meta = resolve_matrix_join_metadata({
            'row_mode': 'manual',
            'columns': [{'name': 'c1'}],
            'show_row_totals': True,
            'show_column_totals': True,
            'include_calculated_totals_in_api': False,
        })
        assert meta['include_calculated_totals_in_api'] is False

    def test_omits_flags_when_not_configured(self):
        """No flags in the source config means downstream total computation uses its own defaults."""
        meta = resolve_matrix_join_metadata({'row_mode': 'manual', 'columns': [{'name': 'c1'}]})
        assert 'show_row_totals' not in meta
        assert 'show_column_totals' not in meta
        assert 'row_total_manual_enabled' not in meta
        assert 'include_calculated_totals_in_api' not in meta

    def test_existing_country_map_assertions_unaffected(self):
        meta = resolve_matrix_join_metadata({
            'row_mode': 'list_library',
            'lookup_list_id': 'country_map',
        })
        assert meta['join_dimension'] == 'countries'
        assert meta['row_entity_type'] == 'country'


# ---------------------------------------------------------------------------
# enrich_matrix_cells
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestEnrichMatrixCells:
    def test_resolves_country_row_and_column_labels(self):
        form_items = [{
            'id': 9,
            'label': 'Funding matrix',
            'matrix_config': {
                'row_mode': 'list_library',
                'join_dimension': 'countries',
                'columns': [{'name': 'SP2', 'label': 'Strategic Priority 2'}],
            },
        }]
        countries = [{'id': 10, 'name': 'Kenya', 'iso2': 'KE', 'iso3': 'KEN'}]
        cells = [{
            'form_data_id': 100,
            'form_item_id': 9,
            'row_entity_id': 10,
            'column_key': 'SP2',
            'join_dimension': 'countries',
            'value': 42,
            'source': 'reported',
        }]
        enriched = enrich_matrix_cells(cells, form_items, countries_table=countries)
        assert len(enriched) == 1
        matrix = enriched[0]['matrix']
        assert matrix['row']['label'] == 'Kenya'
        assert matrix['column']['label'] == 'Strategic Priority 2'
        assert matrix['entity']['id'] == 10
        assert matrix['entity']['name'] == 'Kenya'
        assert matrix['entity']['iso2'] == 'KE'
        assert enriched[0]['matrix']['entity']['iso2'] == 'KE'
        assert 'form_item_label' not in enriched[0]
        assert 'parent_form_data_id' not in enriched[0]['matrix']
        assert enriched[0]['form_data_id'] == 100

    def test_resolves_manual_matrix_row_label(self):
        form_items = [{
            'id': 5,
            'label': 'EF breakdown',
            'matrix_config': {
                'row_mode': 'manual',
                'rows': [{'id': 10, 'label': 'EFs Planned'}],
                'columns': [{'name': 'Funding', 'label': 'Funding (CHF)'}],
            },
        }]
        cells = [{
            'form_data_id': 286907,
            'form_item_id': 5,
            'row_entity_id': 10,
            'column_key': 'Funding',
            'value': 1000,
        }]
        enriched = enrich_matrix_cells(cells, form_items)
        assert enriched[0]['matrix']['row']['label'] == 'EFs Planned'
        assert enriched[0]['matrix']['column']['label'] == 'Funding (CHF)'


# ---------------------------------------------------------------------------
# format_bridge_disagg_rows
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatBridgeDisaggRows:
    def test_none_payload_returns_empty(self):
        assert format_bridge_disagg_rows(1, None) == []

    def test_empty_dict_payload_returns_empty(self):
        assert format_bridge_disagg_rows(1, {}) == []

    def test_non_dict_payload_returns_empty(self):
        assert format_bridge_disagg_rows(1, 'string') == []

    def test_missing_values_returns_empty(self):
        assert format_bridge_disagg_rows(1, {'mode': 'sex'}) == []

    def test_empty_values_dict_returns_empty(self):
        assert format_bridge_disagg_rows(1, {'mode': 'sex', 'values': {}}) == []

    def test_values_not_dict_returns_empty(self):
        assert format_bridge_disagg_rows(1, {'mode': 'sex', 'values': 'bad'}) == []

    def test_normal_disagg_rows(self):
        payload = {'mode': 'sex', 'values': {'male': 10, 'female': 20}}
        rows = format_bridge_disagg_rows(42, payload, source='reported')
        assert len(rows) == 2
        assert all(r['form_data_id'] == 42 for r in rows)
        assert all(r['source'] == 'reported' for r in rows)
        assert all(r['mode'] == 'sex' for r in rows)
        keys = {r['key'] for r in rows}
        assert keys == {'male', 'female'}

    def test_underscore_keys_skipped(self):
        payload = {'mode': 'sex', 'values': {'_total': 100, 'male': 60, 'female': 40}}
        rows = format_bridge_disagg_rows(1, payload)
        keys = {r['key'] for r in rows}
        assert '_total' not in keys
        assert 'male' in keys

    def test_none_key_skipped(self):
        payload = {'mode': 'sex', 'values': {None: 5, 'male': 10}}
        rows = format_bridge_disagg_rows(1, payload)
        keys = {r['key'] for r in rows}
        assert 'male' in keys
        assert len(keys) == 1

    def test_default_source_is_reported(self):
        payload = {'mode': 'age', 'values': {'0-18': 5}}
        rows = format_bridge_disagg_rows(1, payload)
        assert rows[0]['source'] == 'reported'

    # -- matrix mode: consistent with disaggregation_data, not a raw composite key ------

    def test_matrix_mode_expands_row_entity_id_and_column_key(self):
        """Regression: matrix rows used to be a single row keyed by the raw composite
        string (e.g. "10_SP2"), disagreeing with fact_form_values[].disaggregation_data,
        which already parses row_entity_id/column_key. This locks in the fixed, consistent
        shape (also verified end-to-end in test_indicator_bank_service.py)."""
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100, '_meta': 'x'}}
        rows = format_bridge_disagg_rows(1, payload, source='reported')
        raw = [r for r in rows if not r.get('is_calculated_total')]
        assert len(raw) == 1
        assert raw[0]['row_entity_id'] == 10
        assert raw[0]['column_key'] == 'SP2'
        assert raw[0]['value'] == 100
        assert raw[0]['form_data_id'] == 1
        assert raw[0]['mode'] == 'matrix'
        assert 'key' not in raw[0]

    def test_matrix_mode_includes_calculated_totals_flagged(self):
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100}}
        rows = format_bridge_disagg_rows(1, payload)
        totals = [r for r in rows if r.get('is_calculated_total')]
        assert totals  # default show_row_totals/show_column_totals apply with no matrix_config
        assert all('total_kind' in r for r in totals)

    def test_matrix_mode_resolves_column_label_from_form_items_index(self):
        form_items_index = {
            9: {'matrix_config': {'columns': [{'name': 'SP2', 'label': 'Strategic Priority 2'}]}},
        }
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100}}
        rows = format_bridge_disagg_rows(
            1, payload, form_item_id=9, form_items_index=form_items_index,
        )
        raw = [r for r in rows if not r.get('is_calculated_total')]
        assert raw[0]['column_label'] == 'Strategic Priority 2'

    def test_matrix_mode_respects_configured_totals_visibility(self):
        form_items_index = {
            9: {'matrix_config': {
                'columns': [{'name': 'SP2'}],
                'show_row_totals': False,
                'show_column_totals': False,
            }},
        }
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100}}
        rows = format_bridge_disagg_rows(
            1, payload, form_item_id=9, form_items_index=form_items_index,
        )
        assert not any(r.get('is_calculated_total') for r in rows)

    def test_matrix_mode_include_calculated_totals_in_api_false_suppresses_totals(self):
        """Decoupled API-exposure flag: totals stay on for the form (show_row_totals/
        show_column_totals both True) but are excluded from this API-facing array."""
        form_items_index = {
            9: {'matrix_config': {
                'columns': [{'name': 'SP2'}],
                'show_row_totals': True,
                'show_column_totals': True,
                'include_calculated_totals_in_api': False,
            }},
        }
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100}}
        rows = format_bridge_disagg_rows(
            1, payload, form_item_id=9, form_items_index=form_items_index,
        )
        assert not any(r.get('is_calculated_total') for r in rows)
        raw = [r for r in rows if not r.get('is_calculated_total')]
        assert len(raw) == 1
        assert raw[0]['value'] == 100

    def test_matrix_mode_include_calculated_totals_in_api_true_keeps_totals(self):
        """Explicit True behaves the same as the (default) absent case."""
        form_items_index = {
            9: {'matrix_config': {
                'columns': [{'name': 'SP2'}],
                'show_row_totals': True,
                'show_column_totals': True,
                'include_calculated_totals_in_api': True,
            }},
        }
        payload = {'mode': 'matrix', 'values': {'10_SP2': 100}}
        rows = format_bridge_disagg_rows(
            1, payload, form_item_id=9, form_items_index=form_items_index,
        )
        assert any(r.get('is_calculated_total') for r in rows)


# ---------------------------------------------------------------------------
# build_bridge_disagg_from_flat_rows
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestBuildBridgeDisaggFromFlatRows:
    def test_always_builds_bridge_from_disagg_rows(self):
        rows = [{'id': 1, 'disaggregation_data': {'mode': 'sex', 'values': {'male': 5}}}]
        result = build_bridge_disagg_from_flat_rows(rows)
        assert len(result) == 1

    def test_none_rows_returns_empty(self):
        result = build_bridge_disagg_from_flat_rows(None)
        assert result == []

    def test_non_dict_row_skipped(self):
        result = build_bridge_disagg_from_flat_rows(['not-a-dict'])
        assert result == []

    def test_row_without_id_skipped(self):
        result = build_bridge_disagg_from_flat_rows(
            [{'disaggregation_data': {'mode': 'sex', 'values': {'male': 5}}}],
        )
        assert result == []

    def test_normal_rows_with_reported_disagg(self):
        rows = [{
            'id': 1,
            'disaggregation_data': {'mode': 'sex', 'values': {'male': 5, 'female': 8}},
            'prefilled_disaggregation_data': None,
            'imputed_disaggregation_data': None,
        }]
        result = build_bridge_disagg_from_flat_rows(rows)
        assert len(result) == 2
        sources = {r['source'] for r in result}
        assert sources == {'reported'}

    def test_multiple_sources_in_rows(self):
        rows = [{
            'id': 1,
            'disaggregation_data': {'mode': 'sex', 'values': {'male': 5}},
            'prefilled_disaggregation_data': {'mode': 'sex', 'values': {'male': 4}},
            'imputed_disaggregation_data': {'mode': 'sex', 'values': {'male': 3}},
        }]
        result = build_bridge_disagg_from_flat_rows(rows)
        sources = {r['source'] for r in result}
        assert sources == {'reported', 'prefilled', 'imputed'}

    def test_threads_form_items_index_for_matrix_column_labels(self):
        rows = [{
            'id': 1,
            'form_item_id': 9,
            'disaggregation_data': {'mode': 'matrix', 'values': {'10_SP2': 100}},
            'prefilled_disaggregation_data': None,
            'imputed_disaggregation_data': None,
        }]
        form_items_index = {
            9: {'matrix_config': {
                'columns': [{'name': 'SP2', 'label': 'Strategic Priority 2'}],
                'show_row_totals': False,
                'show_column_totals': False,
            }},
        }
        result = build_bridge_disagg_from_flat_rows(rows, form_items_index=form_items_index)
        assert len(result) == 1
        assert result[0]['row_entity_id'] == 10
        assert result[0]['column_key'] == 'SP2'
        assert result[0]['column_label'] == 'Strategic Priority 2'


# ---------------------------------------------------------------------------
# filter_calculated_totals / strip_calculated_totals_from_fact_rows
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFilterCalculatedTotals:
    def test_drops_rows_flagged_is_calculated_total(self):
        rows = [
            {'row_entity_id': 10, 'column_key': 'SP2', 'value': 100},
            {'row_entity_id': 10, 'column_key': 'Total', 'value': 100, 'is_calculated_total': True, 'total_kind': 'row'},
            {'row_entity_id': None, 'column_key': 'SP2', 'value': 100, 'is_calculated_total': True, 'total_kind': 'column'},
        ]
        result = filter_calculated_totals(rows)
        assert len(result) == 1
        assert result[0]['column_key'] == 'SP2'
        assert 'is_calculated_total' not in result[0]

    def test_keeps_rows_without_the_flag_key_at_all(self):
        """Non-matrix rows (sex/age/total modes) never carry is_calculated_total."""
        rows = [{'mode': 'sex', 'key': 'male', 'value': 5}]
        assert filter_calculated_totals(rows) == rows

    def test_empty_or_none_returns_empty_list(self):
        assert filter_calculated_totals([]) == []
        assert filter_calculated_totals(None) == []

    def test_ignores_non_dict_entries_by_keeping_them(self):
        assert filter_calculated_totals(['not-a-dict']) == ['not-a-dict']


@pytest.mark.unit
class TestStripCalculatedTotalsFromFactRows:
    def test_filters_matrix_long_array_fields_in_place(self):
        fact_rows = [{
            'id': 1,
            'disaggregation_data': [
                {'row_entity_id': 10, 'column_key': 'SP2', 'value': 100},
                {'row_entity_id': 10, 'column_key': 'Total', 'value': 100, 'is_calculated_total': True, 'total_kind': 'row'},
            ],
            'prefilled_disaggregation_data': None,
            'imputed_disaggregation_data': [
                {'row_entity_id': None, 'column_key': 'SP2', 'value': 5, 'is_calculated_total': True, 'total_kind': 'column'},
            ],
        }]
        result = strip_calculated_totals_from_fact_rows(fact_rows)
        assert result is fact_rows  # mutated in place, same list returned
        assert len(fact_rows[0]['disaggregation_data']) == 1
        assert fact_rows[0]['imputed_disaggregation_data'] == []
        assert fact_rows[0]['prefilled_disaggregation_data'] is None

    def test_non_matrix_dict_payload_left_untouched(self):
        """Non-matrix disaggregation_data is a dict ({mode, values}), not a list — skip it."""
        fact_rows = [{'id': 1, 'disaggregation_data': {'mode': 'sex', 'values': {'male': 5}}}]
        strip_calculated_totals_from_fact_rows(fact_rows)
        assert fact_rows[0]['disaggregation_data'] == {'mode': 'sex', 'values': {'male': 5}}

    def test_empty_or_none_rows_do_not_raise(self):
        assert strip_calculated_totals_from_fact_rows([]) == []
        assert strip_calculated_totals_from_fact_rows(None) is None


# ---------------------------------------------------------------------------
# format_matrix_disagg_as_long_rows
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormatMatrixDisaggAsLongRows:
    def test_converts_wide_matrix_to_long_rows(self):
        form_items = {
            12: {
                'matrix_config': {
                    'columns': [
                        {'name': 'SP2', 'label': 'SP2 column'},
                        {'name': 'SP3', 'label': 'SP3 column'},
                    ],
                    'show_row_totals': False,
                    'show_column_totals': False,
                },
            },
        }
        result = format_matrix_disagg_as_long_rows(
            {'mode': 'matrix', 'values': {'42_SP2': 1, '43_SP3': 2}},
            form_item_id=12,
            form_items_index=form_items,
        )
        assert result == [
            {
                'row_entity_id': 42,
                'column_key': 'SP2',
                'column_label': 'SP2 column',
                'value': 1,
            },
            {
                'row_entity_id': 43,
                'column_key': 'SP3',
                'column_label': 'SP3 column',
                'value': 2,
            },
        ]

    def test_includes_calculated_row_column_and_grand_totals(self):
        form_items = {
            12: {
                'matrix_config': {
                    'columns': [
                        {'name': 'SP2', 'label': 'SP2 column'},
                        {'name': 'SP3', 'label': 'SP3 column'},
                    ],
                    'show_row_totals': True,
                    'show_column_totals': True,
                },
            },
        }
        result = format_matrix_disagg_as_long_rows(
            {
                'mode': 'matrix',
                'values': {'42_SP2': 1000, '42_SP3': 200, '43_SP2': 50},
            },
            form_item_id=12,
            form_items_index=form_items,
        )
        assert result[:3] == [
            {'row_entity_id': 42, 'column_key': 'SP2', 'column_label': 'SP2 column', 'value': 1000},
            {'row_entity_id': 42, 'column_key': 'SP3', 'column_label': 'SP3 column', 'value': 200},
            {'row_entity_id': 43, 'column_key': 'SP2', 'column_label': 'SP2 column', 'value': 50},
        ]
        totals = [row for row in result if row.get('is_calculated_total')]
        assert totals == [
            {
                'row_entity_id': 42,
                'column_key': 'Total',
                'column_label': 'Total',
                'value': 1200,
                'is_calculated_total': True,
                'total_kind': 'row',
            },
            {
                'row_entity_id': 43,
                'column_key': 'Total',
                'column_label': 'Total',
                'value': 50,
                'is_calculated_total': True,
                'total_kind': 'row',
            },
            {
                'row_entity_id': None,
                'column_key': 'SP2',
                'column_label': 'SP2 column',
                'value': 1050,
                'is_calculated_total': True,
                'total_kind': 'column',
            },
            {
                'row_entity_id': None,
                'column_key': 'SP3',
                'column_label': 'SP3 column',
                'value': 200,
                'is_calculated_total': True,
                'total_kind': 'column',
            },
            {
                'row_entity_id': None,
                'column_key': 'Total',
                'column_label': 'Total',
                'value': 1250,
                'is_calculated_total': True,
                'total_kind': 'grand',
            },
        ]

    def test_manual_row_total_override_when_enabled(self):
        form_items = {
            12: {
                'matrix_config': {
                    'columns': [{'name': 'SP2', 'label': 'SP2 column'}],
                    'show_row_totals': True,
                    'show_column_totals': False,
                    'row_total_manual_enabled': True,
                },
            },
        }
        result = format_matrix_disagg_as_long_rows(
            {
                'mode': 'matrix',
                'values': {
                    '42_SP2': 100,
                    '42_Total': {'isModified': True, 'modified': 999},
                },
            },
            form_item_id=12,
            form_items_index=form_items,
        )
        row_total = next(r for r in result if r.get('total_kind') == 'row')
        assert row_total['value'] == 999

    def test_non_matrix_payload_unchanged(self):
        payload = {'mode': 'sex', 'values': {'male': 3, 'female': 2}}
        assert format_matrix_disagg_as_long_rows(payload) == payload

    def test_empty_matrix_marker_returns_empty_list(self):
        assert format_matrix_disagg_as_long_rows({
            'mode': 'matrix',
            'values': {},
            'matrix_cells': True,
        }) == []


# ---------------------------------------------------------------------------
# build_star_schema_tables
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestBuildStarSchemaTables:
    def test_empty_data_rows_returns_empty_tables(self, app):
        with app.app_context():
            result = build_star_schema_tables([], [], [])
            assert result['fact_form_values'] == []
            assert result['dim_country'] == []
            assert result['dim_template'] == []
            assert result['dim_period'] == []
            assert result['dim_submission'] == []

    def test_none_data_rows_returns_empty(self, app):
        with app.app_context():
            result = build_star_schema_tables(None, None, None)
            assert result['fact_form_values'] == []

    def test_fact_rows_formatted(self, app):
        with app.app_context():
            rows = [{
                'id': 1, 'form_item_id': 10, 'country_id': 2,
                'template_id': None, 'period_name': None,
                'submission_id': None, 'submission_type': 'assigned',
                'value': 5, 'num_value': 5.0,
                'data_status': 'available', 'submitted_at': '2024-01-01',
                'is_missing': False,
            }]
            result = build_star_schema_tables(rows, [], [])
            assert len(result['fact_form_values']) == 1
            assert result['fact_form_values'][0]['id'] == 1

    def test_countries_table_passed_through(self, app):
        with app.app_context():
            countries = [{'id': 1, 'name': 'Country A'}]
            result = build_star_schema_tables([], [], countries)
            assert result['dim_country'] == countries

    def test_form_items_table_passed_through(self, app):
        with app.app_context():
            items = [{'id': 10, 'label': 'Item'}]
            result = build_star_schema_tables([], items, [])
            assert result['dim_form_item'] == items

    def test_include_disagg_builds_bridge(self, app):
        with app.app_context():
            rows = [{
                'id': 1, 'form_item_id': 10, 'country_id': 2,
                'template_id': None, 'period_name': None,
                'submission_id': None, 'submission_type': 'assigned',
                'value': 5, 'num_value': 5.0, 'data_status': 'available',
                'submitted_at': '2024-01-01', 'is_missing': False,
                'disaggregation_data': {'mode': 'sex', 'values': {'male': 3, 'female': 2}},
                'prefilled_disaggregation_data': None,
                'imputed_disaggregation_data': None,
            }]
            result = build_star_schema_tables(rows, [], [])
            assert len(result['bridge_disagg_values']) == 2

    def test_fact_rows_include_disagg_json(self, app):
        with app.app_context():
            rows = [{
                'id': 1, 'form_item_id': 10, 'country_id': 2,
                'template_id': None, 'period_name': None,
                'submission_id': None, 'submission_type': 'assigned',
                'value': 5, 'num_value': 5.0, 'data_status': 'available',
                'submitted_at': '2024-01-01', 'is_missing': False,
                'disaggregation_data': {'mode': 'sex', 'values': {'male': 3, 'female': 2}},
                'prefilled_disaggregation_data': None,
                'imputed_disaggregation_data': None,
            }]
            result = build_star_schema_tables(rows, [], [])
            fact = result['fact_form_values'][0]
            assert fact['disaggregation_data'] == {'mode': 'sex', 'values': {'male': 3, 'female': 2}}

    def test_merges_dynamic_and_repeat_into_fact_rows(self, app):
        with app.app_context():
            static = [{
                'id': 1, 'field_type': 'static', 'data_type': 'static',
                'form_item_id': 12, 'country_id': 2, 'value': 5,
                'disaggregation_data': {
                    'mode': 'matrix',
                    'values': {'42_SP2': 1},
                },
            }]
            dynamic = [{
                'id': 2, 'field_type': 'dynamic', 'data_type': 'dynamic',
                'indicator_bank_id': 619, 'country_id': 2, 'value': 100,
            }]
            repeat = [{
                'id': 3, 'field_type': 'repeat_static', 'data_type': 'repeat',
                'form_item_id': 11, 'repeat_instance_id': 9, 'value': 7,
            }]
            result = build_star_schema_tables(
                static,
                [{
                    'id': 12,
                    'label': 'Matrix item',
                    'matrix_config': {
                        'columns': [{'name': 'SP2', 'label': 'SP2 column'}],
                        'show_row_totals': False,
                        'show_column_totals': False,
                    },
                }],
                [{'id': 42, 'name': 'Test Country', 'iso2': 'TC', 'iso3': 'TST'}],
                dynamic_data=dynamic,
                repeat_data=repeat,
            )
            assert len(result['fact_form_values']) == 3
            assert result['fact_form_values'][0]['disaggregation_data'] == [{
                'row_entity_id': 42,
                'column_key': 'SP2',
                'column_label': 'SP2 column',
                'value': 1,
            }]
            assert result['fact_form_values'][1]['indicator_bank_id'] == 619
            assert result['fact_form_values'][2]['repeat_instance_id'] == 9
            assert 'fact_matrix_cells' not in result

    def test_with_template_ids_queries_db(self, app):
        with app.app_context():
            rows = [{
                'id': 1, 'form_item_id': 10, 'country_id': 2,
                'template_id': 5, 'period_name': '2024',
                'submission_id': 100, 'submission_type': 'assigned',
                'value': 5, 'num_value': 5.0, 'data_status': 'available',
                'submitted_at': '2024-01-01', 'is_missing': False,
            }]
            mock_template = MagicMock()
            mock_template.id = 5; mock_template.name = 'T5'
            mock_template.published_version = MagicMock()
            mock_template.published_version.description = 'Desc'

            mock_assigned_form = MagicMock()
            mock_assigned_form.template_id = 5
            mock_assigned_form.period_name = '2024'
            mock_assigned_form.period_id = 1
            mock_assigned_form.period_start = None
            mock_assigned_form.period_end = None

            mock_aes = MagicMock()
            mock_aes.id = 100
            mock_aes.status = 'submitted'
            mock_aes.entity_type = 'ns'
            mock_aes.entity_id = 1
            mock_aes.submitted_at = None
            mock_aes.due_date = None
            mock_aes.assigned_form_id = 10

            with patch('app.utils.api.api_serialization._joinedload_impl') as _mock_jl, \
                 patch('app.utils.api.api_serialization.FormTemplate') as mock_ft_cls, \
                 patch('app.utils.api.api_serialization.AssignedForm') as mock_af_cls, \
                 patch('app.utils.api.api_serialization.AssignmentEntityStatus') as mock_aes_cls, \
                 patch('app.utils.api.api_serialization.PublicSubmission') as mock_ps_cls:

                mock_ft_cls.query.options.return_value.filter.return_value.all.return_value = [mock_template]
                mock_af_cls.query.filter.return_value.all.return_value = [mock_assigned_form]
                mock_aes_cls.query.filter.return_value.all.return_value = [mock_aes]
                mock_ps_cls.query.filter.return_value.all.return_value = []

                result = build_star_schema_tables(rows, [], [])
            assert len(result['dim_template']) == 1
            assert result['dim_template'][0]['name'] == 'T5'


# ---------------------------------------------------------------------------
# form_items_need_assignment_year_resolution / resolve_assignment_year_placeholders
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestFormItemsNeedAssignmentYearResolution:
    def test_false_for_empty_or_none(self):
        assert form_items_need_assignment_year_resolution([]) is False
        assert form_items_need_assignment_year_resolution(None) is False

    def test_false_when_no_placeholder_present(self):
        items = [{'id': 1, 'label': 'Total funding'}]
        assert form_items_need_assignment_year_resolution(items) is False

    def test_true_when_label_has_placeholder(self):
        items = [{'id': 1, 'label': 'Funding received in [assignment_year]'}]
        assert form_items_need_assignment_year_resolution(items) is True

    def test_true_when_matrix_column_label_has_placeholder(self):
        items = [{
            'id': 1, 'label': 'Matrix item',
            'matrix_config': {'columns': [{'name': 'c1', 'label': '[assignment_year] total'}]},
        }]
        assert form_items_need_assignment_year_resolution(items) is True

    def test_true_when_matrix_column_translation_has_placeholder(self):
        items = [{
            'id': 1, 'label': 'Matrix item',
            'matrix_config': {'columns': [{
                'name': 'c1', 'name_translations': {'fr': 'Total pour [assignment_year]'},
            }]},
        }]
        assert form_items_need_assignment_year_resolution(items) is True

    def test_ignores_non_dict_items(self):
        assert form_items_need_assignment_year_resolution(['not-a-dict', None]) is False


@pytest.mark.unit
class TestResolveAssignmentYearPlaceholders:
    def test_returns_unchanged_when_no_assignment_year(self):
        items = [{'id': 1, 'label': 'Funding in [assignment_year]'}]
        assert resolve_assignment_year_placeholders(items, None) is items

    def test_returns_unchanged_when_no_form_items(self):
        assert resolve_assignment_year_placeholders([], 2024) == []
        assert resolve_assignment_year_placeholders(None, 2024) is None

    def test_substitutes_label_placeholder(self):
        items = [{'id': 1, 'label': 'Funding received in [assignment_year]'}]
        result = resolve_assignment_year_placeholders(items, 2024)
        assert result[0]['label'] == 'Funding received in 2024'

    def test_substitutes_matrix_column_label_and_translations(self):
        items = [{
            'id': 1, 'label': 'Matrix item',
            'matrix_config': {'columns': [{
                'name': 'c1',
                'label': '[assignment_year] total',
                'name_translations': {'en': 'Total [assignment_year]', 'fr': 'Total [assignment_year]'},
            }]},
        }]
        result = resolve_assignment_year_placeholders(items, 2024)
        col = result[0]['matrix_config']['columns'][0]
        assert col['label'] == '2024 total'
        assert col['name_translations'] == {'en': 'Total 2024', 'fr': 'Total 2024'}

    def test_leaves_items_without_placeholder_untouched(self):
        items = [{'id': 1, 'label': 'Total funding'}]
        result = resolve_assignment_year_placeholders(items, 2024)
        assert result[0]['label'] == 'Total funding'

    def test_ignores_non_dict_items_without_raising(self):
        items = ['not-a-dict', {'id': 1, 'label': '[assignment_year]'}]
        result = resolve_assignment_year_placeholders(items, 2024)
        assert result[1]['label'] == '2024'
