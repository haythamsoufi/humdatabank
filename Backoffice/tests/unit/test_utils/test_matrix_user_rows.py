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


def _b64(payload):
    import base64
    import json

    return 'b64:' + base64.b64encode(json.dumps(payload).encode('utf-8')).decode('ascii')


def _repeat_matrix_field(config=None, field_id=3):
    return SimpleNamespace(
        id=field_id, item_type='matrix', label='Partners', display_label='Partners',
        is_indicator=False, is_question=False, is_document_field=False,
        config={'matrix_config': config or PARTNERS_CONFIG},
    )


@pytest.mark.unit
class TestRepeatSectionPayload:
    def test_payload_found_when_not_at_input_one(self):
        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        payload = {f'{ROW_A}_name': 'Red Cross X', f'row_label|{ROW_A}': 'Partner 1'}
        field_values = {
            'field_3_0': 'Red Cross X',  # a text cell input that got a name in the repeat clone
            'field_3_1': '{not json',
            'field_3_2': _b64(payload),
        }
        assert RepeatGroupProcessorMixin._find_repeat_matrix_payload(field_values, 3) == payload

    def test_encoded_payload_wins_over_json_typed_in_a_text_cell(self):
        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        payload = {f'{ROW_A}_name': '{"a": 1}'}
        field_values = {'field_3_1': '{"a": 1}', 'field_3_2': _b64(payload)}
        assert RepeatGroupProcessorMixin._find_repeat_matrix_payload(field_values, 3) == payload

    def test_cell_values_are_never_the_payload(self):
        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        for values in ({'field_3_0': '12'}, {'field_3_1': 'Red Cross X'}, {'field_3_1': '[1, 2]'},
                       {'field_3_1': 'b64:not-valid-base64!!!'}, {}):
            assert RepeatGroupProcessorMixin._find_repeat_matrix_payload(values, 3) == {}

    def test_other_fields_payload_is_ignored(self):
        from app.services.forms.processors.repeat_group import RepeatGroupProcessorMixin

        field_values = {'field_30_1': _b64({'x_name': 'other'}), 'field_3_0': '5'}
        assert RepeatGroupProcessorMixin._find_repeat_matrix_payload(field_values, 3) == {}

    def test_repeat_entry_saves_the_matrix_through_the_real_path(self):
        """A filled text cell at input 1 (and a dropdown at 2) must not be taken for the matrix."""
        from app.services.forms.data_service import FormDataService

        payload = {
            f'row_label|{ROW_A}': 'Partner 1',
            f'{ROW_A}_name': 'Red Cross X',
            f'{ROW_A}_type': 'NGO',
            'row_label|not-an-id': 'crafted',
            f'{ROW_B}_type': 'Not an option',
        }
        field_values = {
            'field_3_0': 'Partner 1',
            'field_3_1': 'Red Cross X',
            'field_3_2': 'NGO',
            'field_3_3': _b64(payload),
        }
        value, data_not_available, not_applicable, meaningful = (
            FormDataService._process_repeat_field_data_comprehensive(
                _repeat_matrix_field(), field_values, 3, 1, repeat_instance_id=None,
            )
        )
        assert value == {
            f'row_label|{ROW_A}': 'Partner 1',
            f'{ROW_A}_name': 'Red Cross X',
            f'{ROW_A}_type': 'NGO',
        }
        assert meaningful
        assert data_not_available is False and not_applicable is False

    def test_repeat_entry_without_payload_stores_nothing(self):
        from app.services.forms.data_service import FormDataService

        value, _dna, _na, meaningful = FormDataService._process_repeat_field_data_comprehensive(
            _repeat_matrix_field(), {'field_3_1': 'Red Cross X'}, 3, 1,
        )
        assert value is None
        assert not meaningful


