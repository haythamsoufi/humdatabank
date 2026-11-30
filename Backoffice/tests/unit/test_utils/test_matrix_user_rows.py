"""Matrix rows added in the entry form ("Add row") and text / dropdown columns.

Storage is the usual flat matrix dict: ``{rowId}_{column}`` cells plus the row name
under ``row_label|{rowId}``. Row ids are generated (``u`` + base-36 time + random),
never the name.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.utils.api.api_serialization import (
    MATRIX_USER_ROW_ID_RE,
    _build_matrix_long_rows_from_values,
    _is_matrix_metadata_key,
    build_matrix_cells_from_data_rows,
    enrich_matrix_cells,
    matrix_allows_user_rows,
    matrix_user_row_ids,
    matrix_user_row_labels,
    prune_stale_matrix_cell_keys,
    resolve_matrix_join_metadata,
)
from app.utils.forms.matrix_calculation import (
    cell_formula_input,
    column_counts_toward_row_total,
    evaluate_matrix_row,
    is_matrix_text_column,
    matrix_has_numeric_columns,
)

# Ids as user-rows.js generates them: they sort in creation order.
ROW_A = 'u0loyw3v28iiii'
ROW_B = 'u0loyw3v293333'
ROW_C = 'u0loyw3v2awwww'

PARTNERS_CONFIG = {
    'type': 'matrix',
    'row_mode': 'manual',
    'allow_user_rows': True,
    'add_row_label': 'Add partner',
    'rows': [],
    'columns': [
        {'name': 'name', 'type': 'text', 'name_translations': {'en': 'Partner name'}},
        {'name': 'type', 'type': 'select', 'options': ['NGO', 'Government']},
    ],
    'show_row_totals': True,
    'show_column_totals': True,
}

MIXED_CONFIG = {
    'type': 'matrix',
    'row_mode': 'manual',
    'allow_user_rows': True,
    'rows': [{'text': 'Fixed row'}],
    'columns': [
        {'name': 'name', 'type': 'text'},
        {'name': 'people', 'type': 'number_whole'},
        {'name': 'share', 'type': 'calculated',
         'calculation': {'operation': 'sum', 'sources': ['name', 'people'], 'formula': 'SUM(name, people)'}},
    ],
    'show_row_totals': True,
    'show_column_totals': True,
}


@pytest.mark.unit
class TestTextColumns:
    def test_text_and_select_columns_never_count_toward_totals(self):
        assert column_counts_toward_row_total({'name': 'a', 'type': 'text'}) is False
        assert column_counts_toward_row_total({'name': 'a', 'type': 'select'}) is False
        assert column_counts_toward_row_total({'name': 'a', 'type': 'text', 'include_in_row_total': True}) is False
        assert column_counts_toward_row_total({'name': 'a', 'type': 'number_whole'}) is True

    def test_text_cells_are_blank_in_formulas(self):
        results = evaluate_matrix_row(MIXED_CONFIG['columns'], {'name': '2024', 'people': 3})
        assert results['share'].value == 3.0
        assert cell_formula_input('12', 'select') is not None  # the blank sentinel, not 12
        assert cell_formula_input('12', 'select') != 12.0

    def test_numeric_column_detection(self):
        assert is_matrix_text_column({'type': 'Select'})
        assert not is_matrix_text_column({'type': 'tick'})
        assert matrix_has_numeric_columns(PARTNERS_CONFIG) is False
        assert matrix_has_numeric_columns(MIXED_CONFIG['columns']) is True
        assert matrix_has_numeric_columns([]) is True


@pytest.mark.unit
class TestUserRowKeys:
    def test_row_label_keys_are_metadata(self):
        assert _is_matrix_metadata_key(f'row_label|{ROW_A}')
        assert not _is_matrix_metadata_key(f'{ROW_A}_name')

    def test_allow_user_rows_flag_is_manual_only(self):
        assert matrix_allows_user_rows(PARTNERS_CONFIG)
        assert matrix_allows_user_rows({'allow_user_rows': 'true'})
        assert not matrix_allows_user_rows({'allow_user_rows': False})
        assert not matrix_allows_user_rows({**PARTNERS_CONFIG, 'row_mode': 'hybrid'})
        assert not matrix_allows_user_rows(None)

    def test_generated_ids_match_the_shared_pattern(self):
        assert MATRIX_USER_ROW_ID_RE.match(ROW_A)
        assert not MATRIX_USER_ROW_ID_RE.match('Fixed row')
        assert not MATRIX_USER_ROW_ID_RE.match('u12')

    def test_labels_and_ids_in_creation_order(self):
        data = {
            f'{ROW_B}_name': 'Red Cross X',
            f'row_label|{ROW_C}': 'Third',
            f'row_label|{ROW_A}': '  Partner 1 ',
            f'{ROW_A}_type': 'NGO',
            'Fixed row_people': 4,
            'Stale row_people': 1,
            'col_header|name': 'x',
        }
        assert matrix_user_row_labels(data) == {ROW_C: 'Third', ROW_A: 'Partner 1'}
        rows = matrix_user_row_ids(data, ['name', 'type', 'people'], fixed_row_ids={'Fixed row'})
        # ROW_B has no name key but its generated id still identifies it.
        assert rows == [(ROW_A, 'Partner 1'), (ROW_B, ''), (ROW_C, 'Third')]

    def test_prune_keeps_row_labels_and_text_values(self):
        data = {
            f'{ROW_A}_name': 'Red Cross X',
            f'{ROW_A}_type': 'NGO',
            f'row_label|{ROW_A}': 'Partner 1',
            f'row_label|{ROW_B}': 'Named only',
            f'{ROW_A}_old_column': 'gone',
        }
        pruned = prune_stale_matrix_cell_keys(data, PARTNERS_CONFIG)
        assert pruned == {
            f'{ROW_A}_name': 'Red Cross X',
            f'{ROW_A}_type': 'NGO',
            f'row_label|{ROW_A}': 'Partner 1',
            f'row_label|{ROW_B}': 'Named only',
        }
        assert isinstance(pruned[f'{ROW_A}_name'], str)


@pytest.mark.unit
class TestUserRowsInApi:
    DATA = {
        f'{ROW_A}_name': 'Red Cross X',
        f'{ROW_A}_type': 'NGO',
        f'row_label|{ROW_A}': 'Partner 1',
        f'{ROW_B}_name': '2024',
        f'row_label|{ROW_B}': '',
        f'row_label|{ROW_C}': 'Named only',
    }

    def test_long_rows_carry_label_and_keep_strings(self):
        rows = _build_matrix_long_rows_from_values(self.DATA, PARTNERS_CONFIG)
        by_key = {(r['row_entity_id'], r['column_key']): r for r in rows}
        assert set(by_key) == {(ROW_A, 'name'), (ROW_A, 'type'), (ROW_B, 'name')}
        assert by_key[(ROW_A, 'name')]['value'] == 'Red Cross X'
        assert by_key[(ROW_B, 'name')]['value'] == '2024'  # never coerced to a number
        assert by_key[(ROW_A, 'name')]['row_entity_type'] == 'user'
        assert by_key[(ROW_A, 'name')]['row_entity_label'] == 'Partner 1'
        assert by_key[(ROW_B, 'name')]['row_entity_label'] == ''
        # Text-only matrix: no calculated totals even though totals are switched on.
        assert not any(r.get('is_calculated_total') for r in rows)
        # The row name is not a cell.
        assert not any(str(r['column_key']).startswith('label') for r in rows)

    def test_totals_ignore_text_columns(self):
        data = {
            'Fixed row_name': '2024',
            'Fixed row_people': 5,
            f'{ROW_A}_name': '7',
            f'{ROW_A}_people': 2,
            f'row_label|{ROW_A}': 'Added',
        }
        rows = _build_matrix_long_rows_from_values(data, MIXED_CONFIG)
        totals = [r for r in rows if r.get('is_calculated_total')]
        column_totals = {r['column_key']: r['value'] for r in totals if r['total_kind'] == 'column'}
        assert 'name' not in column_totals
        assert column_totals['people'] == 7
        row_totals = {r['row_entity_id']: r['value'] for r in totals if r['total_kind'] == 'row'}
        assert row_totals == {'Fixed row': 5, ROW_A: 2}
        grand = [r for r in totals if r['total_kind'] == 'grand']
        assert grand[0]['value'] == 7
        formula = {r['row_entity_id']: r for r in rows if r.get('is_formula')}
        assert formula[ROW_A]['value'] == 2.0
        assert formula[ROW_A]['row_entity_label'] == 'Added'

    def test_join_metadata_keeps_allow_user_rows(self):
        meta = resolve_matrix_join_metadata(PARTNERS_CONFIG)
        assert meta['allow_user_rows'] is True
        assert meta['row_entity_type'] == 'manual'

    def test_matrix_cells_and_enrich_use_the_typed_label(self):
        form_items = [{
            'id': 77,
            'label': 'Other partners',
            'matrix_config': resolve_matrix_join_metadata(PARTNERS_CONFIG),
        }]
        data_rows = [{
            'id': 500,
            'form_item_id': 77,
            'submission_type': 'public',
            'submission_id': 1,
            'disaggregation_data': {'mode': 'matrix', 'values': dict(self.DATA)},
        }]
        cells = build_matrix_cells_from_data_rows(data_rows, form_items)
        assert {c['row_entity_type'] for c in cells} == {'user'}
        enriched = enrich_matrix_cells(cells, form_items)
        partner = next(c for c in enriched if c['matrix']['row']['entity_id'] == ROW_A
                       and c['matrix']['column']['key'] == 'name')
        assert partner['matrix']['row']['label'] == 'Partner 1'
        assert partner['matrix']['row']['entity_type'] == 'user'
        assert partner['matrix']['column']['label'] == 'Partner name'
        assert partner['value'] == 'Red Cross X'


@pytest.mark.unit
class TestUserRowsInPdf:
    def _field(self, config, rows=None):
        return {
            'kind': 'matrix',
            'matrix_config': config,
            'matrix_columns': config['columns'],
            'matrix_rows': rows if rows is not None else list(config.get('rows') or []),
        }

    def test_added_rows_follow_fixed_rows_in_creation_order(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        field = self._field(MIXED_CONFIG)
        data = {
            'Fixed row_people': 1,
            f'{ROW_B}_people': 3,
            f'row_label|{ROW_B}': 'Second',
            f'row_label|{ROW_A}': 'First',
            f'{ROW_C}_name': 'no name yet',
        }
        apply_matrix_rows_for_pdf_export(field, data)
        ids = [r.get('text') if isinstance(r, dict) else r for r in field['matrix_rows']]
        assert ids == ['Fixed row', ROW_A, ROW_B, ROW_C]
        assert field['matrix_row_labels'][ROW_A] == 'First'
        assert field['matrix_row_labels'][ROW_C] == ''
        assert field['matrix_skip_row_sort'] is True

    def test_manual_matrix_without_the_flag_is_unchanged(self):
        from app.routes.forms.export import apply_matrix_rows_for_pdf_export

        config = {**MIXED_CONFIG, 'allow_user_rows': False}
        field = self._field(config)
        apply_matrix_rows_for_pdf_export(field, {f'row_label|{ROW_A}': 'x', f'{ROW_A}_people': 1})
        assert field['matrix_rows'] == [{'text': 'Fixed row'}]
        assert 'matrix_row_labels' not in field


@pytest.mark.unit
class TestUserRowsCompletion:
    def test_name_alone_does_not_fill_the_matrix(self):
        from app.services.assignments.completion_service import matrix_entry_is_filled

        assert matrix_entry_is_filled({f'row_label|{ROW_A}': 'Partner 1'}, False) is False

    def test_text_cell_fills_the_matrix(self):
        from app.services.assignments.completion_service import (
            disagg_payload_has_reported_value,
            explain_matrix_entry_fill,
            matrix_entry_is_filled,
        )

        data = {f'row_label|{ROW_A}': 'Partner 1', f'{ROW_A}_type': 'NGO'}
        assert matrix_entry_is_filled(data, False) is True
        assert disagg_payload_has_reported_value(data) is True
        state = explain_matrix_entry_fill(data, None, None, False, source='test')
        assert state['filled'] is True
        assert state['sample_cells'] == [f'{ROW_A}_type']

    def test_builder_rows_saved_as_text_count_as_manual_rows(self):
        from app.services.assignments.completion_service import matrix_has_manual_rows

        item = SimpleNamespace(config={'matrix_config': {'rows': [{'text': 'Row 1'}]}})
        assert matrix_has_manual_rows(item) is True
        empty = SimpleNamespace(config={'matrix_config': {'rows': [{'text': '  '}]}})
        assert matrix_has_manual_rows(empty) is False


@pytest.mark.unit
class TestRepeatSectionPayload:
    def test_payload_found_when_not_at_input_one(self):
        import base64
        import json

        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        payload = {f'{ROW_A}_name': 'Red Cross X', f'row_label|{ROW_A}': 'Partner 1'}
        encoded = 'b64:' + base64.b64encode(json.dumps(payload).encode('utf-8')).decode('ascii')
        field_values = {
            'field_3_0': 'Red Cross X',  # a text cell input that got a name in the repeat clone
            'field_3_1': '{not json',
            'field_3_2': encoded,
        }
        found = RepeatGroupProcessorMixin._find_repeat_matrix_payload(field_values, 3, skip_key='field_3_1')
        assert json.loads(found) == payload

    def test_no_payload_returns_empty(self):
        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        assert RepeatGroupProcessorMixin._find_repeat_matrix_payload({'field_3_0': '12'}, 3) == ''


@pytest.mark.unit
class TestTemplateExcelConfigKeys:
    def test_new_matrix_config_keys_survive_import_normalisation(self):
        from app.services.templates.matrix_import import TemplateExcelMatrixMixin

        assert {'allow_user_rows', 'add_row_label'} <= TemplateExcelMatrixMixin._MATRIX_CONFIG_KEYS
        legacy_root = {
            'type': 'matrix',
            'columns': PARTNERS_CONFIG['columns'],
            'rows': [],
            'row_mode': 'manual',
            'allow_user_rows': True,
            'add_row_label': 'Add partner',
        }
        with patch.object(TemplateExcelMatrixMixin, '_matrix_import_log'):
            out = TemplateExcelMatrixMixin._normalize_matrix_item_config('matrix', legacy_root)
        mc = out['matrix_config']
        assert mc['allow_user_rows'] is True
        assert mc['add_row_label'] == 'Add partner'
        assert mc['columns'][1]['options'] == ['NGO', 'Government']


@pytest.mark.unit
class TestActivityLabels:
    def test_row_label_key_groups_under_its_row(self):
        from app.utils.forms.matrix_activity import (
            matrix_activity_row_label,
            split_matrix_activity_cell_key,
        )

        assert split_matrix_activity_cell_key(f'row_label|{ROW_A}') == (ROW_A, 'Row label')
        assert matrix_activity_row_label(ROW_A, {}, {f'row_label|{ROW_A}': 'Partner 1'}) == 'Partner 1'
        assert matrix_activity_row_label(ROW_A, {}, {}) is None
