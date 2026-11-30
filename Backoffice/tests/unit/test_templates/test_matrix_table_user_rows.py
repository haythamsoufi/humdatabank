"""Entry-form matrix template: text / dropdown columns and the "Add row" button."""
import json
import re
from types import SimpleNamespace

import pytest

FIELD_ID = 901

CONFIG = {
    'type': 'matrix',
    'row_mode': 'manual',
    'allow_user_rows': True,
    'add_row_label': 'Add partner',
    'rows': [{'text': 'Fixed row'}],
    'columns': [
        {'name': 'name', 'type': 'text'},
        {'name': 'kind', 'type': 'select', 'options': ['NGO', 'Government']},
        {'name': 'people', 'type': 'number_whole'},
    ],
}


def _field(config):
    return SimpleNamespace(
        id=FIELD_ID,
        config={'matrix_config': config},
        label='Partners',
        display_label='Partners',
        label_translations=None,
        lookup_list_id=None,
        list_display_column=None,
        list_filters_json=None,
    )


def _render(app, config, data, can_edit=True):
    from flask import render_template

    existing = {f'field_value[{FIELD_ID}]': data} if data is not None else {}
    with app.test_request_context('/'):
        return render_template(
            'forms/entry_form/partials/matrix_table.html',
            field=_field(config),
            existing_data=existing,
            can_edit=can_edit,
        )


def _matrix_config_attr(html):
    match = re.search(r"data-matrix-config='([^']*)'", html)
    assert match
    return json.loads(match.group(1).replace('&#34;', '"').replace('&quot;', '"'))


@pytest.mark.unit
class TestMatrixTableUserRows:
    def test_text_select_cells_and_add_row_button(self, app):
        html = _render(app, CONFIG, {
            'Fixed row_name': '2024',
            'Fixed row_kind': 'Old choice',
            'Fixed row_people': 3,
        })
        text_input = re.search(r'<input type="text"[^>]*data-cell-key="Fixed row_name"[^>]*>', html, re.S)
        assert text_input and 'value="2024"' in text_input.group(0)
        assert 'data-column-type="text"' in text_input.group(0)
        assert 'autocomplete="off"' in text_input.group(0)
        assert 'data-numeric' not in text_input.group(0)

        select = re.search(r'<select[^>]*data-cell-key="Fixed row_kind".*?</select>', html, re.S)
        assert select
        # A saved choice no longer in the options is kept and selected.
        assert re.search(r'<option value="Old choice" selected>', select.group(0))
        assert '<option value="NGO">NGO</option>' in select.group(0)

        assert 'matrix-add-user-row-btn' in html
        assert 'Add partner' in html
        assert 'data-user-row-label-placeholder="Row label"' in html
        # Text columns have no column total; the number column keeps one.
        totals =re.findall(r'class="matrix-column-total[^>]*data-column="([^"]+)"', html, re.S)
        assert totals == ['people']
        assert _matrix_config_attr(html)['allow_user_rows'] is True

    def test_read_only_shows_text_without_inputs(self, app):
        html = _render(app, CONFIG, {'Fixed row_name': 'Red Cross X', 'Fixed row_kind': 'NGO'}, can_edit=False)
        assert 'matrix-add-user-row-btn' not in html
        assert re.search(r'<span class="matrix-text-cell-readonly[^>]*data-cell-key="Fixed row_name"[^>]*>Red Cross X</span>', html, re.S)
        assert not re.search(r'<input type="text"[^>]*data-cell-key="Fixed row_name"', html)
        assert not re.search(r'<select[^>]*data-cell-key="Fixed row_kind"', html)

    def test_no_fixed_rows_still_renders_the_table(self, app):
        config = {**CONFIG, 'rows': [], 'add_row_label': ''}
        html = _render(app, config, None)
        assert '<table' in html
        assert 'Matrix configuration not available' not in html
        assert '>Add row<' in html

    def test_text_only_matrix_has_no_totals(self, app):
        config = {**CONFIG, 'columns': CONFIG['columns'][:2]}
        html = _render(app, config, {})
        assert 'matrix-column-totals-row' not in html
        assert 'matrix-row-total' not in html
        client_config = _matrix_config_attr(html)
        assert client_config['show_row_totals'] is False
        assert client_config['show_column_totals'] is False

    def test_flag_ignored_outside_manual_mode(self, app):
        config = {**CONFIG, 'row_mode': 'hybrid', 'lookup_list_id': ''}
        html = _render(app, config, {})
        assert 'matrix-add-user-row-btn' not in html
