import datetime as dt

from plugins.nsd_projects.importer.workbook import _to_date


def test_excel_zero_date_counts_as_empty():
    assert _to_date(dt.datetime(1900, 1, 1)) == ''
    assert _to_date(dt.date(1899, 12, 30)) == ''
    assert _to_date('1900-01-01') == ''


def test_real_dates_and_blanks():
    assert _to_date(dt.datetime(2026, 3, 31, 10, 0)) == '2026-03-31'
    assert _to_date('31/03/2026') == '2026-03-31'
    assert _to_date(None) == ''
    assert _to_date('soon') is None
