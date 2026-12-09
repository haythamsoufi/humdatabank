"""The settings button that fills MDRNP022 with invented monitoring data for a presentation."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest

import plugins.emergency_operations_monitoring.models  # noqa: F401 — tables exist before the test schema is built
from app.extensions import db
from plugins.emergency_operations_monitoring.access import Actor
from plugins.emergency_operations_monitoring.models import (
    DrefActivity,
    DrefActivityUpdate,
    DrefChangeRequest,
    DrefDateHistory,
    DrefDelay,
    DrefDraft,
    DrefFeedback,
    DrefFundsEvent,
    DrefGroup,
    DrefIndicator,
    DrefIndicatorValue,
    DrefOperation,
    DrefPeriod,
    DrefPlan,
    DrefProcurement,
    DrefReport,
    DrefRisk,
)
from plugins.emergency_operations_monitoring.services import go_sync
from plugins.emergency_operations_monitoring.services.demo_seed import (
    DEMO_APPEAL_CODE,
    DEMO_APPEAL_CODES,
    DemoSeedError,
    demo_state,
    demo_states,
    seed_demo_monitoring,
)
from plugins.emergency_operations_monitoring.services.drafts import build_payload, generate_draft
from plugins.emergency_operations_monitoring.services.plans import latest_plan
from plugins.emergency_operations_monitoring.tests.test_emergency_appeals import _appeal, _feed
from plugins.emergency_operations_monitoring.tests.test_workflow import _row as _dref_row
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 9)
DEMO_DREF_CODE = "MDRBD041"


def _button_disabled(page: str, code: str) -> bool:
    """True when the seed button of this demo operation carries the ``disabled`` attribute."""
    tag = page.split(f'id="dref-demo-seed-start-{code}"', 1)[1].split(">", 1)[0]
    return re.search(r"\sdisabled(\s|=|$)", tag) is not None


@pytest.fixture
def nepal_appeal(db_session):
    """MDRNP022 as a GO sync stores it: an active Emergency Appeal for Nepal, with no sectors or activities."""
    create_test_country(db_session, name="Nepal", iso3="NPL", region="Asia Pacific")
    go_sync.sync_from_go(
        _feed(
            [
                _appeal(
                    id="9022",
                    name="Nepal - Floods and Landslides",
                    code=DEMO_APPEAL_CODE,
                    country={"iso3": "NPL", "name": "Nepal"},
                    start_date="2026-03-01T00:00:00Z",
                    end_date="2027-08-31T00:00:00Z",
                    amount_requested=12000000.0,
                    num_beneficiaries=400000,
                )
            ]
        )
    )
    return DrefOperation.query.filter_by(appeal_code=DEMO_APPEAL_CODE).one()


def _seed(**kwargs):
    return seed_demo_monitoring(today=TODAY, **kwargs)


def _counts(operation_id: int) -> dict:
    plan = latest_plan(operation_id)
    group_ids = [row.id for row in DrefGroup.query.filter_by(plan_id=plan.id)]
    return {
        "plans": DrefPlan.query.filter_by(operation_id=operation_id).count(),
        "demo_plans": DrefPlan.query.filter_by(operation_id=operation_id, source="demo").count(),
        "groups": len(group_ids),
        "activities": DrefActivity.query.filter(DrefActivity.group_id.in_(group_ids)).count(),
        "indicators": DrefIndicator.query.filter(DrefIndicator.group_id.in_(group_ids)).count(),
        "periods": DrefPeriod.query.filter_by(operation_id=operation_id).count(),
        "reports": DrefReport.query.filter_by(operation_id=operation_id).count(),
        "updates": DrefActivityUpdate.query.count(),
        "values": DrefIndicatorValue.query.count(),
        "delays": DrefDelay.query.filter_by(operation_id=operation_id).count(),
        "procurement": DrefProcurement.query.filter_by(operation_id=operation_id).count(),
        "feedback": DrefFeedback.query.filter_by(operation_id=operation_id).count(),
        "risks": DrefRisk.query.filter_by(operation_id=operation_id).count(),
        "funds": DrefFundsEvent.query.filter_by(operation_id=operation_id).count(),
        "changes": DrefChangeRequest.query.filter_by(operation_id=operation_id).count(),
    }


def test_an_appeal_that_is_not_stored_cannot_be_seeded(db_session):
    with pytest.raises(DemoSeedError, match="MDRNP022 is not stored yet"):
        _seed()
    assert demo_state()["operation"] is None


def test_an_appeal_without_dates_or_one_that_has_not_started_is_refused(nepal_appeal):
    nepal_appeal.end_date = None
    db.session.commit()
    with pytest.raises(DemoSeedError, match="no start or end date"):
        _seed()
    nepal_appeal.end_date = date(2027, 8, 31)
    db.session.commit()
    with pytest.raises(DemoSeedError, match="has not started yet"):
        seed_demo_monitoring(today=date(2026, 1, 15))
    # A refused seed changes nothing.
    assert DrefPlan.query.filter_by(operation_id=nepal_appeal.id, source="demo").count() == 0


def test_the_seed_confirms_a_plan_and_files_four_periods(nepal_appeal):
    user = create_test_user(db.session, email="demo-seeder@example.com")
    summary = _seed(user_id=user.id)
    operation = db.session.get(DrefOperation, nepal_appeal.id)

    assert summary["appeal_code"] == "MDRNP022"
    assert summary["periods"] == summary["reports"] == 4
    assert operation.workflow_status == "monitoring"
    assert operation.reporting_start == date(2026, 8, 1)
    assert operation.funds_received is True and operation.funds_received_on is not None

    plan = latest_plan(operation.id)
    assert (plan.status, plan.source, plan.version) == ("validated", "demo", summary["plan_version"])
    assert plan.validated_by_user_id == user.id
    # The plan GO's sync wrote stays as an earlier version.
    assert DrefPlan.query.filter_by(operation_id=operation.id).count() == 2

    counts = _counts(operation.id)
    assert counts["groups"] == summary["sectors"] == 7
    assert counts["activities"] == summary["activities"] > 15
    assert counts["indicators"] == summary["indicators"] > 8
    assert (counts["delays"], counts["procurement"], counts["feedback"], counts["risks"], counts["funds"]) == (3, 6, 4, 5, 1)

    groups = {row.key: row for row in DrefGroup.query.filter_by(plan_id=plan.id)}
    assert sum(Decimal(row.budget_chf) for row in groups.values()) <= Decimal(operation.total_approved)
    assert sum(Decimal(row.budget_chf) for row in groups.values()) > Decimal(operation.total_approved) * Decimal("0.95")
    assert all(row.people_targeted for key, row in groups.items() if key != "national_society_strengthening")
    for activity in DrefActivity.query.filter(DrefActivity.group_id.in_([row.id for row in groups.values()])):
        assert activity.indicator_id is not None
        assert operation.start_date <= activity.end_date <= operation.end_date


def test_the_four_periods_move_through_the_review_steps(nepal_appeal):
    _seed()
    periods = DrefPeriod.query.filter_by(operation_id=nepal_appeal.id).order_by(DrefPeriod.sequence).all()
    reports = {row.period_id: row for row in DrefReport.query.filter_by(operation_id=nepal_appeal.id)}

    filed = periods[:4]
    assert [(row.start_date, row.end_date) for row in filed] == [
        (date(2026, 8, 1), date(2026, 8, 31)),
        (date(2026, 9, 1), date(2026, 9, 30)),
        (date(2026, 10, 1), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 30)),
    ]
    assert [reports[row.id].status for row in filed] == ["reviewed", "reviewed", "validated", "submitted"]
    assert all(row.status == "submitted" for row in filed)
    assert reports[filed[0].id].reviewed_at is not None
    assert reports[filed[2].id].validated_at is not None and reports[filed[2].id].reviewed_at is None
    assert reports[filed[3].id].submitted_at is not None and reports[filed[3].id].validated_at is None
    # The current month is still open and has nothing filed.
    assert periods[4].start_date == date(2026, 12, 1)
    assert periods[4].status == "open" and periods[4].id not in reports

    spent = [Decimal(reports[row.id].expenditure_total) for row in filed]
    assert spent == sorted(spent) and spent[0] > 0 and spent[-1] > spent[0]
    assert all(reports[row.id].narrative for row in filed)


def test_progress_is_cumulative_and_tells_a_story(nepal_appeal):
    _seed()
    plan = latest_plan(nepal_appeal.id)
    activities = {
        row.title: row
        for row in DrefActivity.query.join(DrefGroup, DrefActivity.group_id == DrefGroup.id).filter(DrefGroup.plan_id == plan.id)
    }
    assert {row.status for row in activities.values()} >= {"completed", "ongoing", "delayed", "planned"}
    assert activities["Distribute multi-purpose cash grants"].status == "ongoing"
    assert activities["Procure emergency shelter kits and tarpaulins"].status == "completed"
    assert activities["Procure emergency shelter kits and tarpaulins"].percent == 100

    periods = DrefPeriod.query.filter_by(operation_id=nepal_appeal.id).order_by(DrefPeriod.sequence).limit(4).all()
    reports = [DrefReport.query.filter_by(period_id=row.id).one() for row in periods]
    for activity in activities.values():
        percents = [
            DrefActivityUpdate.query.filter_by(report_id=report.id, activity_id=activity.id).one().percent
            for report in reports
        ]
        assert percents == sorted(percents), activity.title
    blocked = [
        DrefActivityUpdate.query.filter_by(report_id=report.id, activity_id=activities["Distribute multi-purpose cash grants"].id).one()
        for report in reports
    ]
    assert [row.status for row in blocked] == ["planned", "planned", "blocked", "ongoing"]

    # People are reached by direct delivery. A procurement step has nobody to count and says why.
    kits = DrefActivityUpdate.query.filter_by(
        report_id=reports[-1].id, activity_id=activities["Distribute emergency shelter kits to affected households"].id
    ).one()
    assert kits.people_households and kits.people_individuals == kits.people_households * 5
    assert set(kits.disaggregation) == {"women", "men", "girls", "boys"}
    assert kits.expenditure and kits.expenditure > 0
    procured = DrefActivityUpdate.query.filter_by(
        report_id=reports[-1].id, activity_id=activities["Procure emergency shelter kits and tarpaulins"].id
    ).one()
    assert procured.people_individuals is None and procured.disaggregation_na is True
    assert procured.disaggregation["reason"]

    # Each period reports an actual for every indicator, and the actuals only grow.
    indicator_ids = [row.id for row in DrefIndicator.query.filter(DrefIndicator.group_id.in_(
        [row.id for row in DrefGroup.query.filter_by(plan_id=plan.id)]
    ))]
    for indicator_id in indicator_ids:
        actuals = [
            DrefIndicatorValue.query.filter_by(report_id=report.id, indicator_id=indicator_id).one().actual
            for report in reports
        ]
        assert actuals == sorted(actuals)
    assert any(actual > 0 for actual in actuals)


def test_changes_delays_and_the_pending_sign_off_are_recorded(nepal_appeal):
    user = create_test_user(db.session, email="demo-changes@example.com")
    _seed(user_id=user.id)
    changes = DrefChangeRequest.query.filter_by(operation_id=nepal_appeal.id).order_by(DrefChangeRequest.id).all()
    assert sorted(row.status for row in changes) == ["approved", "pending"]
    pending = next(row for row in changes if row.status == "pending")
    assert (pending.target_type, pending.field, pending.within_bounds) == ("group", "budget_chf", False)
    assert Decimal(pending.new_value) > Decimal(pending.old_value)
    assert pending.justification

    history = DrefDateHistory.query.one()
    assert history.field == "end_date" and history.old_value < history.new_value and history.justification
    assert DrefDelay.query.filter(DrefDelay.report_id.isnot(None), DrefDelay.activity_id.isnot(None)).count() == 3
    assert {row.milestone for row in DrefProcurement.query.filter_by(operation_id=nepal_appeal.id)} == {
        "distributed",
        "received",
        "ordered",
        "requested",
    }
    risks = DrefRisk.query.filter_by(operation_id=nepal_appeal.id).all()
    assert all(row.mitigation == "" for row in risks if row.status == "open")
    assert all(row.mitigation for row in risks if row.status != "open")


def test_project_cycles_are_opened_and_match_the_filed_reports(nepal_appeal):
    from app.models.assignments import AssignmentEntityStatus
    from app.models.enums import AssignmentEntityStatusValue

    summary = _seed()
    periods = DrefPeriod.query.filter_by(operation_id=nepal_appeal.id).order_by(DrefPeriod.sequence).all()
    assert summary["cycles_opened"] == len(periods)
    assert all(row.assigned_form_id for row in periods)
    statuses = [
        AssignmentEntityStatus.query.filter_by(assigned_form_id=row.assigned_form_id).one().status for row in periods[:5]
    ]
    assert statuses == [
        AssignmentEntityStatusValue.approved,
        AssignmentEntityStatusValue.approved,
        AssignmentEntityStatusValue.approved,
        AssignmentEntityStatusValue.submitted,
        AssignmentEntityStatusValue.pending,
    ]


def test_seeding_again_replaces_the_data_and_keeps_the_drafts(nepal_appeal):
    first = _seed()
    before = _counts(nepal_appeal.id)
    actor = Actor(create_test_user(db.session, email="demo-actor@example.com").id, True, frozenset(), frozenset(), {})
    draft = generate_draft(db.session.get(DrefOperation, nepal_appeal.id), "operational_update", actor)
    assert draft["ok"]

    second = _seed()
    after = _counts(nepal_appeal.id)
    assert after == before
    assert after["demo_plans"] == 1
    assert second["plan_version"] == first["plan_version"]
    assert [row.id for row in DrefDraft.query.filter_by(operation_id=nepal_appeal.id)] == [draft["draft_id"]]


def test_the_seed_gives_the_narrative_everything_it_reads(nepal_appeal):
    _seed()
    operation = db.session.get(DrefOperation, nepal_appeal.id)
    payload = build_payload(operation)

    assert payload["period_count"] >= 12
    assert len(payload["monitoring_reports"]) == 4
    assert all(row["url"].startswith("/assignment/") for row in payload["monitoring_reports"])
    assert payload["expenditure_reported_chf"] > 0
    summary = payload["progress_summary"]
    assert summary["activities"] > 15
    assert set(summary["activities_by_status"]) >= {"completed", "ongoing", "delayed"}
    assert len(summary["indicators_reported"]) >= 8
    assert 0 < summary["budget_used_percent"] < 100
    assert len(payload["delays"]) == 3 and len(payload["procurement"]) == 6
    assert len(payload["risks"]) == 5
    assert payload["pending_change_count"] == 1
    assert len(payload["date_changes"]) == 1
    assert payload["funds_received"] is True
    history = [row for row in payload["history"] if row["report_status"]]
    assert len(history) == 4
    assert history[-1]["activities"] and history[-1]["indicators"]
    assert any(item["note"] for row in history for item in row["activities"])


def test_a_data_only_report_and_its_page_render_from_the_seed(app, nepal_appeal, logged_in_sm_client):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    try:
        _seed()
        operation_id = nepal_appeal.id
        for tab in ("overview", "plan", "reporting", "changes", "team"):
            page = logged_in_sm_client.get(f"/emergency-operations/operations/{operation_id}?tab={tab}")
            assert page.status_code == 200, tab
        body = logged_in_sm_client.get(f"/emergency-operations/operations/{operation_id}?tab=plan").get_data(as_text=True)
        # An emergency appeal's plan screen lists sectors and indicators; the activities sit under them.
        assert "Number of households receiving multi-purpose cash assistance" in body
        assert "Demo data" in body

        created = logged_in_sm_client.post(
            f"/emergency-operations/operations/{operation_id}/drafts",
            data={"kind": "operational_update", "narrative": "none"},
            follow_redirects=True,
        )
        assert created.status_code == 200
        text = created.get_data(as_text=True)
        assert "MDRNP022" in text
        draft = DrefDraft.query.filter_by(operation_id=operation_id).one()
        page = logged_in_sm_client.get(f"/emergency-operations/operations/{operation_id}/drafts/{draft.id}")
        assert page.status_code == 200
        assert "Distribute emergency shelter kits to affected households" in page.get_data(as_text=True)
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_settings_button_seeds_the_appeal(app, nepal_appeal, logged_in_sm_client):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    url = "/admin/plugins/emergency_operations_monitoring/settings"
    try:
        before = logged_in_sm_client.get(f"{url}?tab=demo")
        assert before.status_code == 200
        page = before.get_data(as_text=True)
        assert 'id="panel-demo"' in page
        assert 'data-tab="demo"' in page
        assert 'id="dref-demo-seed-form-MDRNP022"' in page
        assert 'id="dref-demo-seed-form-MDRBD041"' in page
        assert "Fake data. Use it on staging only." in page
        assert "demo_seed.js" in page
        assert "No demo data yet" in page
        assert not _button_disabled(page, "MDRNP022")
        # The DREF is not stored in this test, so its button is off.
        assert _button_disabled(page, "MDRBD041")

        posted = logged_in_sm_client.post(url, data={"action": "seed_demo", "tab": "demo"}, follow_redirects=True)
        assert posted.status_code == 200
        body = posted.get_data(as_text=True)
        assert "Demo data added to MDRNP022" in body
        assert "4 filed reports" in body
        assert 'id="panel-demo"' in body and "Demo data is in place (4 reports)" in body
        assert "Seed demo data again" in body
        assert demo_state()["seeded"] is True
        assert DrefReport.query.filter_by(operation_id=nepal_appeal.id).count() == 4

        again = logged_in_sm_client.post(url, data={"action": "seed_demo", "tab": "demo"}, follow_redirects=True)
        assert "Demo data added to MDRNP022" in again.get_data(as_text=True)
        assert DrefPlan.query.filter_by(operation_id=nepal_appeal.id, source="demo").count() == 1
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_settings_button_says_so_when_the_appeal_is_missing(app, db_session, logged_in_sm_client):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    url = "/admin/plugins/emergency_operations_monitoring/settings"
    try:
        page = logged_in_sm_client.get(f"{url}?tab=demo").get_data(as_text=True)
        assert "Not stored yet. Run Sync from GO first." in page
        assert _button_disabled(page, "MDRNP022") and _button_disabled(page, "MDRBD041")

        posted = logged_in_sm_client.post(url, data={"action": "seed_demo", "tab": "demo"}, follow_redirects=True)
        assert "Appeal MDRNP022 is not stored yet" in posted.get_data(as_text=True)
        dref = logged_in_sm_client.post(
            url, data={"action": "seed_demo", "tab": "demo", "appeal_code": "MDRBD041"}, follow_redirects=True
        )
        assert "Appeal MDRBD041 is not stored yet" in dref.get_data(as_text=True)
    finally:
        app.plugin_manager.active_plugins = previous


# --- the DREF ----------------------------------------------------------------------------------------


@pytest.fixture
def bangladesh_dref(db_session):
    """MDRBD041 as a GO sync stores it: an active DREF for Bangladesh with one sector from its application."""
    create_test_country(db_session, name="Bangladesh", iso3="BGD", region="Asia Pacific")
    go_sync.apply_rows(
        [
            _dref_row(
                appeal_code=DEMO_DREF_CODE,
                country="Bangladesh",
                country_iso3="BGD",
                disaster_name="Bangladesh Floods",
                total_approved=480000,
                amount_approved=480000,
                people_targeted=30000,
                start_date_of_operation="2026-06-01",
                end_date_of_operation="2027-05-31",
                operation_timeframe=12,
                date_of_approval="2026-06-05",
            )
        ]
    )
    return DrefOperation.query.filter_by(appeal_code=DEMO_DREF_CODE).one()


def test_the_demo_offers_an_appeal_and_a_dref():
    assert DEMO_APPEAL_CODES == ("MDRNP022", "MDRBD041")
    assert [row["appeal_code"] for row in demo_states()] == list(DEMO_APPEAL_CODES)


def test_a_dref_is_seeded_with_a_plan_four_periods_and_the_operation_records(bangladesh_dref):
    before_plans = DrefPlan.query.filter_by(operation_id=bangladesh_dref.id).count()
    summary = _seed(appeal_code=DEMO_DREF_CODE)
    operation = db.session.get(DrefOperation, bangladesh_dref.id)

    assert operation.appeal_type == "DREF"
    assert summary["appeal_code"] == "MDRBD041"
    assert summary["periods"] == summary["reports"] == 4
    assert operation.workflow_status == "monitoring"
    plan = latest_plan(operation.id)
    assert plan.source == "demo" and plan.status == "validated"
    # GO's own plan stays as an earlier version.
    assert DrefPlan.query.filter_by(operation_id=operation.id).count() == before_plans + 1

    counts = _counts(operation.id)
    assert counts["groups"] == 7 and counts["activities"] == 22 and counts["indicators"] == 11
    assert counts["delays"] == 3 and counts["procurement"] == 6 and counts["feedback"] == 4
    assert counts["risks"] == 5 and counts["funds"] == 1 and counts["changes"] == 2

    periods = DrefPeriod.query.filter_by(operation_id=operation.id).order_by(DrefPeriod.sequence).limit(4).all()
    assert [row.start_date for row in periods] == [date(2026, 8, 1), date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)]
    statuses = [DrefReport.query.filter_by(period_id=row.id).one().status for row in periods]
    assert statuses == ["reviewed", "reviewed", "validated", "submitted"]

    # Budgets follow the DREF's own, much smaller, approved amount.
    budgets = [row.budget_chf for row in DrefGroup.query.filter_by(plan_id=plan.id)]
    assert abs(sum(budgets) - Decimal("480000")) <= Decimal("7000")


def test_a_dref_seed_is_repeatable_and_feeds_the_narrative(bangladesh_dref):
    _seed(appeal_code=DEMO_DREF_CODE)
    first = _counts(bangladesh_dref.id)
    _seed(appeal_code=DEMO_DREF_CODE)
    assert _counts(bangladesh_dref.id)["demo_plans"] == 1
    assert _counts(bangladesh_dref.id)["reports"] == first["reports"] == 4

    payload = build_payload(db.session.get(DrefOperation, bangladesh_dref.id))
    assert payload["appeal_code"] == "MDRBD041" and payload["appeal_type"] == "DREF"
    assert len(payload["delays"]) == 3 and len(payload["risks"]) == 5
    assert payload["pending_change_count"] == 1
    history = [row for row in payload["history"] if row["report_status"]]
    assert len(history) == 4 and history[-1]["activities"]


def test_seeding_one_operation_leaves_the_other_alone(nepal_appeal, bangladesh_dref):
    _seed(appeal_code=DEMO_DREF_CODE)
    assert DrefReport.query.filter_by(operation_id=nepal_appeal.id).count() == 0
    _seed()
    assert DrefReport.query.filter_by(operation_id=bangladesh_dref.id).count() == 4
    assert DrefReport.query.filter_by(operation_id=nepal_appeal.id).count() == 4
    states = {row["appeal_code"]: row for row in demo_states()}
    assert states["MDRNP022"]["seeded"] and states["MDRBD041"]["seeded"]


def test_the_settings_button_seeds_the_dref(app, bangladesh_dref, logged_in_sm_client):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    url = "/admin/plugins/emergency_operations_monitoring/settings"
    try:
        page = logged_in_sm_client.get(f"{url}?tab=demo").get_data(as_text=True)
        assert not _button_disabled(page, "MDRBD041")
        assert _button_disabled(page, "MDRNP022")

        posted = logged_in_sm_client.post(
            url, data={"action": "seed_demo", "tab": "demo", "appeal_code": "MDRBD041"}, follow_redirects=True
        )
        body = posted.get_data(as_text=True)
        assert "Demo data added to MDRBD041" in body and "4 filed reports" in body
        assert DrefReport.query.filter_by(operation_id=bangladesh_dref.id).count() == 4

        # A DREF plan lists its activities on the plan tab, and a data-only draft can be made.
        operation_id = bangladesh_dref.id
        plan_body = logged_in_sm_client.get(
            f"/emergency-operations/operations/{operation_id}?tab=plan"
        ).get_data(as_text=True)
        assert "Distribute multi-purpose cash grants" in plan_body
        created = logged_in_sm_client.post(
            f"/emergency-operations/operations/{operation_id}/drafts",
            data={"kind": "operational_update", "narrative": "none"},
            follow_redirects=True,
        )
        assert created.status_code == 200
        assert DrefDraft.query.filter_by(operation_id=operation_id).count() == 1
    finally:
        app.plugin_manager.active_plugins = previous


def test_only_the_demo_operations_can_be_seeded_from_the_page(app, nepal_appeal, logged_in_sm_client):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    try:
        posted = logged_in_sm_client.post(
            "/admin/plugins/emergency_operations_monitoring/settings",
            data={"action": "seed_demo", "tab": "demo", "appeal_code": "MDRXX999"},
            follow_redirects=True,
        )
        assert "Only the demo operations can be seeded." in posted.get_data(as_text=True)
        assert DrefReport.query.count() == 0
    finally:
        app.plugin_manager.active_plugins = previous


def test_the_demo_seed_is_denied_to_anonymous_users(client):
    response = client.post(
        "/admin/plugins/emergency_operations_monitoring/settings", data={"action": "seed_demo"}
    )
    assert response.status_code in (302, 401, 403, 404)
    assert DrefReport.query.count() == 0
