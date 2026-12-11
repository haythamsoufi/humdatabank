"""A matrix column that must add up to a fixed number. Keep aligned with tests/js/forms/matrix-column-total.test.js."""

from app.utils.forms.matrix_column_total import (
    column_total_target,
    column_total_violations,
    violation_message,
)

CONFIG = {
    'columns': [
        {'name': 'pct', 'type': 'number_decimal', 'name_translations': {'en': '% of households'}, 'total_must_equal': 100},
        {'name': 'note_count', 'type': 'number_whole'},
    ],
    'rows': [{'text': 'All'}, {'text': 'Most'}, {'text': 'Half'}, {'text': 'Some'}, {'text': 'None'}],
}


def test_target_reads_the_column_rule():
    assert column_total_target({'total_must_equal': 100}) == 100.0
    assert column_total_target({'total_must_equal': '100'}) == 100.0
    assert column_total_target({'total_must_equal': 0}) == 0.0
    assert column_total_target({'name': 'x'}) is None
    assert column_total_target({'total_must_equal': ''}) is None
    assert column_total_target({'total_must_equal': True}) is None
    assert column_total_target({'total_must_equal': 'abc'}) is None
    assert column_total_target(None) is None


def test_values_that_add_up_pass():
    data = {'All_pct': '40', 'Most_pct': '30', 'Half_pct': 20, 'Some_pct': '10', 'None_pct': '0'}
    assert column_total_violations(data, CONFIG) == []


def test_decimal_rounding_noise_is_allowed():
    data = {'All_pct': '33.33', 'Most_pct': '33.33', 'Half_pct': '33.34'}
    assert column_total_violations(data, CONFIG) == []


def test_values_that_miss_the_target_are_reported():
    data = {'All_pct': '40', 'Most_pct': '30', 'Half_pct': '20'}
    [violation] = column_total_violations(data, CONFIG)
    assert violation == {'column': 'pct', 'label': '% of households', 'total': 90.0, 'target': 100.0}
    assert violation_message(violation, 'Basic needs') == (
        'Basic needs: % of households must add up to 100 (currently 90).'
    )


def test_an_untouched_column_is_not_flagged():
    assert column_total_violations({}, CONFIG) == []
    assert column_total_violations({'All_pct': '', 'Most_pct': None}, CONFIG) == []


def test_a_zero_entry_counts_as_entered():
    [violation] = column_total_violations({'All_pct': '0'}, CONFIG)
    assert violation['total'] == 0.0


def test_other_columns_and_metadata_keys_are_ignored():
    data = {'All_pct': '100', 'All_note_count': '7', '_header_pct': 'x'}
    assert column_total_violations(data, CONFIG) == []


def test_a_matrix_without_the_rule_never_fails():
    plain = {'columns': [{'name': 'pct', 'type': 'number_whole'}]}
    assert column_total_violations({'All_pct': '5'}, plain) == []
    assert column_total_violations(None, CONFIG) == []
    assert column_total_violations({'All_pct': '5'}, None) == []
