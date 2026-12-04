"""The Indicator matching tab reports how DREF application indicators line up with the bank."""

from __future__ import annotations

from io import BytesIO

import pytest

import plugins.emergency_operations_monitoring.models  # noqa: F401 — tables exist before the test schema is built
from plugins.emergency_operations_monitoring.models import (
    DrefGroup,
    DrefIndicator,
    DrefOperation,
    DrefPlan,
)
from plugins.emergency_operations_monitoring.services import matching

pytestmark = pytest.mark.db


def _operation(db_session, code: str, appeal_type: str, country: str = "Zedland") -> DrefOperation:
    operation = DrefOperation(
        appeal_code=code,
        disaster_name=f"{code} flood",
        appeal_type=appeal_type,
        country_name=country,
        operation_status="active",
        workflow_status="plan_draft",
    )
    db_session.add(operation)
    db_session.flush()
    return operation


def _plan(db_session, operation: DrefOperation, version: int, sector: str, indicators: list[dict], sector_in_bank=True):
    plan = DrefPlan(operation_id=operation.id, version=version, status="draft", source="generated")
    db_session.add(plan)
    db_session.flush()
    group = DrefGroup(plan_id=plan.id, key=sector.lower(), label=sector, sort_order=0, unmatched=not sector_in_bank)
    db_session.add(group)
    db_session.flush()
    for spec in indicators:
        db_session.add(DrefIndicator(group_id=group.id, **spec))
    db_session.flush()
    return plan


@pytest.fixture
def portfolio(db_session):
    """Two DREFs, an Imminent DREF with no indicators, and an Emergency Appeal that must be left out."""
    first = _operation(db_session, "MDRMAT01", "DREF")
    _plan(
        db_session,
        first,
        1,
        "Health",
        [{"title": "People reached with health services", "indicator_bank_id": 901, "unmatched": False}],
    )
    # The newest plan is the one that counts, so this replaces version 1 for the summary.
    _plan(
        db_session,
        first,
        2,
        "Health",
        [
            {"title": "People reached with health services", "indicator_bank_id": 901, "unmatched": False, "unit": "people"},
            {"title": "# of volunteers insured", "indicator_bank_id": 902, "unmatched": False, "bank_adapted": True},
            {"title": "Clinics opened this week", "unmatched": True},
            {"title": "=HYPERLINK(\"http://x\")", "unmatched": True},
        ],
    )
    second = _operation(db_session, "MDRMAT02", "I-DREF", country="Yland")
    _plan(
        db_session,
        second,
        1,
        "Shelter",
        [{"title": "Clinics opened this week", "unmatched": True}],
        sector_in_bank=False,
    )
    _operation(db_session, "MDRMAT03", "DREF", country="Xland")
    appeal = _operation(db_session, "MDRMAT04", "Emergency Appeal")
    _plan(db_session, appeal, 1, "Health", [{"title": "Bank indicator", "indicator_bank_id": 903, "unmatched": False}])
    db_session.commit()
    return [first, second]


def test_each_indicator_lands_in_one_state(db_session):
    matched = DrefIndicator(title="a", indicator_bank_id=1, unmatched=False, bank_adapted=False)
    adapted = DrefIndicator(title="b", indicator_bank_id=2, unmatched=False, bank_adapted=True)
    missing = DrefIndicator(title="c", indicator_bank_id=None, unmatched=True, bank_adapted=False)
    assert matching.match_state(matched) == matching.MATCHED
    assert matching.match_state(adapted) == matching.ADAPTED
    assert matching.match_state(missing) == matching.UNMATCHED


def test_the_summary_counts_drefs_only_and_the_current_plan(db_session, portfolio):
    operations = DrefOperation.query.order_by(DrefOperation.id).all()
    rows, drefs = matching.indicator_rows(operations)
    assert {operation.appeal_code for operation in drefs} == {"MDRMAT01", "MDRMAT02", "MDRMAT03"}
    assert "Bank indicator" not in {row["title"] for row in rows}
    assert {row["plan_version"] for row in rows if row["appeal_code"] == "MDRMAT01"} == {2}

    summary = matching.summarize(rows, drefs)
    overall = summary["overall"]
    assert overall["total"] == 5
    assert (overall["matched"], overall["adapted"], overall["unmatched"]) == (1, 1, 3)
    assert overall["rate"] == 40.0
    assert summary["dref_count"] == 3
    assert summary["without_indicators"] == 1
    assert summary["with_indicators"] == 2

    health = next(item for item in summary["sectors"] if item["label"] == "Health")
    assert (health["total"], health["unmatched"]) == (4, 2)
    # Sectors with the most misses come first.
    assert summary["sectors"][0]["label"] == "Health"

    # The DREF with no indicators is listed last, after the ones that do have some.
    assert [item["appeal_code"] for item in summary["operations"]][-1] == "MDRMAT03"
    clinics = next(item for item in summary["top_unmatched"] if item["title"] == "Clinics opened this week")
    assert (clinics["count"], clinics["operations"]) == (2, 2)

    linked = next(row for row in rows if row["title"] == "# of volunteers insured")
    assert linked["state"] == matching.ADAPTED
    shelter = next(row for row in rows if row["appeal_code"] == "MDRMAT02")
    assert shelter["sector_in_bank"] is False


