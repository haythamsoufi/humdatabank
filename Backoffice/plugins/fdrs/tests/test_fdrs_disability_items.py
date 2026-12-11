"""FDRS sync: disability (``_ddd``) and Washington Group (``_wgq``) sub-questions."""
from __future__ import annotations

import json
import os
import sys

script_dir = os.path.dirname(os.path.abspath(__file__))
backoffice_dir = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
imports_dir = os.path.join(backoffice_dir, "scripts", "imports")
fdrs_scripts = os.path.join(backoffice_dir, "plugins", "fdrs", "scripts")
for p in (backoffice_dir, fdrs_scripts, imports_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

from fdrs_data_fetcher import (  # noqa: E402
    disability_base_kpis,
    disability_base_kpis_from_summary,
)
from fdrs_disability_items import _free_orders, ensure_disability_subquestions  # noqa: E402
from import_fdrs_form_data import (  # noqa: E402
    _fetch_databank_tables_local,
    build_disability_subquestion_rows,
    build_ready_to_import_from_new_pipeline,
    format_exclusion_summary,
)
from plugins.fdrs.disability_questions import (  # noqa: E402
    disability_item_ids,
    disability_relevance_condition,
    fdrs_disability_item_stable_key,
    fdrs_disability_stable_keys,
)

DDD = "ddd"
WGQ = "wgq"


# --- identifiers -----------------------------------------------------------------


def test_stable_keys_are_deterministic_and_distinct():
    a = fdrs_disability_item_stable_key("KPI_PeopleVol", DDD)
    assert a == fdrs_disability_item_stable_key("KPI_PeopleVol", DDD)
    assert a != fdrs_disability_item_stable_key("KPI_PeopleVol", WGQ)
    assert a != fdrs_disability_item_stable_key("KPI_ReachM", DDD)
    assert len(a) == 36  # form_item.stable_key is String(36)
    assert len(fdrs_disability_stable_keys(["KPI_PeopleVol", "KPI_ReachM"])) == 4


def test_disability_item_ids_maps_by_stable_key():
    rows = [
        {"item_id": 11, "stable_key": fdrs_disability_item_stable_key("KPI_PeopleVol", DDD)},
        {"item_id": 12, "stable_key": fdrs_disability_item_stable_key("KPI_PeopleVol", WGQ)},
        {"item_id": 21, "stable_key": fdrs_disability_item_stable_key("KPI_ReachM", DDD)},
        {"item_id": 31, "stable_key": fdrs_disability_item_stable_key("KPI_Other", WGQ)},
        {"item_id": 99, "stable_key": "unrelated"},
    ]
    ids = disability_item_ids(rows, ["KPI_PeopleVol", "KPI_ReachM", "KPI_Other", "KPI_Missing"])
    assert ids == {
        "KPI_PeopleVol": {DDD: 11, WGQ: 12},
        "KPI_ReachM": {DDD: 21},
    }


def test_relevance_condition_requires_disability_answered_yes():
    rule = json.loads(disability_relevance_condition(55))
    assert rule == {
        "logic": "AND",
        "conditions": [{"item_id": "55", "condition_type": "is_yes", "value": ""}],
    }


# --- which indicators carry the questions ------------------------------------------


def test_disability_base_kpis_strips_suffix_and_dedupes():
    codes = [
        "KPI_PeopleVol_ddd",
        "KPI_PeopleVol_wgq",
        "KPI_ReachM_ddd",
        "KPI_Unrelated_Tot",
        "",
        None,
    ]
    assert disability_base_kpis(codes) == ["KPI_PeopleVol", "KPI_ReachM"]


def test_disability_base_kpis_from_summary_unions_codebook_and_answers():
    summary = {
        "codebook": [
            {"KPI_Code": "KPI_PeopleVol_ddd", "reason": "KPI_Code ends with _ddd"},
            {"KPI_Code": "KPI_PeopleVol_wgq", "reason": "KPI_Code ends with _wgq"},
            {"KPI_Code": "KPI_x_Public", "reason": "KPI_Code ends with _Public"},
        ]
    }
    answers = {("SYR", "2024", "KPI_ReachM"): {"disaggregated_by_disability": True}}
    assert disability_base_kpis_from_summary(summary, answers) == ["KPI_PeopleVol", "KPI_ReachM"]
    assert disability_base_kpis_from_summary(None, None) == []


def test_exclusion_summary_says_disability_codes_are_imported():
    text = format_exclusion_summary(
        {
            "codebook": [
                {"KPI_Code": "KPI_PeopleVol_ddd", "reason": "KPI_Code ends with _ddd"},
                {"KPI_Code": "KPI_PeopleVol_wgq", "reason": "KPI_Code ends with _wgq"},
                {"KPI_Code": "KPI_x_Public", "reason": "KPI_Code ends with _Public"},
            ]
        }
    )
    assert "KPI_Code ends with _ddd: 1 (imported as disability sub-questions)" in text
    assert "KPI_Code ends with _wgq: 1 (imported as disability sub-questions)" in text
    assert "KPI_Code ends with _Public: 1\n" in text


# --- import rows ---------------------------------------------------------------------


def test_subquestion_rows_write_yes_no_per_answered_question():
    disability_by_key = {
        ("SYR", "2024", "KPI_PeopleVol"): {
            "disaggregated_by_disability": True,
            "washington_group_compliant": False,
        },
        ("USA", "2024", "KPI_PeopleVol"): {"disaggregated_by_disability": False},
        ("SYR", "2024", "KPI_NoItems"): {"disaggregated_by_disability": True},
        ("SYR", "2019", "KPI_PeopleVol"): {"disaggregated_by_disability": True},
    }
    items = {"KPI_PeopleVol": {DDD: 11, WGQ: 12}}
    assignments = {("2024", "SYR"): 42, ("2024", "USA"): 43}
    rows = build_disability_subquestion_rows(disability_by_key, items, assignments)
    got = {(r["assignment_entity_status_id"], r["item_id"]): r["value"] for r in rows}
    assert got == {
        ("42", "11"): "yes",
        ("42", "12"): "no",
        ("43", "11"): "no",
    }
    assert all(r["disagg_data"] == "" for r in rows)
    assert all(r["published_value"] == "" for r in rows)


def _pipeline(disability_by_key, form_item_rows):
    fdrs_data = [
        {
            "ISO3": "SYR",
            "year": "2024",
            "BaseKPI": "KPI_PeopleVol",
            "KPI_code": "KPI_PeopleVol_Tot",
            "Value": "500",
        },
    ]
    return build_ready_to_import_from_new_pipeline(
        fdrs_data,
        {},
        [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}],
        form_item_rows,
        [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}],
        disability_by_key=disability_by_key,
    )


