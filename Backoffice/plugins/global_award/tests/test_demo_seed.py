"""Invented Y1Q1 reporting data, refused outside development and staging."""

from __future__ import annotations

import re

import pytest

from app.extensions import db
from app.models import (
    AssignedForm,
    AssignmentEntityStatus,
    FormData,
    FormItem,
    FormSection,
    FormTemplate,
    FormTemplateVersion,
    LookupList,
    LookupListRow,
    Project,
    RepeatGroupData,
    RepeatGroupInstance,
)
from app.models.enums import AssignmentScope, EntityType, FormTemplateVersionStatusValue
from plugins.global_award.activations import GATE_KEY, NAME_KEYS
from plugins.global_award.analysis.data import build_analysis
from plugins.global_award.constants import PORTFOLIO, TEMPLATE_NAME, TEMPLATE_NAME_SLOTS
from plugins.global_award.importer.apply import P1A_REPEAT_KEY
from plugins.global_award.demo_seed import (
    SEED_SLOT,
    DemoSeedError,
    seed_refusal_reason,
    seed_test_data,
)
from plugins.global_award.constants import NFI_LOOKUP_DISPLAY_COLUMN, NFI_LOOKUP_LIST_NAME
from plugins.global_award.entry_forms import item_type_matrix_config, monthly_matrix_config, survey_category_matrix_config
from plugins.global_award.importer.apply import _BASE_CONFIG
from tests.factories import create_test_country, create_test_user

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _isolated_storage(folders):
    """Keep the seed marker off the development plugin storage."""
    return folders


def test_seed_is_refused_outside_development_and_staging(app):
    app.config["TESTING"] = False
    app.config["FLASK_CONFIG"] = "production"
    try:
        reason = seed_refusal_reason()
        assert reason and "development or staging" in reason
        with pytest.raises(DemoSeedError, match="development or staging"):
            seed_test_data()
    finally:
        app.config["TESTING"] = True


def _item(template, version, section, *, label, order, item_type, marc, matrix=None):
    config = {**_BASE_CONFIG, "marc": marc}
    if matrix is not None:
        config["matrix_config"] = matrix
    row = FormItem(
        template_id=template.id,
        section_id=section.id,
        version_id=version.id,
        label=label,
        order=order,
        item_type=item_type,
        config=config,
    )
    db.session.add(row)
    db.session.flush()
    return row


