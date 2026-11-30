from plugins.nsd_projects.convert_partner_lists import NEW_PARTNERSHIPS, OTHER_PARTNERS, matrix_config_for, rows_for
from plugins.nsd_projects.importer.apply import matrix_rows


def test_other_partners_rows_become_matrix_cells():
    rows = rows_for(OTHER_PARTNERS, [{"name": "Acme"}, {"name": "Beta"}])
    assert matrix_rows(rows) == {
        "row_label|u0000000010000": "", "u0000000010000_Partner name": "Acme",
        "row_label|u0000000020000": "", "u0000000020000_Partner name": "Beta",
    }


def test_new_partnerships_keep_type_who_purpose_and_skip_empty_cells():
    rows = rows_for(NEW_PARTNERSHIPS, [{"type": "Government", "who": "Ministry", "purpose": ""}, "junk"])
    assert rows == [{"Type of partner": "Government", "Who": "Ministry", "Purpose": ""}]
    cells = matrix_rows(rows)
    assert cells["u0000000010000_Who"] == "Ministry"
    assert "u0000000010000_Purpose" not in cells


def test_matrix_config_allows_rows_added_in_the_form():
    cfg = matrix_config_for(NEW_PARTNERSHIPS)
    assert cfg["allow_user_rows"] is True and [c["name"] for c in cfg["columns"]] == ["Type of partner", "Who", "Purpose"]