@pytest.mark.unit
class TestTemplateExcelConfigKeys:
    def test_new_matrix_config_keys_survive_import_normalisation(self):
        from app.services.templates.matrix_import import TemplateExcelMatrixMixin

        assert {'allow_user_rows', 'add_row_label', 'start_with_row', 'display_mode'} <= (
            TemplateExcelMatrixMixin._MATRIX_CONFIG_KEYS
        )
        legacy_root = {
            'type': 'matrix',
            'columns': PARTNERS_CONFIG['columns'],
            'rows': [],
            'row_mode': 'manual',
            'allow_user_rows': True,
            'add_row_label': 'Add partner',
            'start_with_row': True,
            'display_mode': 'boxes',
        }
        with patch.object(TemplateExcelMatrixMixin, '_matrix_import_log'):
            out = TemplateExcelMatrixMixin._normalize_matrix_item_config('matrix', legacy_root)
        mc = out['matrix_config']
        assert mc['allow_user_rows'] is True
        assert mc['add_row_label'] == 'Add partner'
        assert mc['start_with_row'] is True
        assert mc['display_mode'] == 'boxes'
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


# ─────────────────────────────────────────────────────────────────────────────
# Save-time rules (sanitize_matrix_submission): what a crafted POST may store.
# ─────────────────────────────────────────────────────────────────────────────

def _user_row_id(n):
    """Generated-style id; ids sort in creation order like user-rows.js ids."""
    return f'u{n:09d}aaaa'