@pytest.fixture
def award(db_session):
    """A published Global Award template, eight country projects, and Y1Q1 reports."""
    user = create_test_user(db_session)
    template = FormTemplate(created_by=user.id, owned_by=user.id)
    db.session.add(template)
    db.session.flush()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=TEMPLATE_NAME,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id

    goal = FormSection(
        template_id=template.id, version_id=version.id, name="Goal", order=1,
        section_type="standard", config={"marc": {"key": "goal"}},
    )
    cross = FormSection(
        template_id=template.id, version_id=version.id, name="Cross-cutting", order=2,
        section_type="standard", config={"marc": {"key": "cross-cutting"}},
    )
    db.session.add_all([goal, cross])
    db.session.flush()

    monthly = monthly_matrix_config(type("Q", (), {"disaggregation": "Sex", "measurement_type": "Number"})())
    _item(
        template, version, goal, label="People reached", order=1, item_type="matrix",
        marc={"key": "id:g-01", "code": "G-01", "name": "People reached", "section": "goal",
              "entry": {"kind": "monthly", "month_rule": "sum", "matrix_config": monthly},
              "question": {"representative": True, "indicator_value": True}},
        matrix=monthly,
    )
    _item(
        template, version, goal, label="Preparedness reviewed", order=2, item_type="yesno",
        marc={"key": "id:o1-oc1-1-01", "code": "O1-OC1.1-01", "name": "Preparedness reviewed",
              "section": "goal", "question": {"representative": True, "indicator_value": True}},
    )
    survey = survey_category_matrix_config(["Poor", "Borderline", "Acceptable"])
    _item(
        template, version, cross, label="Food consumption", order=3, item_type="matrix",
        marc={"key": "id:cc-food-02", "code": "CC-FOOD-02", "name": "Food consumption",
              "section": "cross-cutting",
              "entry": {"kind": "survey_category", "matrix_config": survey},
              "question": {"representative": True, "indicator_value": True},
              "activation_check": "sum"},
        matrix=survey,
    )
    _item(
        template, version, cross, label=GATE_KEY, order=4, item_type="yesno",
        marc={"key": GATE_KEY},
    )
    for slot, key in NAME_KEYS.items():
        _item(template, version, cross, label=key, order=4 + slot / 10, item_type="text", marc={"key": key})
    for suffix, order in (("non_activation", 3.1), ("activation_1", 3.2), ("activation_2", 3.3)):
        _item(
            template, version, cross, label=f"Food consumption — {suffix}", order=order, item_type="matrix",
            marc={"key": f"id:cc-food-02:{suffix}", "code": "CC-FOOD-02"}, matrix=survey,
        )
    lookup = LookupList(
        name=NFI_LOOKUP_LIST_NAME,
        columns_config=[{"name": NFI_LOOKUP_DISPLAY_COLUMN, "type": "string"}],
    )
    db.session.add(lookup)
    db.session.flush()
    blankets = LookupListRow(
        lookup_list_id=lookup.id, order=0, data={NFI_LOOKUP_DISPLAY_COLUMN: "Blankets"}
    )
    kitchen = LookupListRow(
        lookup_list_id=lookup.id, order=1, data={NFI_LOOKUP_DISPLAY_COLUMN: "Kitchen sets"}
    )
    db.session.add_all([blankets, kitchen])
    db.session.flush()
    nfi = item_type_matrix_config(type("Q", (), {"disaggregation": "Item type; month", "measurement_type": "Number"})())
    nfi["lookup_list_id"] = str(lookup.id)
    nfi_item = _item(
        template, version, cross, label="NFI items", order=7, item_type="matrix",
        marc={"key": "id:cc-shl-01", "code": "CC-SHL-01", "name": "NFI items",
              "section": "cross-cutting",
              "entry": {"kind": "item_type", "matrix_config": nfi},
              "question": {"representative": True, "indicator_value": True},
              "activation_check": "sum"},
        matrix=nfi,
    )
    for suffix, order in (("non_activation", 7.1), ("activation_1", 7.2), ("activation_2", 7.3)):
        _item(
            template, version, cross, label=f"NFI items — {suffix}", order=order, item_type="matrix",
            marc={"key": f"id:cc-shl-01:{suffix}", "code": "CC-SHL-01"}, matrix=nfi,
        )

    projects = []
    for index in range(8):
        country = create_test_country(
            db_session, name=f"Seedland {index}", iso3=f"S{index:02d}", iso2=f"S{index}", region="Africa"
        )
        project = Project(
            reference=f"GA-S{index:02d}",
            portfolio=PORTFOLIO,
            title=f"Seedland {index}",
            country_id=country.id,
            status="Open",
            plan_data={
                "indicators": [{"key": "id:g-01", "code": "G-01", "target": 1000}],
                "sectoral": {"sectors": ["WASH"]},
                "analysis_lines": [],
            },
        )
        db.session.add(project)
        db.session.flush()
        assigned = AssignedForm(
            template_id=template.id,
            period_name=f"{project.reference} · {SEED_SLOT}",
            scope=AssignmentScope.project_cycle.value,
            project_id=project.id,
            is_active=True,
        )
        db.session.add(assigned)
        db.session.flush()
        db.session.add(
            AssignmentEntityStatus(
                assigned_form_id=assigned.id,
                entity_type=EntityType.project.value,
                entity_id=project.id,
                status="pending",
            )
        )
        projects.append(project)
    db.session.commit()
    return {
        "user": user,
        "projects": projects,
        "template": template,
        "nfi_item": nfi_item,
        "blankets_id": str(blankets.id),
        "kitchen_id": str(kitchen.id),
    }


def test_seed_fills_every_indicator_status_and_the_activation_table(award):
    summary = seed_test_data()
    assert summary["reports"] == 8
    assert summary["filled"] >= 6
    assert set(summary["statuses"]) >= {"approved", "submitted", "in_progress", "pending"}

    analysis = build_analysis()
    assert analysis["ready"] is True
    assert analysis["briefing"]["findings"]
    assert analysis["briefing"]["reporting"]["slot"]
    people = next(row for row in analysis["kpis"] if row["id"] == "people")
    assert people["value"] not in {"—", "0", None}
    submitted = next(row for row in analysis["kpis"] if row["id"] == "reports")
    assert submitted["value"] != "0 / 8"

    indicators = {row["code"]: row for row in analysis["indicators"]}
    assert indicators["G-01"]["actual"] not in (None, 0)
    assert indicators["G-01"]["countries_reported"] >= 1
    assert indicators["O1-OC1.1-01"]["countries_reported"] >= 1
    assert indicators["CC-FOOD-02"]["actual"] not in (None,)
    # The activation split tables are not listed as indicators of their own.
    assert [row["code"] for row in analysis["indicators"]].count("CC-FOOD-02") == 1
    assert analysis["tables"]["activations"]["rows"]
    slices = {row["slice"] for row in analysis["tables"]["activations"]["rows"]}
    assert "Overall" in slices
    countries = analysis["tables"]["countries"]["rows"]
    assert any(row["latest_status"] == "approved" for row in countries)
    assert any(row["reported"] for row in countries)