def test_pipeline_uses_subquestions_instead_of_disagg_data_when_they_exist():
    answers = {
        ("SYR", "2024", "KPI_PeopleVol"): {
            "disaggregated_by_disability": True,
            "washington_group_compliant": True,
        }
    }
    form_items = [
        {"bank_id": 7, "item_id": 900},
        {"item_id": 901, "stable_key": fdrs_disability_item_stable_key("KPI_PeopleVol", DDD)},
        {"item_id": 902, "stable_key": fdrs_disability_item_stable_key("KPI_PeopleVol", WGQ)},
    ]
    rows = _pipeline(answers, form_items)
    by_item = {r["item_id"]: r for r in rows}
    assert set(by_item) == {"900", "901", "902"}
    assert by_item["901"]["value"] == "yes"
    assert by_item["902"]["value"] == "yes"
    # The parent indicator keeps its figure and no longer carries the answers.
    assert by_item["900"]["value"] == "500"
    assert "disability" not in (by_item["900"]["disagg_data"] or "")


def test_pipeline_keeps_disagg_data_fallback_without_subquestions():
    answers = {("SYR", "2024", "KPI_PeopleVol"): {"disaggregated_by_disability": True}}
    rows = _pipeline(answers, [{"bank_id": 7, "item_id": 900}])
    assert len(rows) == 1
    disagg = json.loads(rows[0]["disagg_data"])
    assert disagg["values"]["disability"] == {"disaggregated_by_disability": True}