@pytest.mark.unit
class TestSanitizeMatrixSubmission:
    def _sanitize(self, data, config=PARTNERS_CONFIG, previous=None):
        from app.utils.forms.matrix_user_rows import sanitize_matrix_submission

        return sanitize_matrix_submission(data, config, previous)

    def test_normal_payload_is_unchanged(self):
        data = {
            f'row_label|{ROW_A}': 'Partner 1', f'{ROW_A}_name': 'Red Cross X', f'{ROW_A}_type': 'NGO',
            f'{ROW_B}_name': 'No name yet', f'row_label|{ROW_B}': '',
        }
        assert self._sanitize(data) == data

    def test_crafted_row_label_keys_are_dropped(self):
        config = {**PARTNERS_CONFIG, 'rows': [{'text': ROW_C}]}  # a fixed row whose text looks like an id
        data = {
            f'row_label|{ROW_A}': 'Partner 1',
            'row_label|Fixed row': 'x',
            'row_label|evil_name': 'x',
            'row_label|U0LOYW3V28IIII': 'x',  # upper case: not a generated id
            'row_label|u12': 'x',  # too short
            f'row_label|{ROW_C}': 'renaming a fixed row',
            f'row_label|{ROW_B}': {'nested': 'object'},
            f'{ROW_C}_name': 'fixed row cell',
        }
        out = self._sanitize(data, config)
        assert out == {f'row_label|{ROW_A}': 'Partner 1', f'{ROW_C}_name': 'fixed row cell'}

    def test_added_rows_need_the_setting(self):
        config = {**PARTNERS_CONFIG, 'allow_user_rows': False}
        data = {f'row_label|{ROW_A}': 'Partner 1', f'{ROW_A}_name': 'Red Cross X'}
        assert self._sanitize(data, config) == {}
        # Saved before the setting was turned off: unchanged values survive the next save.
        assert self._sanitize(data, config, previous=dict(data)) == data
        # Truthy strings follow the shared flag rule; anything else is off.
        assert self._sanitize(data, {**PARTNERS_CONFIG, 'allow_user_rows': 'true'}) == data
        assert self._sanitize(data, {**PARTNERS_CONFIG, 'allow_user_rows': 'false'}) == {}
        assert self._sanitize(data, {**PARTNERS_CONFIG, 'allow_user_rows': 2}) == {}

    def test_list_matrix_cells_are_never_treated_as_added_rows(self):
        config = {'type': 'matrix', 'row_mode': 'list_library', 'columns': [{'name': 'people', 'type': 'number_whole'}]}
        data = {'uncategorized_people': 4, '12_people': 3, 'row_label|uncategorized': 'x'}
        assert self._sanitize(data, config) == {'uncategorized_people': 4, '12_people': 3}

    def test_number_of_added_rows_is_capped_oldest_first(self):
        from app.utils.forms.matrix_user_rows import MATRIX_USER_ROWS_MAX

        data = {}
        for n in range(MATRIX_USER_ROWS_MAX + 5):
            data[f'row_label|{_user_row_id(n)}'] = f'Partner {n}'
            data[f'{_user_row_id(n)}_name'] = f'Org {n}'
        out = self._sanitize(data)
        kept = {key.split('|', 1)[1] for key in out if key.startswith('row_label|')}
        assert kept == {_user_row_id(n) for n in range(MATRIX_USER_ROWS_MAX)}
        assert f'{_user_row_id(MATRIX_USER_ROWS_MAX)}_name' not in out
        assert len(out) == 2 * MATRIX_USER_ROWS_MAX

    def test_lengths_are_capped(self):
        from app.utils.forms.matrix_user_rows import (
            MATRIX_TEXT_CELL_MAX_LENGTH,
            MATRIX_USER_ROW_LABEL_MAX_LENGTH,
        )

        config = MIXED_CONFIG
        data = {
            f'row_label|{ROW_A}': '  ' + 'n' * (MATRIX_USER_ROW_LABEL_MAX_LENGTH + 50),
            f'{ROW_A}_name': 't' * (MATRIX_TEXT_CELL_MAX_LENGTH + 1),
            f'{ROW_A}_people': '9' * (MATRIX_TEXT_CELL_MAX_LENGTH + 1),  # not a number anyone types
            'Fixed row_people': 12,
            'Fixed row_name': {'html': '<b>x</b>'},  # objects in a text cell
        }
        out = self._sanitize(data, config)
        assert out[f'row_label|{ROW_A}'] == 'n' * MATRIX_USER_ROW_LABEL_MAX_LENGTH
        assert out[f'{ROW_A}_name'] == 't' * MATRIX_TEXT_CELL_MAX_LENGTH
        assert f'{ROW_A}_people' not in out
        assert out['Fixed row_people'] == 12
        assert 'Fixed row_name' not in out

    def test_dropdown_values_must_be_options(self):
        data = {
            f'{ROW_A}_type': 'NGO',
            f'{ROW_B}_type': 'Hacker',
            f'{ROW_C}_type': '',
            f'row_label|{ROW_A}': 'a', f'row_label|{ROW_B}': 'b', f'row_label|{ROW_C}': 'c',
        }
        out = self._sanitize(data)
        assert out[f'{ROW_A}_type'] == 'NGO'
        assert f'{ROW_B}_type' not in out
        assert out[f'{ROW_C}_type'] == ''
        # A choice saved before the option was removed is kept.
        out = self._sanitize({f'{ROW_B}_type': 'Old option'}, previous={f'{ROW_B}_type': 'Old option'})
        assert out == {f'{ROW_B}_type': 'Old option'}

    def test_prefilled_text_cell_keeps_its_shape(self):
        cell = {'original': '1,234 volunteers', 'modified': None}
        out = self._sanitize({f'{ROW_A}_name': cell, f'row_label|{ROW_A}': 'a'})
        assert out[f'{ROW_A}_name'] == cell

    def test_metadata_and_non_matrix_payloads_pass_through(self):
        data = {'_table': 'x', 'col_header|name': 'Chosen', f'row_label|{ROW_A}': 'a'}
        assert self._sanitize(data) == data
        assert self._sanitize({}) == {}
        assert self._sanitize(None) is None


# ─────────────────────────────────────────────────────────────────────────────
# Required columns: one rule for browser and server.
# ─────────────────────────────────────────────────────────────────────────────

