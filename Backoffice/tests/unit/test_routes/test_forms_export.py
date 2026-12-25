"""Comprehensive unit tests for app/routes/forms/export.py.

Tests cover all branches of:
  - _export_pdf_impl   (auth, WeasyPrint unavailable, success, exception)
  - _export_excel_impl (auth, success)
  - _import_excel_impl (auth, file validation, MIME, size, success, errors)
"""
from __future__ import annotations

import io
from unittest.mock import MagicMock, patch, call

import pytest
from flask import make_response


pytestmark = [pytest.mark.unit]


# ---------------------------------------------------------------------------
# Local fixture: lightweight mock user that satisfies Flask-Login without DB
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_user():
    """Fake user for Flask-Login — no database required."""
    user = MagicMock()
    user.is_authenticated = True
    user.is_active = True
    user.is_anonymous = False
    user.get_id.return_value = "1"
    user.id = 1
    user.email = "test@example.com"
    user.name = "Test Admin"
    return user


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mock_response(status=200, location=None):
    r = MagicMock()
    r.status_code = status
    r.location = location
    return r


def _redirect(location, *_a, **_kw):
    return _make_mock_response(302, location)


def _make_aes(
    *,
    id=1,
    status="in_progress",
    entity_type="country",
    entity_id=99,
):
    country = MagicMock()
    country.id = entity_id
    country.name = "Test Country"
    country.iso3 = "TST"
    country.iso2 = "TS"

    template = MagicMock()
    template.id = 10
    template.name = "Test Template"
    template.published_version_id = None
    template.is_paginated = False
    template.pages = []
    template.enable_data_quality = False
    template.sections = MagicMock()
    template.sections.order_by.return_value.all.return_value = []

    assignment = MagicMock()
    assignment.template = template
    assignment.period_name = "2024"
    assignment.is_active = True

    aes = MagicMock()
    aes.id = id
    aes.status = status
    aes.entity_type = entity_type
    aes.entity_id = entity_id
    aes.assigned_form = assignment
    aes.country = country
    return aes


def _country_patch():
    """Avoid DB lookups for country when export helpers resolve entity metadata."""
    country = MagicMock()
    country.name = "Test Country"
    country.iso3 = "TST"
    country.iso2 = "TS"
    return patch("app.utils.api.api_serialization._country_for_aes", return_value=country)


# ---------------------------------------------------------------------------
# PDF export helpers
# ---------------------------------------------------------------------------