def test_pipeline_does_not_seed_a_parent_row_for_answers_only():
    """With sub-questions the answers have their own rows; no parent row is invented."""
    answers = {("SYR", "2024", "KPI_PeopleVol"): {"disaggregated_by_disability": False}}
    form_items = [
        {"bank_id": 7, "item_id": 900},
        {"item_id": 901, "stable_key": fdrs_disability_item_stable_key("KPI_PeopleVol", DDD)},
    ]
    rows = build_ready_to_import_from_new_pipeline(
        [],
        {},
        [{"period_name": "2024", "iso3": "SYR", "assignment_entity_status_id": 42}],
        form_items,
        [{"id": 7, "fdrs_kpi_code": "KPI_PeopleVol"}],
        disability_by_key=answers,
    )
    assert [(r["item_id"], r["value"]) for r in rows] == [("901", "no")]


# --- sub-item order -------------------------------------------------------------------


def test_free_orders_follow_the_parent_and_skip_taken_slots():
    taken = {5.0, 5.1, 5.2, 6.0}
    assert _free_orders(5.0, taken, 2) == [5.3, 5.4]
    assert {5.3, 5.4} <= taken


def test_free_orders_continue_after_an_existing_question():
    taken = {5.0, 5.1}
    assert _free_orders(5.0, taken, 1, after=5.1) == [5.2]


def test_free_orders_report_no_room_before_the_next_main_item():
    taken = {5.0, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 5.8}
    assert _free_orders(5.0, taken, 2) is None


# --- template items -------------------------------------------------------------------


def _parent(db_session, template, section, kpi, *, order=3, allow_disability=False, version=None):
    from app.models.indicator_bank import IndicatorBank
    from tests.factories import create_test_item

    bank = db_session.query(IndicatorBank).filter_by(fdrs_kpi_code=kpi, archived=False).first()
    if bank is None:
        bank = IndicatorBank(name=f"{kpi} name", type="number", unit="people", archived=False, fdrs_kpi_code=kpi)
        db_session.add(bank)
        db_session.commit()
    return create_test_item(
        db_session,
        section,
        template,
        version=version,
        label=f"{kpi} item",
        order=order,
        indicator_bank_id=bank.id,
        config={"allow_disability_questions": allow_disability, "privacy": "public"},
    )


def _children(db_session, parent):
    from app.models.form_items import FormItem

    keys = fdrs_disability_stable_keys(["KPI_PeopleVol"])
    rows = (
        db_session.query(FormItem)
        .filter(FormItem.version_id == parent.version_id, FormItem.stable_key.in_(list(keys)))
        .order_by(FormItem.order)
        .all()
    )
    return {r.config["fdrs_disability_kind"]: r for r in rows}