REQUIRED_CONFIG = {
    'type': 'matrix',
    'row_mode': 'manual',
    'allow_user_rows': True,
    'start_with_row': True,
    'rows': [{'text': 'Fixed row'}],
    'columns': [
        {'name': 'name', 'type': 'text', 'required': True, 'name_translations': {'en': 'Partner name'}},
        {'name': 'type', 'type': 'select', 'options': ['NGO', 'Government']},
        {'name': 'amount', 'type': 'number_decimal', 'required': 'true'},
        {'name': 'share', 'type': 'calculated', 'required': True,
         'calculation': {'operation': 'sum', 'sources': ['amount'], 'formula': 'SUM(amount)'}},
        {'name': 'lookup', 'type': 'number_whole', 'is_variable': True, 'variable': 'x', 'required': True},
        {'name': 'ok', 'type': 'tick'},
    ],
}


@pytest.mark.unit
class TestRequiredColumnGaps:
    def _gaps(self, data, config=REQUIRED_CONFIG):
        from app.utils.forms.matrix_user_rows import matrix_required_column_gaps

        return matrix_required_column_gaps(data, config)

    def test_required_columns_skip_calculated_and_lookup_columns(self):
        from app.utils.forms.matrix_user_rows import required_matrix_columns

        assert [c['name'] for c in required_matrix_columns(REQUIRED_CONFIG)] == ['name', 'amount']

    def test_empty_matrix_and_empty_rows_pass(self):
        assert self._gaps({}) == []
        assert self._gaps(None) == []
        # The blank start_with_row row stores nothing; a stored empty cell is not data.
        assert self._gaps({f'{ROW_A}_name': '', f'row_label|{ROW_A}': ''}) == []
        # Values the form fills itself do not make a row "have data".
        assert self._gaps({f'{ROW_A}_share': 0, f'{ROW_A}_lookup': 7, f'{ROW_A}_ok': False}) == []

    def test_every_row_with_data_needs_the_required_columns(self):
        data = {f'{ROW_A}_name': 'Red Cross X', f'{ROW_A}_amount': 0}
        assert self._gaps(data) == []
        data[f'{ROW_B}_type'] = 'NGO'
        # Columns are named as in the form (translated name, else the code).
        assert self._gaps(data) == ['Partner name', 'amount']
        # A row name alone is data too.
        assert self._gaps({f'row_label|{ROW_C}': 'Partner 3'}) == ['Partner name', 'amount']
        # Fixed rows follow the same rule.
        assert self._gaps({'Fixed row_ok': True, 'Fixed row_name': 'x'}) == ['amount']

    def test_label_wins_and_gated_or_placeholder_columns_are_skipped(self):
        config = {**REQUIRED_CONFIG, 'columns': [
            {'name': 'name', 'type': 'text'},
            {'name': 'amount', 'type': 'number_whole', 'required': True, 'label': 'Amount (CHF)'},
            {'name': 'pick', 'type': 'number_whole', 'required': True, 'header_type': 'selectable'},
            {'name': '[period] plan', 'type': 'number_whole', 'required': True},
        ]}
        assert self._gaps({f'{ROW_A}_name': 'x'}, config) == ['Amount (CHF)']
        # Once a header is chosen the column counts.
        assert self._gaps({f'{ROW_A}_name': 'x', 'col_header|pick': '2024'}, config) == ['Amount (CHF)', 'pick']

    def test_wrapped_payload_and_flag_values(self):
        data = {'mode': 'matrix', 'values': {f'{ROW_A}_type': 'NGO'}}
        assert self._gaps(data) == ['Partner name', 'amount']
        off = {**REQUIRED_CONFIG, 'columns': [dict(c, required='no') for c in REQUIRED_CONFIG['columns']]}
        assert self._gaps({f'{ROW_A}_type': 'NGO'}, off) == []


