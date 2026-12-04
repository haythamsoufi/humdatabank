"""An Emergency Appeal that began as a DREF is flagged on the operations list and its own page."""

from __future__ import annotations

import pytest

import plugins.emergency_operations_monitoring.models  # noqa: F401 — tables exist before the test schema is built
from plugins.emergency_operations_monitoring.models import DrefBaseline, DrefOperation
from plugins.emergency_operations_monitoring.services.origin import dref_origins

pytestmark = pytest.mark.db


def _operation(db_session, code: str, appeal_type: str, stages: list[tuple[str, str]]) -> DrefOperation:
    operation = DrefOperation(
        appeal_code=code,
        disaster_name=f"{code} event",
        appeal_type=appeal_type,
        country_name="Zedland",
        operation_status="active",
    )
    db_session.add(operation)
    db_session.flush()
    for go_stage_id, stage in stages:
        db_session.add(DrefBaseline(operation_id=operation.id, go_stage_id=go_stage_id, stage=stage))
    db_session.flush()
    return operation


@pytest.fixture
def operations(db_session):
    rows = {
        "converted": _operation(
            db_session,
            "MDRORG01",
            "Emergency Appeal",
            [
                ("Dref-9001", "Application"),
                ("DrefOperationalUpdate-9001", "Operational Update 1"),
                ("Appeal-9001", "Emergency Appeal"),
            ],
        ),
        "appeal_only": _operation(db_session, "MDRORG02", "Emergency Appeal", [("Appeal-9002", "Emergency Appeal")]),
        "dref_only_loan": _operation(db_session, "MDRORG03", "Emergency Appeal", [("Dref-9003", "Application")]),
        "plain_dref": _operation(db_session, "MDRORG04", "DREF", [("Dref-9004", "Application")]),
        "dref_with_appeal_stage": _operation(
            db_session, "MDRORG05", "DREF", [("Dref-9005", "Application"), ("Appeal-9005", "Emergency Appeal")]
        ),
    }
    db_session.commit()
    return rows


def test_only_an_appeal_with_dref_stages_is_flagged(db_session, operations):
    found = dref_origins(DrefOperation.query.all())
    assert found == {operations["converted"].id: ["Application", "Operational Update 1"]}


def test_no_operations_means_no_flags(db_session):
    assert dref_origins([]) == {}


def _activate(app):
    from app.plugins.lifecycle_store import save_active_plugin_ids

    previous = set(app.plugin_manager.active_plugins)
    save_active_plugin_ids(sorted(previous | {"emergency_operations_monitoring"}))
    app.plugin_manager.sync_activation_state()
    return previous


def test_the_list_and_the_operation_page_show_the_flag(app, db_session, operations, logged_in_sm_client):
    previous = _activate(app)
    try:
        page = logged_in_sm_client.get("/emergency-operations/operations")
        assert page.status_code == 200
        body = page.get_data(as_text=True)
        assert body.count("data-dref-origin") == 1
        assert "From DREF" in body
        assert "Started as a DREF. Stages stored: Application, Operational Update 1" in body

        flagged = logged_in_sm_client.get(f"/emergency-operations/operations/{operations['converted'].id}")
        assert "Started as a DREF" in flagged.get_data(as_text=True)
        plain = logged_in_sm_client.get(f"/emergency-operations/operations/{operations['appeal_only'].id}")
        assert "Started as a DREF" not in plain.get_data(as_text=True)
    finally:
        app.plugin_manager.active_plugins = previous