def test_ensure_creates_both_questions_with_relevance(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        parent = _parent(db_session, template, section, "KPI_PeopleVol", allow_disability=True)

        stats = ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol", "KPI_Gone"])

        assert stats["created"] == 2
        assert stats["parents_found"] == 1
        assert stats["parents_legacy_flag_cleared"] == 1
        assert stats["missing_parents"] == ["KPI_Gone"]

        kids = _children(db_session, parent)
        ddd, wgq = kids[DDD], kids[WGQ]
        assert (ddd.order, wgq.order) == (3.1, 3.2)
        assert ddd.item_type == "yesno" and wgq.item_type == "yesno"
        assert ddd.section_id == parent.section_id and ddd.version_id == parent.version_id
        assert ddd.is_sub_item
        assert ddd.config["entry_style"] == "disability_followup"
        assert wgq.config["entry_style"] == "washington_group_followup"
        assert ddd.relevance_condition is None
        assert json.loads(wgq.relevance_condition) == {
            "logic": "AND",
            "conditions": [{"item_id": str(ddd.id), "condition_type": "is_yes", "value": ""}],
        }
        assert ddd.config["exclude_from_completion_rate"] is True
        assert ddd.config["privacy"] == "public"
        assert ddd.config["fdrs_kpi_code"] == "KPI_PeopleVol_ddd"
        assert wgq.config["fdrs_kpi_code"] == "KPI_PeopleVol_wgq"
        assert ddd.indicator_bank_id is None

        db_session.refresh(parent)
        assert parent.config["allow_disability_questions"] is False


def test_ensure_is_idempotent_and_repairs_the_relevance_rule(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        parent = _parent(db_session, template, section, "KPI_PeopleVol")
        ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol"])

        wgq = _children(db_session, parent)[WGQ]
        wgq.relevance_condition = None
        wgq.config = {**dict(wgq.config or {}), "entry_style": "disability_followup"}
        db_session.commit()

        again = ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol"])
        assert again["created"] == 0
        assert again["existing"] == 2
        db_session.refresh(wgq)
        assert wgq.relevance_condition
        assert wgq.config["entry_style"] == "washington_group_followup"
        assert len(_children(db_session, parent)) == 2


def test_ensure_dry_run_changes_nothing(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        parent = _parent(db_session, template, section, "KPI_PeopleVol", allow_disability=True)

        stats = ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol"], dry_run=True)

        assert stats["created"] == 2
        assert _children(db_session, parent) == {}
        db_session.refresh(parent)
        assert parent.config["allow_disability_questions"] is True


def test_ensure_works_around_existing_sub_items_and_other_versions(app, db_session):
    from tests.factories import create_test_draft_version, create_test_item, create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        parent = _parent(db_session, template, section, "KPI_PeopleVol", order=3)
        create_test_item(db_session, section, template, item_type="yesno", type="yesno", label="Existing", order=3.1)

        draft = create_test_draft_version(db_session, template)
        draft_section = create_test_section(db_session, template, version=draft)
        draft_parent = _parent(db_session, template, draft_section, "KPI_PeopleVol", order=3, version=draft)

        stats = ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol"])

        assert stats["created"] == 4
        published = _children(db_session, parent)
        assert (published[DDD].order, published[WGQ].order) == (3.2, 3.3)
        drafted = _children(db_session, draft_parent)
        assert (drafted[DDD].order, drafted[WGQ].order) == (3.1, 3.2)
        assert json.loads(drafted[WGQ].relevance_condition)["conditions"][0]["item_id"] == str(drafted[DDD].id)


def test_local_lookup_returns_subquestions_but_not_archived_ones(app, db_session):
    from tests.factories import create_test_section, create_test_template

    with app.app_context():
        template = create_test_template(db_session)
        section = create_test_section(db_session, template)
        parent = _parent(db_session, template, section, "KPI_PeopleVol")
        ensure_disability_subquestions(template_id=template.id, base_kpis=["KPI_PeopleVol"])
        kids = _children(db_session, parent)

        _, form_items, _ = _fetch_databank_tables_local(template.id, disability_base_kpis=["KPI_PeopleVol"])
        ids = disability_item_ids(form_items, ["KPI_PeopleVol"])
        assert ids == {"KPI_PeopleVol": {DDD: kids[DDD].id, WGQ: kids[WGQ].id}}

        _, without, _ = _fetch_databank_tables_local(template.id)
        assert disability_item_ids(without, ["KPI_PeopleVol"]) == {}

        kids[WGQ].archived = True
        db_session.commit()
        _, form_items, _ = _fetch_databank_tables_local(template.id, disability_base_kpis=["KPI_PeopleVol"])
        assert disability_item_ids(form_items, ["KPI_PeopleVol"]) == {"KPI_PeopleVol": {DDD: kids[DDD].id}}


def test_entry_form_assets_include_disability_followup(app):
    from plugins.fdrs.plugin import FdrsPlugin

    with app.app_context():
        urls = [asset["url"] for asset in FdrsPlugin().get_entry_form_assets(21)]
        assert any("fdrs-disability-followup.css" in url for url in urls)
        assert any("fdrs-disability-followup.js" in url for url in urls)
        assert FdrsPlugin().get_entry_form_assets(99) == []