@pytest.mark.unit
class TestRequiredColumnsOnSubmit:
    def _validate(self, app, entry, *, hidden=None, config=REQUIRED_CONFIG):
        from app.services.forms.data_service import FormDataService

        field = SimpleNamespace(
            id=55, item_type='matrix', label='Funding', display_label='Funding',
            config={'matrix_config': config}, is_required_for_js=False, is_image=False,
        )
        section = SimpleNamespace(section_type='standard', fields_ordered=[field])
        model = SimpleNamespace(query=SimpleNamespace(filter_by=lambda **_kw: SimpleNamespace(first=lambda: entry)))
        with app.test_request_context('/'), \
                patch.object(FormDataService, '_get_data_model', return_value=model), \
                patch.object(FormDataService, '_get_data_query_filter', return_value={}), \
                patch('app.services.forms.variable_resolution_service.VariableResolutionService'
                      '.resolve_matrix_config_for_assignment', side_effect=lambda cfg, _aes: cfg):
            return FormDataService._validate_section(section, SimpleNamespace(id=1), hidden)

    def _entry(self, disagg, **flags):
        return SimpleNamespace(disagg_data=disagg, prefilled_disagg_data=None, imputed_disagg_data=None,
                               data_not_available=flags.get('dna', False), not_applicable=flags.get('na', False))

    def test_gap_blocks_submission_with_a_readable_message(self, app):
        result = self._validate(app, self._entry({f'{ROW_A}_type': 'NGO', f'row_label|{ROW_A}': 'Partner 1'}))
        assert result['is_valid'] is False
        assert result['errors'] == ['Funding: fill in "Partner name", "amount" in every row that has data.']

    def test_complete_rows_empty_matrix_and_na_pass(self, app):
        assert self._validate(app, self._entry({f'{ROW_A}_name': 'x', f'{ROW_A}_amount': 1}))['is_valid'] is True
        assert self._validate(app, None)['is_valid'] is True
        assert self._validate(app, self._entry({}))['is_valid'] is True
        assert self._validate(app, self._entry({f'{ROW_A}_type': 'NGO'}, na=True))['is_valid'] is True
        assert self._validate(app, self._entry({f'{ROW_A}_type': 'NGO'}, dna=True))['is_valid'] is True

    def test_hidden_matrix_is_not_checked(self, app):
        result = self._validate(app, self._entry({f'{ROW_A}_type': 'NGO'}), hidden={55})
        assert result['is_valid'] is True


    def test_repeat_section_entries_are_checked(self, app):
        from app.services.forms.data_service import FormDataService

        field = SimpleNamespace(
            id=56, item_type='matrix', label='Funding', display_label='Funding',
            config={'matrix_config': REQUIRED_CONFIG}, is_required_for_js=False,
        )
        section = SimpleNamespace(id=9, name='Projects', section_type='repeat', fields_ordered=[field])
        instances = [
            SimpleNamespace(id=1, instance_number=1, is_hidden=False),
            SimpleNamespace(id=2, instance_number=2, is_hidden=False),
            SimpleNamespace(id=3, instance_number=3, is_hidden=True),
        ]
        saved = {
            1: self._entry({f'{ROW_A}_name': 'x', f'{ROW_A}_amount': 2}),
            2: self._entry({f'{ROW_A}_type': 'NGO'}),
            3: self._entry({f'{ROW_A}_type': 'NGO'}),  # hidden entry: not checked
        }
        instance_query = SimpleNamespace(filter_by=lambda **_kw: SimpleNamespace(all=lambda: instances))
        data_query = SimpleNamespace(
            filter_by=lambda **kw: SimpleNamespace(first=lambda: saved.get(kw['repeat_instance_id']))
        )
        with app.test_request_context('/'),                 patch('app.services.forms.data_service.RepeatGroupInstance', SimpleNamespace(query=instance_query)),                 patch('app.models.RepeatGroupData', SimpleNamespace(query=data_query)),                 patch.object(FormDataService, '_is_public_submission', return_value=False),                 patch('app.services.forms.variable_resolution_service.VariableResolutionService'
                      '.resolve_matrix_config_for_assignment', side_effect=lambda cfg, _aes: cfg):
            result = FormDataService._validate_section(section, SimpleNamespace(id=1), None)
            assert result == {
                'is_valid': False,
                'errors': ['Funding #2: fill in "Partner name", "amount" in every row that has data.'],
            }
            # Hidden by a skip condition: not checked at all.
            assert FormDataService._validate_section(section, SimpleNamespace(id=1), {56})['is_valid'] is True