def test_seed_stores_nfi_rows_by_lookup_id(award):
    seed_test_data()
    saved = FormData.query.filter_by(form_item_id=award["nfi_item"].id).all()
    assert saved
    blankets = award["blankets_id"]
    kitchen = award["kitchen_id"]
    for row in saved:
        keys = set(row.disagg_data or {})
        assert f"{blankets}_m1_actual" in keys
        assert f"{kitchen}_cost_usd" in keys
        assert not any(str(key).startswith("Blankets_") or str(key).startswith("Kitchen sets_") for key in keys)

    analysis = build_analysis()
    figures = " ".join(row["figures"] for row in analysis["tables"]["activations"]["rows"] if row["indicator"] == "NFI items")
    assert "Blankets" in figures
    assert "Kitchen sets" in figures
    assert not re.search(rf"(^| · ){re.escape(blankets)} \d", figures)
    assert not re.search(rf"(^| · ){re.escape(kitchen)} \d", figures)


def test_seed_fills_the_slots_comparison_reports(award, db_session):
    user = award["user"]
    template = FormTemplate(created_by=user.id, owned_by=user.id)
    db.session.add(template)
    db.session.flush()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=TEMPLATE_NAME_SLOTS,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id
    section = FormSection(
        template_id=template.id, version_id=version.id, name="Goal", order=1,
        section_type="standard", config={"marc": {"key": "goal"}},
    )
    db.session.add(section)
    db.session.flush()
    item = _item(
        template, version, section, label="People reached", order=1, item_type="yesno",
        marc={"key": "id:g-01", "code": "G-01", "name": "People reached", "section": "goal"},
    )
    for project in award["projects"]:
        assigned = AssignedForm(
            template_id=template.id,
            period_name=f"{project.reference} · {SEED_SLOT}",
            scope=AssignmentScope.project_cycle.value,
            project_id=project.id,
            is_active=True,
        )
        db.session.add(assigned)
        db.session.flush()
        db.session.add(
            AssignmentEntityStatus(
                assigned_form_id=assigned.id,
                entity_type=EntityType.project.value,
                entity_id=project.id,
                status="pending",
            )
        )
    db.session.commit()

    summary = seed_test_data()
    assert summary["reports"] == 16
    assert TEMPLATE_NAME in summary["forms"]
    assert TEMPLATE_NAME_SLOTS in summary["forms"]
    saved = FormData.query.filter_by(form_item_id=item.id).all()
    assert saved
    assert {row.value for row in saved} <= {"yes", "no"}


def test_seed_fills_repeat_activation_blocks(db_session):
    user = create_test_user(db_session)
    template = FormTemplate(created_by=user.id, owned_by=user.id)
    db.session.add(template)
    db.session.flush()
    version = FormTemplateVersion(
        template_id=template.id,
        version_number=1,
        status=FormTemplateVersionStatusValue.published,
        name=TEMPLATE_NAME,
    )
    db.session.add(version)
    db.session.flush()
    template.published_version_id = version.id
    cross = FormSection(
        template_id=template.id, version_id=version.id, name="Cross-cutting", order=1,
        section_type="standard", config={"marc": {"key": "cross-cutting"}},
    )
    db.session.add(cross)
    db.session.flush()
    repeat = FormSection(
        template_id=template.id, version_id=version.id, name="Pillar 1A activation", order=1.5,
        section_type="repeat", parent_section_id=cross.id,
        config={"marc": {"key": P1A_REPEAT_KEY, "kind": "activation_block"}},
    )
    db.session.add(repeat)
    db.session.flush()
    _item(template, version, cross, label=GATE_KEY, order=1, item_type="yesno", marc={"key": GATE_KEY})
    name = _item(
        template, version, repeat, label="Activation name", order=1, item_type="text",
        marc={"key": "id:gate:p1a-2", "code": "P1A-2"},
    )
    country = create_test_country(db_session, name="Repeatland", iso3="RPT", iso2="RP", region="Africa")
    project = Project(
        reference="GA-RPT",
        portfolio=PORTFOLIO,
        title="Repeatland",
        country_id=country.id,
        status="Open",
        plan_data={"indicators": []},
    )
    db.session.add(project)
    db.session.flush()
    assigned = AssignedForm(
        template_id=template.id,
        period_name=f"{project.reference} · {SEED_SLOT}",
        scope=AssignmentScope.project_cycle.value,
        project_id=project.id,
        is_active=True,
    )
    db.session.add(assigned)
    db.session.flush()
    aes = AssignmentEntityStatus(
        assigned_form_id=assigned.id,
        entity_type=EntityType.project.value,
        entity_id=project.id,
        status="pending",
    )
    db.session.add(aes)
    db.session.commit()

    seed_test_data()
    db.session.refresh(aes)
    # Index 0 is approved and (index % 3) == 0, so this country has activations.
    assert aes.status.value == "approved" or str(aes.status) == "approved"
    instances = RepeatGroupInstance.query.filter_by(assignment_entity_status_id=aes.id, section_id=repeat.id).all()
    assert instances
    names = {
        row.value
        for row in RepeatGroupData.query.filter(
            RepeatGroupData.repeat_instance_id.in_([instance.id for instance in instances]),
            RepeatGroupData.form_item_id == name.id,
        )
    }
    assert names
    assert FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=name.id).count() == 0