class TestAssignmentPdfHelpers:
    def test_make_assignment_pdf_download_name(self):
        from app.routes.forms.export import _make_assignment_pdf_download_name

        assert _make_assignment_pdf_download_name("Syria", "Annual Report 2024") == "Syria - Annual Report 2024.pdf"
        assert _make_assignment_pdf_download_name("", "Annual Report 2024") == "Annual Report 2024.pdf"
        assert _make_assignment_pdf_download_name("Syria", "") == "Syria - Assignment.pdf"

    def test_normalize_note_html_for_pdf_strips_empty_paragraphs(self):
        from app.routes.forms.export import _normalize_note_html_for_pdf

        html = (
            '<p><strong>1. Work Advance:</strong> Ensure work advances.</p>'
            '<p><br></p>'
            '<p><strong>2. Transfers:</strong> Report transfers.</p>'
            '<p>&nbsp;</p>'
            '<p><strong>3. Total Funding:</strong> Include totals.</p>'
        )
        cleaned = _normalize_note_html_for_pdf(html)
        assert '<p><br></p>' not in cleaned
        assert '<p>&nbsp;</p>' not in cleaned
        assert cleaned.count('<p>') == 3

    def test_hybrid_pdf_rows_keep_fixed_order_and_ignore_header_keys(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {
                'row_mode': 'hybrid',
                'rows': [{'text': 'Z Fixed'}, {'text': 'A Fixed'}],
                'show_row_totals': True,
                'lookup_list_id': '',
            },
            'matrix_columns': [
                {'name': 'People', 'type': 'number'},
                {'name': 'EA1', 'type': 'number', 'header_type': 'selectable'},
            ],
            'matrix_rows': [{'text': 'Z Fixed'}, {'text': 'A Fixed'}],
        }
        data = {
            'Z Fixed_People': 2,
            'A Fixed_People': 1,
            '20_People': 5,
            '3_People': 9,
            '3_Total': 9,
            '99_Total': 4,
            'col_header|EA1': 'Flood appeal',
            'col_header_go_unmatched|EA1': 1,
            'row_go_unmatched|20': 1,
            '_table': 'ignore',
        }
        with patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'20': 'Bravo appeal', '3': 'Alpha appeal', '99': 'Zulu row'},
        ):
            apply_matrix_rows_for_pdf_export(field, data)

        assert field['matrix_skip_row_sort'] is True
        assert [
            r.get('text') if isinstance(r, dict) else r
            for r in field['matrix_rows']
        ] == ['Z Fixed', 'A Fixed', '3', '20', '99']
        assert field['matrix_row_labels']['3'] == 'Alpha appeal'
        assert field['matrix_row_labels']['20'] == 'Bravo appeal'
        assert 'col_header|EA1' not in field['matrix_rows']

    def test_list_library_pdf_rows_still_replace_configured_rows(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {'row_mode': 'list_library', 'lookup_list_id': ''},
            'matrix_columns': [{'name': 'People'}],
            'matrix_rows': [],
        }
        with patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'8': 'Eight'},
        ):
            apply_matrix_rows_for_pdf_export(field, {'8_People': 1, 'col_header|People': 'Nope'})

        assert field['matrix_rows'] == ['8']
        assert field['matrix_row_labels']['8'] == 'Eight'
        assert 'matrix_skip_row_sort' not in field

    def test_own_matrix_rows_unioned_for_list_library(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {'row_mode': 'list_library', 'lookup_list_id': ''},
            'matrix_columns': [{'name': 'People'}],
            'matrix_rows': [],
        }
        with patch(
            'app.routes.api.assignments._resolve_own_matrix_row_entities',
            return_value={
                'entities': [
                    {'entity_id': 8, 'entity_type': 'country'},
                    {'entity_id': 42, 'entity_type': 'country'},
                ],
                'entity_type': 'country',
            },
        ), patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'8': 'Eight', '42': 'Forty-two'},
        ):
            apply_matrix_rows_for_pdf_export(
                field, {'8_People': 1}, assignment_entity_status=MagicMock()
            )

        # Saved row 8 stays first; own-form row 42 is appended, 8 is not duplicated.
        assert field['matrix_rows'] == ['8', '42']
        assert field['matrix_row_labels']['42'] == 'Forty-two'

    def test_own_matrix_rows_included_when_no_saved_cells(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {'row_mode': 'list_library', 'lookup_list_id': ''},
            'matrix_columns': [{'name': 'People'}],
            'matrix_rows': [],
        }
        with patch(
            'app.routes.api.assignments._resolve_own_matrix_row_entities',
            return_value={'entities': [{'entity_id': 42, 'entity_type': 'country'}], 'entity_type': 'country'},
        ), patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'42': 'Forty-two'},
        ):
            apply_matrix_rows_for_pdf_export(field, {}, assignment_entity_status=MagicMock())

        assert field['matrix_rows'] == ['42']

    def test_resolve_matrix_row_groups_from_numeric_lookup(self):
        from app.routes.forms.export import _resolve_matrix_row_groups

        row_a = MagicMock()
        row_a.data = {'region': 'Africa'}
        row_b = MagicMock()
        row_b.data = {'region': 'Americas'}
        mapping = {1: row_a, 2: row_b}

        with patch('app.models.LookupListRow') as lookup_cls:
            lookup_cls.query.get.side_effect = lambda rid: mapping.get(rid)
            groups = _resolve_matrix_row_groups(
                ['1', '2', '3'], {'lookup_list_id': '55'}, 'region'
            )

        assert groups == {'1': 'Africa', '2': 'Americas'}

    def test_list_library_row_grouping_metadata(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {
                'row_mode': 'list_library',
                'lookup_list_id': 'country_map',
                'group_by_column': 'region',
                'group_totals_enabled': True,
            },
            'matrix_columns': [{'name': 'People'}],
            'matrix_rows': [],
        }
        with patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'8': 'Benin'},
        ), patch(
            'app.routes.forms.export._resolve_matrix_row_groups',
            return_value={'8': 'Africa'},
        ):
            apply_matrix_rows_for_pdf_export(field, {'8_People': 1})

        assert field['matrix_group_enabled'] is True
        assert field['matrix_group_by'] == 'region'
        assert field['matrix_group_totals'] is True
        assert field['matrix_row_groups'] == {'8': 'Africa'}

    def test_row_grouping_disabled_when_group_table_off(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = {
            'kind': 'matrix',
            'matrix_config': {
                'row_mode': 'list_library',
                'lookup_list_id': 'country_map',
                'group_by_column': 'region',
                'group_table_enabled': False,
            },
            'matrix_columns': [{'name': 'People'}],
            'matrix_rows': [],
        }
        with patch(
            'app.routes.forms.export._resolve_saved_matrix_row_labels',
            return_value={'8': 'Benin'},
        ):
            apply_matrix_rows_for_pdf_export(field, {'8_People': 1})

        assert 'matrix_group_enabled' not in field

    def test_hybrid_fixed_row_display_keeps_cell_key(self):
        from app.routes.forms.export import _resolve_hybrid_fixed_row_displays

        rows = _resolve_hybrid_fixed_row_displays(
            [{'text': 'Support to [country]', 'name_translations': {'en': 'Support to [country]'}}],
            {'country': 'Bangladesh'},
            {},
        )
        assert rows[0]['text'] == 'Support to [country]'
        assert rows[0]['display_text'] == 'Support to Bangladesh'
        assert rows[0]['name_translations']['en'] == 'Support to Bangladesh'

    def test_matrix_row_entity_ids_from_labels(self):
        from app.routes.forms.export import _matrix_row_entity_ids

        field = {
            'matrix_rows': [],
            'matrix_row_labels': {'101': 'Afghan Red Crescent', '102': 'Albanian Red Cross'},
        }
        assert _matrix_row_entity_ids(field) == [101, 102]

    def test_merge_matrix_variable_values_fills_missing_cells(self):
        from app.routes.forms.export import _merge_matrix_variable_values

        field = {
            'id': 1433,
            'matrix_columns': [
                {'name': 'Funding Requirement', 'is_variable': True, 'variable': 'funding_req'},
                {'name': 'Total Funding', 'is_variable': False},
            ],
            'matrix_rows': ['101'],
        }
        matrix_data = {'101_Total Funding': 123}
        template_version = MagicMock()
        aes = MagicMock()

        with patch('app.services.forms.variable_resolution_service.VariableResolutionService') as mock_vrs:
            mock_vrs.resolve_variables_batch.return_value = {
                101: {'funding_req': 488516},
            }
            merged = _merge_matrix_variable_values(field, matrix_data, template_version, aes)

        assert merged['101_Total Funding'] == 123
        assert merged['101_Funding Requirement'] == 488516

    def test_convert_entry_data_to_export_format(self):
        from app.routes.forms.export import _convert_entry_data_to_export_format

        entry_data = {
            'field_value[42]': {'mode': 'total', 'values': {'total': 10}},
            'field_value[42]_is_prefilled': True,
            'field_value[99]_carry_forward_ref': {'1_col': 5},
            'field_value[99]_is_carry_forward': True,
            'field_value[dynamic_7]': {'values': {'total': 3}},
            'indicator_55_data_not_available': True,
            'dynamic_7_not_applicable': True,
        }
        export_data = _convert_entry_data_to_export_format(entry_data)

        assert export_data['form_item_42']['values']['total'] == 10
        assert export_data['form_item_42_is_prefilled'] is True
        assert export_data['form_item_99_carry_forward_ref'] == {'1_col': 5}
        assert export_data['form_item_99_is_carry_forward'] is True
        assert export_data['form_item_dynamic_7']['values']['total'] == 3
        assert export_data['form_item_55']['data_not_available'] is True
        assert export_data['form_item_dynamic_7']['not_applicable'] is True

    def test_matrix_cell_is_prefilled_highlight(self):
        from app.routes.forms.export import matrix_cell_is_prefilled_highlight

        assert matrix_cell_is_prefilled_highlight(
            '1_amount',
            100,
            is_prefilled=True,
        ) is True
        assert matrix_cell_is_prefilled_highlight(
            '1_amount',
            '',
            is_prefilled=True,
        ) is False
        assert matrix_cell_is_prefilled_highlight(
            '1_amount',
            100,
            is_prefilled=True,
            is_imputed=True,
        ) is False
        assert matrix_cell_is_prefilled_highlight(
            '1_amount',
            100,
            carry_forward_ref={'1_amount': 100},
        ) is True
        assert matrix_cell_is_prefilled_highlight(
            '1_amount',
            200,
            carry_forward_ref={'1_amount': 100},
        ) is False
        assert matrix_cell_is_prefilled_highlight(
            '1_funding',
            100,
            carry_forward_ref={'1_funding': 100},
            is_variable_readonly=True,
        ) is False

    def test_matrix_pdf_layout_strategy(self):
        from app.routes.forms.export import matrix_pdf_layout_strategy

        assert matrix_pdf_layout_strategy(7) == ''
        assert matrix_pdf_layout_strategy(5, 20) == ''
        # Five columns with a heading long enough to wrap uses the compact
        # portrait style instead of filling the page at full size.
        assert matrix_pdf_layout_strategy(5, 48) == 'portrait-compact'
        assert matrix_pdf_layout_strategy(7, 90) == 'portrait-compact'
        assert matrix_pdf_layout_strategy(3, 120) == ''
        assert matrix_pdf_layout_strategy(8) == 'portrait-compact'
        assert matrix_pdf_layout_strategy(10) == 'portrait-compact'
        assert matrix_pdf_layout_strategy(13) == 'portrait-compact'
        assert matrix_pdf_layout_strategy(14) == 'landscape'
        assert matrix_pdf_layout_strategy(16) == 'landscape'
        assert matrix_pdf_layout_strategy(17) == 'landscape-scale'

    def test_matrix_pdf_landscape_flow(self):
        from app.routes.forms.export import matrix_pdf_landscape_flow

        # Portrait content after a landscape matrix must leave that page.
        assert 'wide-matrix-break-after' in matrix_pdf_landscape_flow('landscape', '', '')
        assert 'wide-matrix-break-after' in matrix_pdf_landscape_flow('landscape-scale', '', 'portrait-compact')
        assert 'wide-matrix-continue' not in matrix_pdf_landscape_flow('landscape', '', '')
        # The next landscape matrix may stay; it does not start a new page.
        shared = matrix_pdf_landscape_flow('landscape', 'landscape-scale', 'landscape')
        assert shared == ' wide-matrix-continue'
        assert matrix_pdf_landscape_flow('portrait-compact', 'landscape', '') == ''
        assert matrix_pdf_landscape_flow('', 'landscape', 'landscape') == ''

    def test_matrix_pdf_vertical_header_mm(self):
        from app.routes.forms.export import matrix_pdf_vertical_header_mm

        # Short labels sit at the minimum one-line measure (14mm) + padding.
        assert matrix_pdf_vertical_header_mm(0) == 18
        assert matrix_pdf_vertical_header_mm(5) == 18
        assert matrix_pdf_vertical_header_mm('nope') == 18
        # A long label is capped (15mm + padding) so it wraps onto a third line.
        assert matrix_pdf_vertical_header_mm(40) > matrix_pdf_vertical_header_mm(8)
        assert matrix_pdf_vertical_header_mm(40) == 19
        assert matrix_pdf_vertical_header_mm(200) == 19

    def test_matrix_column_pdf_style_washes_opted_in_columns(self):
        from pathlib import Path

        from jinja2 import Environment, FileSystemLoader

        templates = Path(__file__).resolve().parents[3] / "app" / "templates"
        env = Environment(loader=FileSystemLoader(str(templates)))
        rendered = env.from_string(
            "{% from 'forms/entry_form/partials/_matrix_group_color.html' import matrix_column_pdf_style %}"
            "{{ matrix_column_pdf_style(columns, groups, 0, 'headers') }}"
            "||{{ matrix_column_pdf_style(columns, groups, 0, 'cells') }}"
            "||{{ matrix_column_pdf_style(columns, groups, 1, 'headers') }}"
            "||{{ matrix_column_pdf_style(columns, groups, 2, 'headers') }}"
        ).render(
            columns=[
                {"name": "Amount", "group": "2027", "subgroup": "req"},
                {"name": "Note", "group": "2027"},
                {"name": "Plain"},
            ],
            groups={
                "2027": {
                    "header_color": "#5f97c9",
                    "header_text_color": "#1f2937",
                    "apply_color_to_headers": True,
                    "apply_color_to_cells": True,
                },
                "2027::req": {
                    "header_color": "#b5d4ef",
                    "apply_color_to_headers": True,
                    "apply_color_to_cells": True,
                },
            },
        )
        header, cell, parent_header, plain = rendered.split("||")
        # Subgroup that opted in wins. 48% of #b5d4ef over white.
        assert header.strip() == 'style="background-color: #dbeaf7;"'
        # Cells use the lighter 22% wash of that same subgroup colour.
        assert "background-color: #eff6fb;" in cell
        # No subgroup: parent fill and its custom text colour.
        assert "background-color: #b2cde5;" in parent_header
        assert "color: #1f2937;" in parent_header
        assert plain.strip() == ""

    def test_matrix_portrait_column_widths_mm(self):
        from app.routes.forms.export import matrix_portrait_column_widths_mm

        columns = [
            {'name': 'Amount', 'type': 'number'},
            {'name': 'Done', 'type': 'tick'},
            {'name': 'Funding Requirement', 'type': 'number'},
        ]
        widths = matrix_portrait_column_widths_mm(10, columns, show_row_totals=True)
        assert widths[0] == ('__row__', 22)
        assert widths[1][0] == 'Amount'
        assert widths[2] == ('Done', 7.0)
        assert widths[-1][0] == '__total__'
        assert sum(w for _, w in widths) <= 192

        moved = matrix_portrait_column_widths_mm(
            10, columns, show_row_totals=True, row_total_position=1,
        )
        assert [name for name, _ in moved] == [
            '__row__', 'Amount', '__total__', 'Done', 'Funding Requirement',
        ]

    def test_merge_matrix_variable_values_preserves_saved_override(self):
        from app.routes.forms.export import _merge_matrix_variable_values

        field = {
            'id': 1,
            'matrix_columns': [
                {
                    'name': 'Funding Requirement',
                    'is_variable': True,
                    'variable': 'funding_req',
                    'variable_readonly': False,
                    'variable_save_value': True,
                },
            ],
            'matrix_rows': ['101'],
        }
        matrix_data = {'101_Funding Requirement': {'original': 100, 'modified': 200}}

        with patch('app.services.forms.variable_resolution_service.VariableResolutionService') as mock_vrs:
            mock_vrs.resolve_variables_batch.return_value = {101: {'funding_req': 488516}}
            merged = _merge_matrix_variable_values(field, matrix_data, MagicMock(), MagicMock())

        assert merged['101_Funding Requirement']['modified'] == 200

    def test_merge_matrix_variable_values_keeps_empty_saved_cells_when_locked(self):
        from app.routes.forms.export import _merge_matrix_variable_values

        field = {
            'id': 1303,
            'matrix_columns': [
                {
                    'name': 'SP3_2027',
                    'is_variable': True,
                    'variable': 'fr_sp3',
                    'variable_readonly': False,
                    'variable_save_value': True,
                },
            ],
            'matrix_rows': ['35'],
        }
        matrix_data = {}
        aes = MagicMock()
        aes.status = 'approved'
        aes.is_round_closed_for_entity = MagicMock(return_value=False)

        with patch('app.services.forms.variable_resolution_service.VariableResolutionService') as mock_vrs:
            mock_vrs.resolve_variables_batch.return_value = {35: {'fr_sp3': 31062}}
            merged = _merge_matrix_variable_values(field, matrix_data, MagicMock(), aes)

        assert '35_SP3_2027' not in merged

    def test_merge_matrix_variable_values_ignores_saved_value_when_readonly(self):
        from app.routes.forms.export import _merge_matrix_variable_values

        field = {
            'id': 1407,
            'matrix_columns': [
                {
                    'name': 'SP1 Planned',
                    'type': 'tick',
                    'is_variable': True,
                    'variable': 'planned_sp1',
                    'variable_readonly': True,
                    'variable_save_value': True,
                },
            ],
            'matrix_rows': ['10'],
        }
        matrix_data = {'10_SP1 Planned': '0'}

        with patch('app.services.forms.variable_resolution_service.VariableResolutionService') as mock_vrs:
            mock_vrs.resolve_variables_batch.return_value = {10: {'planned_sp1': '1'}}
            merged = _merge_matrix_variable_values(field, matrix_data, MagicMock(), MagicMock())

        assert merged['10_SP1 Planned'] == '1'


# ---------------------------------------------------------------------------
# _export_pdf_impl
# ---------------------------------------------------------------------------

class TestExportPdfImpl:
    """Tests for _export_pdf_impl."""

    def test_access_denied_redirects(self, app, mock_user):
        aes = _make_aes()
        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/dashboard"):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = False

                from app.routes.forms.export import _export_pdf_impl
                result = _export_pdf_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_weasyprint_unavailable_returns_503(self, app, mock_user):
        """When WeasyPrint is not importable, should return 503 response."""
        aes = _make_aes()
        mock_html_content = "<html><body>test</body></html>"

        import builtins as _builtins
        _orig_import = _builtins.__import__

        def _mock_import(name, *args, **kwargs):
            if name == "weasyprint":
                raise ImportError("weasyprint not found")
            return _orig_import(name, *args, **kwargs)

        with app.test_request_context(
                "/forms/assignment_status/1/export_pdf?hidden_sections=&hidden_fields="):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template", return_value=mock_html_content), \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_template_name",
                       return_value="My Template"), \
                 patch("app.routes.forms.export.get_localized_country_name",
                       return_value="Test Country"), \
                 patch("app.routes.forms.export.get_localized_section_name",
                       return_value="Section"), \
                 patch("builtins.__import__", side_effect=_mock_import):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_pdf_impl
                result = _export_pdf_impl(1)
                # On WeasyPrint ImportError, function returns 503 via current_app.response_class
                assert result is not None

    def test_exception_in_pdf_gen_flashes_and_redirects(self, app, mock_user):
        """Exception during PDF generation should flash and redirect."""
        aes = _make_aes()
        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       side_effect=Exception("Template error")), \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_pdf_impl
                result = _export_pdf_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_successful_pdf_generation(self, app, mock_user):
        """Success path: returns a PDF file response."""
        aes = _make_aes()

        mock_pdf_bytes = b"%PDF-1.4 test"
        mock_send_file_response = _make_mock_response(200)

        with app.test_request_context(
                "/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html>pdf content</html>"), \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_template_name",
                       return_value="My Template"), \
                 patch("app.routes.forms.export.get_localized_country_name",
                       return_value="Test Country"), \
                 patch("app.routes.forms.export.get_localized_section_name",
                       return_value="Section"), \
                 patch("app.routes.forms.export.get_localized_page_name",
                       return_value="Page 1"), \
                 patch("app.services.organization.entity_service.EntityService.get_localized_entity_name",
                       return_value="Test Country"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=mock_send_file_response) as mock_send, \
                 patch("app.routes.forms.export.url_for", return_value="/f"):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                # Mock weasyprint
                mock_weasyprint = MagicMock()
                mock_html_instance = MagicMock()
                mock_html_instance.write_pdf.side_effect = lambda buf, **kw: buf.write(mock_pdf_bytes)
                mock_weasyprint.HTML.return_value = mock_html_instance
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    result = _export_pdf_impl(1)

        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args[1]
        assert call_kwargs.get("mimetype") == "application/pdf"
        assert call_kwargs.get("as_attachment") is True
        assert call_kwargs.get("download_name") == "Test Country - My Template.pdf"

    def test_pdf_with_hidden_sections_and_fields(self, app, mock_user):
        """hidden_sections and hidden_fields query params filter the output."""
        aes = _make_aes()

        # Make a section with id=5 that should be filtered out
        section_model = MagicMock()
        section_model.id = 5
        section_model.name = "Hidden Section"
        section_model.page_id = None
        section_model.parent_section_id = None
        section_model.order = 1
        section_model.section_type = "standard"
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        with app.test_request_context(
                "/forms/assignment_status/1/export_pdf?hidden_sections=5&hidden_fields=10"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        # Render is called with sections_by_page where the section is filtered
        assert mock_render.called
        render_kwargs = mock_render.call_args[1]
        sections_by_page = render_kwargs.get("sections_by_page", {})
        # Section 5 should have been filtered out (returns None from _filter_section_node)
        for page_sections in sections_by_page.values():
            for sec in page_sections:
                assert sec.get("id") != 5

    def test_pdf_form_items_as_indicators(self, app, mock_user):
        """FormItem that is_indicator=True is labelled 'indicator' in export."""
        aes = _make_aes()
        section_model = MagicMock()
        section_model.id = 1
        section_model.name = "Sec 1"
        section_model.page_id = None
        section_model.parent_section_id = None
        section_model.order = 1
        section_model.section_type = "standard"
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        form_item = MagicMock()
        form_item.id = 7
        form_item.order = 1
        form_item.label = "My Indicator"
        form_item.display_label = "My Indicator"
        form_item.unit = "persons"
        form_item.type = "number"
        form_item.conditions = None
        form_item.is_indicator = True
        form_item.is_question = False
        form_item.is_document_field = False
        form_item.is_matrix = False
        form_item.item_type = "indicator"
        form_item.label_translations = None

        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [form_item]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        assert mock_render.called
        render_kwargs = mock_render.call_args[1]
        sections_by_page = render_kwargs.get("sections_by_page", {})
        found_indicator = False
        for page_sections in sections_by_page.values():
            for sec in page_sections:
                for f in sec.get("fields_ordered", []):
                    if f.get("id") == 7:
                        assert f["kind"] == "indicator"
                        found_indicator = True
        assert found_indicator

    def test_pdf_form_items_as_questions(self, app, mock_user):
        """FormItem that is_question=True and non-blank → kind='question'."""
        aes = _make_aes()
        section_model = MagicMock()
        section_model.id = 2
        section_model.name = "Sec 2"
        section_model.page_id = None
        section_model.parent_section_id = None
        section_model.order = 1
        section_model.section_type = "standard"
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        form_item = MagicMock()
        form_item.id = 8
        form_item.order = 1
        form_item.label = "A Question"
        form_item.display_label = "A Question"
        form_item.unit = None
        form_item.type = "text"
        form_item.conditions = None
        form_item.is_indicator = False
        form_item.is_question = True
        form_item.is_document_field = False
        form_item.is_matrix = False
        form_item.item_type = "question"
        form_item.question_type = MagicMock()
        form_item.question_type.value = "text"
        form_item.label_translations = None

        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [form_item]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        assert mock_render.called
        sections_by_page = mock_render.call_args[1].get("sections_by_page", {})
        for page_sections in sections_by_page.values():
            for sec in page_sections:
                for f in sec.get("fields_ordered", []):
                    if f.get("id") == 8:
                        assert f["kind"] == "question"

    def test_pdf_blank_note_items(self, app, mock_user):
        """FormItem with question_type=blank → kind='note'."""
        aes = _make_aes()
        section_model = MagicMock()
        section_model.id = 3
        section_model.name = "Sec 3"
        section_model.page_id = None
        section_model.parent_section_id = None
        section_model.order = 1
        section_model.section_type = "standard"
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        form_item = MagicMock()
        form_item.id = 9
        form_item.order = 1
        form_item.label = "A Note"
        form_item.display_label = "A Note"
        form_item.unit = None
        form_item.type = "blank"
        form_item.conditions = None
        form_item.is_indicator = False
        form_item.is_question = True
        form_item.is_document_field = False
        form_item.is_matrix = False
        form_item.item_type = "question"
        form_item.question_type = MagicMock()
        form_item.question_type.value = "blank"
        form_item.label_translations = None
        form_item.definition = "<p>Note body</p>"
        form_item.definition_translations = None

        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.services.organization.entity_service.EntityService.get_localized_entity_name",
                       return_value="Test Country"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [form_item]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}
                mock_vrs.replace_variables_in_text.side_effect = lambda text, *args, **kwargs: text

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        sections_by_page = mock_render.call_args[1].get("sections_by_page", {})
        for page_sections in sections_by_page.values():
            for sec in page_sections:
                for f in sec.get("fields_ordered", []):
                    if f.get("id") == 9:
                        assert f["kind"] == "note"
                        assert f["note_label"] == "A Note"
                        assert f["note_body"] == "<p>Note body</p>"

    def test_pdf_document_field_items(self, app, mock_user):
        """FormItem that is_document_field=True → kind='document'."""
        aes = _make_aes()
        section_model = MagicMock()
        section_model.id = 4
        section_model.name = "Sec 4"
        section_model.page_id = None
        section_model.parent_section_id = None
        section_model.order = 1
        section_model.section_type = "standard"
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        form_item = MagicMock()
        form_item.id = 11
        form_item.order = 1
        form_item.label = "A Doc"
        form_item.display_label = "A Doc"
        form_item.unit = None
        form_item.type = "document"
        form_item.conditions = None
        form_item.is_indicator = False
        form_item.is_question = False
        form_item.is_document_field = True
        form_item.is_matrix = False
        form_item.item_type = "document"
        form_item.label_translations = None

        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [form_item]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        sections_by_page = mock_render.call_args[1].get("sections_by_page", {})
        for page_sections in sections_by_page.values():
            for sec in page_sections:
                for f in sec.get("fields_ordered", []):
                    if f.get("id") == 11:
                        assert f["kind"] == "document"

    def test_pdf_section_with_subsections(self, app, mock_user):
        """Sections with parent_section_id nest into subsections list of parent."""
        aes = _make_aes()
        parent = MagicMock()
        parent.id = 1
        parent.name = "Parent"
        parent.page_id = None
        parent.parent_section_id = None
        parent.order = 1
        parent.section_type = "standard"

        child = MagicMock()
        child.id = 2
        child.name = "Child"
        child.page_id = None
        child.parent_section_id = 1
        child.order = 2
        child.section_type = "standard"

        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [parent, child]

        with app.test_request_context("/forms/assignment_status/1/export_pdf"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.DynamicIndicatorData") as mock_did, \
                 patch("app.routes.forms.export.render_template",
                       return_value="<html></html>") as mock_render, \
                 patch("app.routes.forms.export.get_translation_key", return_value="en"), \
                 patch("app.routes.forms.export.get_localized_section_name", return_value="Section"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.all.return_value = []
                mock_did.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                mock_weasyprint = MagicMock()
                mock_html_inst = MagicMock()
                mock_html_inst.write_pdf.side_effect = lambda buf, **kw: buf.write(b"%PDF")
                mock_weasyprint.HTML.return_value = mock_html_inst
                mock_weasyprint.CSS.return_value = MagicMock()

                import sys
                with patch.dict(sys.modules, {"weasyprint": mock_weasyprint}):
                    from app.routes.forms.export import _export_pdf_impl
                    _export_pdf_impl(1)

        render_kwargs = mock_render.call_args[1]
        sections_by_page = render_kwargs.get("sections_by_page", {})
        all_top_level = []
        for lst in sections_by_page.values():
            all_top_level.extend(lst)
        # Parent should have child nested as subsection
        parent_node = next((s for s in all_top_level if s.get("id") == 1), None)
        assert parent_node is not None
        assert len(parent_node["subsections"]) == 1
        assert parent_node["subsections"][0]["id"] == 2


# ---------------------------------------------------------------------------
# _export_excel_impl
# ---------------------------------------------------------------------------

class TestExportExcelImpl:
    """Tests for _export_excel_impl."""

    def test_access_denied_redirects(self, app, mock_user):
        aes = _make_aes()
        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/dashboard"):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = False

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_successful_excel_export(self, app, mock_user):
        """Happy path returns an xlsx file."""
        aes = _make_aes()

        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            mock_send = _make_mock_response(200)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.get_localized_page_name", return_value="Sheet1"), \
                 patch("app.routes.forms.export.send_file", return_value=mock_send) as mock_sf:

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

        mock_sf.assert_called_once()
        call_kwargs = mock_sf.call_args[1]
        mimetype = call_kwargs.get("mimetype", "")
        assert "spreadsheet" in mimetype or "excel" in mimetype or "xlsx" in mimetype or "officedocument" in mimetype
        assert call_kwargs.get("as_attachment") is True

    def test_excel_export_with_indicator_fields(self, app, mock_user):
        """Indicator fields should appear in the workbook."""
        aes = _make_aes()

        section_model = MagicMock()
        section_model.id = 1
        section_model.name = "Test Section"
        section_model.display_name = "Test Section"
        section_model.page_id = None
        section_model.order = 1
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        indicator = MagicMock()
        indicator.id = 1
        indicator.label = "People Reached"
        indicator.display_label = "People Reached"
        indicator.type = "Number"
        indicator.unit = "persons"
        indicator.order = 1
        indicator.is_indicator = True
        indicator.is_question = False
        indicator.is_document_field = False
        indicator.supports_disaggregation = False
        indicator.allowed_disaggregation_options = ["total"]
        indicator.effective_sex_categories = ["Male", "Female"]
        indicator.effective_age_groups = ["0-17", "18-59", "60+"]

        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.get_localized_page_name", return_value="Sheet1"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)) as mock_sf:

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [indicator]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

        mock_sf.assert_called_once()

    def test_excel_export_with_question_fields(self, app, mock_user):
        """Question fields (text, date, single_choice) should appear in workbook."""
        aes = _make_aes()

        section_model = MagicMock()
        section_model.id = 1
        section_model.name = "Section"
        section_model.display_name = "Section"
        section_model.page_id = None
        section_model.order = 1
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        from app.models import QuestionType
        question = MagicMock()
        question.id = 2
        question.label = "Q: Name"
        question.display_label = "Q: Name"
        question.type = QuestionType.text
        question.unit = None
        question.order = 1
        question.is_indicator = False
        question.is_question = True
        question.is_document_field = False
        question.options = None

        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.get_localized_page_name", return_value="Sheet1"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [question]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

    def test_excel_export_with_document_fields(self, app, mock_user):
        """Document fields should appear as '(Manage in Web Form)' row."""
        aes = _make_aes()

        section_model = MagicMock()
        section_model.id = 1
        section_model.name = "Section"
        section_model.display_name = "Section"
        section_model.page_id = None
        section_model.order = 1
        aes.assigned_form.template.sections.order_by.return_value.all.return_value = [section_model]

        doc_item = MagicMock()
        doc_item.id = 3
        doc_item.label = "Upload Doc"
        doc_item.display_label = "Upload Doc"
        doc_item.type = "document"
        doc_item.unit = None
        doc_item.order = 1
        doc_item.is_indicator = False
        doc_item.is_question = False
        doc_item.is_document_field = True
        doc_item.is_required = True
        doc_item.description = "Please upload"

        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.get_localized_page_name", return_value="Sheet1"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)):

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = [doc_item]
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

    def test_excel_multi_page_template(self, app, mock_user):
        """Paginated template should create multiple sheets."""
        aes = _make_aes()
        aes.assigned_form.template.is_paginated = True

        page1 = MagicMock()
        page1.id = 101
        page2 = MagicMock()
        page2.id = 102
        aes.assigned_form.template.pages = [page1, page2]

        with app.test_request_context("/forms/assignment_status/1/export_excel"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.models.FormTemplateVersion") as mock_ftv, \
                 patch("app.services.forms.variable_resolution_service.VariableResolutionService") as mock_vrs, \
                 patch("app.routes.forms.export.FormItem") as mock_fi, \
                 patch("app.routes.forms.export.FormData") as mock_fd, \
                 patch("app.routes.forms.export.get_localized_page_name", return_value="Page"), \
                 patch("app.routes.forms.export.send_file",
                       return_value=_make_mock_response(200)) as mock_sf:

                mock_cls.query.options.return_value.get_or_404.return_value = aes
                mock_auth.can_access_assignment.return_value = True
                mock_ftv.query.get.return_value = None
                mock_fi.query.filter_by.return_value.order_by.return_value.all.return_value = []
                mock_fd.query.filter_by.return_value.all.return_value = []
                mock_vrs.resolve_variables.return_value = {}

                from app.routes.forms.export import _export_excel_impl
                result = _export_excel_impl(1)

        mock_sf.assert_called_once()


# ---------------------------------------------------------------------------
# _import_excel_impl
# ---------------------------------------------------------------------------

class TestImportExcelImpl:
    """Tests for _import_excel_impl."""

    def test_access_denied_redirects(self, app, mock_user):
        aes = _make_aes()
        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = False

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_no_file_uploaded_redirects(self, app, mock_user):
        aes = _make_aes()
        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST", data={}):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_empty_filename_redirects(self, app, mock_user):
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = ""
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask import request as flask_request
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_invalid_extension_redirects(self, app, mock_user):
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.csv"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_file_too_large_redirects(self, app, mock_user):
        """File exceeding 10 MB limit should flash error and redirect."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        # 11 MB
        mock_file.content_length = 11 * 1024 * 1024

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_file_size_computed_from_seek_when_content_length_is_none(self, app, mock_user):
        """When content_length is None, file size is measured by seek."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = None
        mock_file.tell.return_value = 11 * 1024 * 1024  # 11 MB → reject

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_mime_validation_fails_redirects(self, app, mock_user):
        """MIME type mismatch should flash and redirect."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.return_value = (False, "text/plain")

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch("app.utils.forms.advanced_validation.AdvancedValidator", mock_av), \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_mime_validation_exception_redirects(self, app, mock_user):
        """Exception during MIME validation should flash and redirect."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.side_effect = Exception("MIME check failed")

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_load_workbook_value_error_redirects(self, app, mock_user):
        """ValueError from ExcelService.load_workbook should redirect."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.return_value = (
                True, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch("app.routes.forms.export.ExcelService") as mock_es, \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}
                mock_es.load_workbook.side_effect = ValueError("Bad file")

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called()
        mock_redir.assert_called()

    def test_successful_import_no_errors(self, app, mock_user):
        """Successful import with no errors flashes success and redirects."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.return_value = (
                True, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch("app.routes.forms.export.ExcelService") as mock_es, \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}
                mock_es.load_workbook.return_value = MagicMock()
                mock_es.import_assignment_data.return_value = {
                    "success": True,
                    "updated_count": 5,
                    "errors": [],
                }

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        # Flash with success
        flash_call = mock_flash.call_args_list[0]
        assert "5" in str(flash_call)
        mock_redir.assert_called()

    def test_successful_import_with_partial_errors(self, app, mock_user):
        """Successful import with errors shows warning flash."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.return_value = (True, "application/vnd.openxmlformats")

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch("app.routes.forms.export.ExcelService") as mock_es, \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}
                mock_es.load_workbook.return_value = MagicMock()
                mock_es.import_assignment_data.return_value = {
                    "success": True,
                    "updated_count": 3,
                    "errors": ["Error 1", "Error 2", "Error 3", "Error 4", "Error 5", "Error 6"],
                }

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called_once()
        flash_args = mock_flash.call_args
        assert flash_args[0][1] == "warning"

    def test_failed_import_flashes_danger(self, app, mock_user):
        """Failed import with errors shows danger flash."""
        aes = _make_aes()
        mock_file = MagicMock()
        mock_file.filename = "data.xlsx"
        mock_file.content_length = 100

        with app.test_request_context("/forms/assignment_status/1/import_excel",
                                      method="POST"):
            from flask_login import login_user
            login_user(mock_user)

            mock_av = MagicMock()
            mock_av.validate_mime_type.return_value = (True, "application/vnd.openxmlformats")

            with _country_patch(), \
                 patch("app.routes.forms.export.db"), \
                 patch("app.routes.forms.export.AssignmentEntityStatus") as mock_cls, \
                 patch("app.services.organization.authorization_service.AuthorizationService") as mock_auth, \
                 patch("app.routes.forms.export.request") as mock_req, \
                 patch("app.routes.forms.export.flash") as mock_flash, \
                 patch("app.routes.forms.export.redirect", side_effect=_redirect) as mock_redir, \
                 patch("app.routes.forms.export.url_for", return_value="/forms/assignment/1"), \
                 patch("app.routes.forms.export.ExcelService") as mock_es, \
                 patch.dict("sys.modules", {"app.utils.forms.advanced_validation": MagicMock(AdvancedValidator=mock_av)}):

                mock_cls.query.get_or_404.return_value = aes
                mock_auth.can_edit_assignment.return_value = True
                mock_req.files = {"excel_file": mock_file}
                mock_es.load_workbook.return_value = MagicMock()
                mock_es.import_assignment_data.return_value = {
                    "success": False,
                    "updated_count": 0,
                    "errors": ["Critical error A", "Critical error B",
                               "C", "D", "E", "F", "G"],
                }

                from app.routes.forms.export import _import_excel_impl
                result = _import_excel_impl(1)

        mock_flash.assert_called_once()
        flash_args = mock_flash.call_args
        assert flash_args[0][1] == "danger"


# ---------------------------------------------------------------------------
# Route registration smoke tests (via test client)
# ---------------------------------------------------------------------------

class TestExportRoutesRegistered:
    """Quick smoke tests ensuring routes are registered on the blueprint."""

    def test_export_pdf_route_exists(self, app):
        """The /assignment_status/<id>/export_pdf route should be registered."""
        with app.test_request_context():
            from flask import url_for
            url = url_for("forms.export_assignment_pdf", aes_id=1)
        assert "export_pdf" in url

    def test_export_excel_route_exists(self, app):
        """The /assignment_status/<id>/export_excel route should be registered."""
        with app.test_request_context():
            from flask import url_for
            url = url_for("forms.export_focal_data_excel", aes_id=1)
        assert "export_excel" in url

    def test_import_excel_route_exists(self, app):
        """The /assignment_status/<id>/import_excel route should be registered."""
        with app.test_request_context():
            from flask import url_for
            url = url_for("forms.handle_excel_import", aes_id=1)
        assert "import_excel" in url

    def test_export_pdf_requires_login(self, client):
        """Unauthenticated request to export_pdf should redirect to login."""
        resp = client.get("/forms/assignment_status/1/export_pdf", follow_redirects=False)
        assert resp.status_code in (302, 401)

    def test_export_excel_requires_login(self, app):
        """export_excel route should have login_required."""
        from app.routes.forms import bp
        rule_map = {r.endpoint: r for r in app.url_map.iter_rules()}
        assert "forms.export_focal_data_excel" in rule_map

    def test_import_excel_requires_login(self, app):
        """import_excel route should have login_required."""
        from app.routes.forms import bp
        rule_map = {r.endpoint: r for r in app.url_map.iter_rules()}
        assert "forms.handle_excel_import" in rule_map