def test_the_detailed_list_filters_by_state_text_and_sector(db_session, portfolio):
    rows, _drefs = matching.indicator_rows(DrefOperation.query.all())
    assert len(matching.filter_rows(rows, state="unmatched")) == 3
    assert len(matching.filter_rows(rows, state="nonsense")) == len(rows)
    assert [row["title"] for row in matching.filter_rows(rows, q="  VOLUNTEERS ")] == ["# of volunteers insured"]
    assert len(matching.filter_rows(rows, sector="Shelter")) == 1
    assert matching.filter_rows(rows, state="matched", sector="Shelter") == []


def _activate(app):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    return previous


def test_the_tab_shows_the_summary_and_the_detailed_list(app, db_session, portfolio, logged_in_sm_client):
    previous = _activate(app)
    try:
        plain = logged_in_sm_client.get("/emergency-operations/operations")
        assert plain.status_code == 200
        plain_body = plain.get_data(as_text=True)
        assert "Indicator matching" in plain_body
        assert "data-dref-matching" not in plain_body

        page = logged_in_sm_client.get("/emergency-operations/operations?tab=matching")
        assert page.status_code == 200
        body = page.get_data(as_text=True)
        assert "data-dref-matching" in body
        assert 'data-matching-count="total">5<' in body
        assert 'data-matching-count="unmatched">3<' in body
        assert "Titles with no match, most frequent first" in body
        assert "Clinics opened this week" in body
        assert "MDRMAT03" in body
        assert "MDRMAT04" not in body
        assert "Sector not in the indicator bank" in body
        assert "/emergency-operations/operations/indicator-matching/export" in body

        narrowed = logged_in_sm_client.get("/emergency-operations/operations?tab=matching&state=adapted")
        narrowed_body = narrowed.get_data(as_text=True)
        assert narrowed_body.count("data-matching-state=") == 1
        assert 'data-matching-state="adapted"' in narrowed_body
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_tab_has_no_dref_to_report_on_when_there_are_none(app, db_session, logged_in_sm_client):
    previous = _activate(app)
    try:
        page = logged_in_sm_client.get("/emergency-operations/operations?tab=matching")
        assert page.status_code == 200
        assert "No DREFs to analyse yet" in page.get_data(as_text=True)
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_list_pages_after_a_hundred_rows(app, db_session, logged_in_sm_client):
    operation = _operation(db_session, "MDRMAT10", "DREF")
    _plan(
        db_session,
        operation,
        1,
        "Health",
        [{"title": f"Indicator {number:03d}", "unmatched": True} for number in range(130)],
    )
    db_session.commit()
    previous = _activate(app)
    try:
        first = logged_in_sm_client.get("/emergency-operations/operations?tab=matching").get_data(as_text=True)
        assert first.count("data-matching-state=") == 100
        assert "1–100 / 130" in first
        second = logged_in_sm_client.get("/emergency-operations/operations?tab=matching&page=2").get_data(as_text=True)
        assert second.count("data-matching-state=") == 30
        beyond = logged_in_sm_client.get("/emergency-operations/operations?tab=matching&page=99").get_data(as_text=True)
        assert beyond.count("data-matching-state=") == 30
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_export_follows_the_filters_and_neutralises_formulas(app, db_session, portfolio, logged_in_sm_client):
    import openpyxl

    previous = _activate(app)
    try:
        response = logged_in_sm_client.get(
            "/emergency-operations/operations/indicator-matching/export?state=unmatched"
        )
        assert response.status_code == 200
        assert response.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        assert "dref-indicator-matching.xlsx" in response.headers.get("Content-Disposition", "")
        sheet = openpyxl.load_workbook(BytesIO(response.data)).active
        values = list(sheet.values)
        assert values[0][3] == "Indicator in the DREF"
        assert len(values) == 1 + 3
        assert {row[4] for row in values[1:]} == {"No match"}
        formula = next(row for row in values[1:] if "HYPERLINK" in str(row[3]))
        assert str(formula[3]).startswith("'=")
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_export_is_denied_to_anonymous_users(client):
    response = client.get("/emergency-operations/operations/indicator-matching/export")
    assert response.status_code in (302, 401, 403, 404)


def test_the_labels_exist_in_every_language():
    from plugins.emergency_operations_monitoring.i18n import CATALOG, translate

    assert set(CATALOG["fr"]) == set(CATALOG["es"]) == set(CATALOG["ar"])
    assert translate("Indicator matching", lang="fr") == "Correspondance des indicateurs"
    assert translate("No match", lang="es") == "Sin coincidencia"
    assert translate("Temporarily matched", lang="ar") == "مطابق مؤقتًا"