# ─────────────────────────────────────────────────────────────────────────────
# API column type and numeric sums that only add number columns.
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.unit
class TestColumnTypeAndNumericSums:
    def test_matrix_cells_carry_the_column_type(self):
        from app.utils.api.api_serialization import _lookup_matrix_column_type

        assert _lookup_matrix_column_type(MIXED_CONFIG, 'name') == 'text'
        assert _lookup_matrix_column_type(MIXED_CONFIG, 'people') == 'number_whole'
        assert _lookup_matrix_column_type(MIXED_CONFIG, 'share') == 'calculated'
        assert _lookup_matrix_column_type(MIXED_CONFIG, 'missing') is None

        form_items = [{'id': 78, 'label': 'Partners', 'matrix_config': resolve_matrix_join_metadata(MIXED_CONFIG)}]
        values = {f'row_label|{ROW_A}': 'Partner 1', f'{ROW_A}_name': 'Red Cross X', f'{ROW_A}_people': 5}
        data_rows = [{
            'id': 501, 'form_item_id': 78, 'submission_type': 'public', 'submission_id': 1,
            'disaggregation_data': {'mode': 'matrix', 'values': values},
        }]
        enriched = enrich_matrix_cells(build_matrix_cells_from_data_rows(data_rows, form_items), form_items)
        types = {c['matrix']['column']['key']: c['matrix']['column']['type'] for c in enriched}
        assert types['name'] == 'text'
        assert types['people'] == 'number_whole'

    def test_sum_adds_only_number_columns(self):
        from app.utils.api.api_serialization import matrix_config_can_split_keys, sum_numeric_matrix_cells

        values = {
            f'row_label|{ROW_A}': '2024',
            f'{ROW_A}_name': '1000',  # a number typed in a text cell
            f'{ROW_A}_people': 5,
            'Fixed row_people': '7',
            'Fixed row_Total': 99,
        }
        assert matrix_config_can_split_keys(MIXED_CONFIG) is True
        assert sum_numeric_matrix_cells(values, MIXED_CONFIG) == 12
        assert sum_numeric_matrix_cells(values, MIXED_CONFIG, row_filter='Fixed') == 7
        assert sum_numeric_matrix_cells({f'{ROW_A}_name': '1000'}, MIXED_CONFIG) is None

    def test_extract_numeric_uses_the_matrix_config(self):
        from app.services.data_retrieval.form_helpers import extract_numeric_from_formdata

        disagg = {f'row_label|{ROW_A}': '2024', f'{ROW_A}_name': '1000', f'{ROW_A}_people': 5}
        assert extract_numeric_from_formdata(None, disagg, matrix_config=MIXED_CONFIG) == 5
        # Without the config, row names are still never added.
        assert extract_numeric_from_formdata(None, {f'row_label|{ROW_A}': '2024', f'{ROW_A}_people': 5}) == 5


@pytest.mark.unit
class TestSharedFlagRule:
    @pytest.mark.parametrize('value, on', [
        (True, True), (1, True), ('true', True), (' YES ', True), ('on', True), ('1', True), ('y', True),
        (False, False), (0, False), (2, False), ('false', False), ('no', False), ('', False),
        (None, False), ({}, False), ([1], False),
    ])
    def test_matrix_flag_on(self, value, on):
        from app.utils.api.api_serialization import matrix_flag_on

        assert matrix_flag_on(value) is on
        assert matrix_allows_user_rows({'row_mode': 'manual', 'allow_user_rows': value}) is on
        assert matrix_allows_user_rows({'row_mode': 'hybrid', 'allow_user_rows': value}) is False
