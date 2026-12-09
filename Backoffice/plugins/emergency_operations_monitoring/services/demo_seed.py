"""Demo monitoring data for a presentation of the plugin.

The settings page has a button per demo operation, an Emergency Appeal (MDRNP022) and a DREF
(MDRBD041). Each fills the stored operation with invented but coherent monitoring data: a confirmed plan with sectors, indicators and activities, four filed reporting
periods that move through submitted, validated and reviewed, indicator actuals, delays, procurement,
community feedback, risks, a funds event, and two change requests. Everything an operational update
or a final report reads is then there, so the narrative can be generated and shown.

Nothing here is real. The button is meant for a staging site. Seeding again replaces what an earlier
seed (or anyone) filed for that appeal: its reporting periods and reports, procurement, delays,
feedback, risks, funds events and change requests, and any plan version an earlier seed wrote. The
appeal's own GO data (dates, budget, people targeted, stored stages) and its other plan versions are
left alone, and no report draft is touched, so the draft can be generated live afterwards.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from app.extensions import db
from plugins.emergency_operations_monitoring.constants import (
    CHANGE_APPROVED,
    CHANGE_PENDING,
    FREQ_BIWEEKLY,
    FREQ_MONTHLY,
    PLAN_VALIDATED,
    REPORT_REVIEWED,
    REPORT_SUBMITTED,
    REPORT_VALIDATED,
    SECTOR_LABELS,
    WORKFLOW_CLOSURE,
    WORKFLOW_MONITORING,
)
from plugins.emergency_operations_monitoring.models import (
    DrefActivity,
    DrefActivityUpdate,
    DrefChangeRequest,
    DrefDateHistory,
    DrefDelay,
    DrefDraft,
    DrefEscalation,
    DrefFeedback,
    DrefFundsEvent,
    DrefIndicatorValue,
    DrefOperation,
    DrefPeriod,
    DrefPlan,
    DrefProcurement,
    DrefReport,
    DrefRisk,
)
from plugins.emergency_operations_monitoring.services.go_parse import is_emergency_appeal
from plugins.emergency_operations_monitoring.services.periods import build_periods
from plugins.emergency_operations_monitoring.services.plans import (
    _apply_application,
    _delete_plan_tree,
    _new_plan,
    groups_for,
    indicators_for_group,
)

logger = logging.getLogger(__name__)

# The operations the settings page offers: an Emergency Appeal and a DREF, so both kinds can be shown.
DEMO_APPEAL_CODES = ("MDRNP022", "MDRBD041")
DEMO_APPEAL_CODE = DEMO_APPEAL_CODES[0]
DEMO_PLAN_SOURCE = "demo"
# How many past reporting periods are filled in. Fewer when the appeal has not run that long.
SEEDED_PERIODS = 4
_LOOKBACK_MONTHS = 6
# Used only when GO has not stored a budget or a target for the operation. A DREF is much smaller.
_DEFAULT_TOTAL_CHF = Decimal("5000000")
_DEFAULT_PEOPLE = 100000
_DEFAULT_DREF_TOTAL_CHF = Decimal("500000")
_DEFAULT_DREF_PEOPLE = 25000
_HOUSEHOLD_SIZE = 5


class DemoSeedError(Exception):
    """The appeal cannot be seeded. The message is written for the person who pressed the button."""


# --- what is invented ------------------------------------------------------------------------------
#
# A curve is the (status, percent complete) of an activity at each of the four reporting periods,
# oldest first. When fewer than four periods are seeded the last ones are used.

_DONE = (("ongoing", 45), ("completed", 100), ("completed", 100), ("completed", 100))
_FAST = (("ongoing", 15), ("ongoing", 40), ("ongoing", 65), ("completed", 100))
_STEADY = (("planned", 0), ("ongoing", 20), ("ongoing", 45), ("ongoing", 70))
_LATE = (("planned", 0), ("planned", 0), ("ongoing", 20), ("ongoing", 45))
_DELAYED = (("planned", 0), ("ongoing", 10), ("delayed", 18), ("delayed", 30))
_BLOCKED = (("planned", 0), ("planned", 0), ("blocked", 0), ("ongoing", 15))
_PLANNED = (("planned", 0), ("planned", 0), ("planned", 0), ("planned", 0))

_SPLIT = (32, 26, 22, 20)
_SHELTER_ITEMS = "Distribute household item sets (blankets, kitchen sets, mosquito nets)"
_CASH_GRANTS = "Distribute multi-purpose cash grants"


def _indicator(title, unit, beneficiary, factor, base="group"):
    return {"title": title, "unit": unit, "beneficiary": beneficiary, "factor": factor, "base": base}


def _activity(title, indicator, kind, by, share, curve, **extra):
    return {
        "title": title,
        "indicator": indicator,
        "type": kind,
        "by": by,
        "share": share,
        "curve": curve,
        "people": extra.pop("people", kind in {"direct_delivery", "community_engagement_training"}),
        "split": extra.pop("split", _SPLIT),
        "burn": extra.pop("burn", Decimal("1.0")),
        "notes": extra.pop("notes", {}),
        **extra,
    }


_SECTORS_PLAN = (
    {
        "key": "shelter_and_basic_household_items",
        "budget": Decimal("0.24"),
        "people": Decimal("0.28"),
        "indicators": (
            _indicator("Number of households provided with emergency shelter assistance", "households", "households", Decimal("0.18")),
            _indicator("Number of households provided with essential household items", "households", "households", Decimal("0.18")),
        ),
        "activities": (
            _activity(
                "Procure emergency shelter kits and tarpaulins", 0, "procurement", "ifrc", Decimal("0.25"), _DONE,
                notes={0: "Purchase order issued for the shelter kits and tarpaulins.", 1: "All kits received at the regional warehouse."},
            ),
            _activity(
                "Distribute emergency shelter kits to affected households", 0, "direct_delivery", "national_society",
                Decimal("0.35"), _STEADY, split=(30, 24, 24, 22),
                notes={1: "Distribution started in the worst-hit wards.", 3: "Second round of distribution started after access improved."},
            ),
            _activity(
                _SHELTER_ITEMS, 1, "direct_delivery", "national_society", Decimal("0.30"), _DELAYED,
                extend_end_days=60, burn=Decimal("0.9"),
                notes={
                    2: "Flooding cut the main road to two municipalities, so the sets could not be trucked in.",
                    3: "Road reopened late in the period. Deliveries resumed but remain behind plan.",
                },
            ),
            _activity(
                "Train volunteers on safe shelter construction", 0, "community_engagement_training", "national_society",
                Decimal("0.10"), _FAST, people=False,
                notes={3: "Training completed in all targeted branches."},
            ),
        ),
    },
    {
        "key": "health",
        "budget": Decimal("0.18"),
        "people": Decimal("0.22"),
        "indicators": (
            _indicator("Number of people reached with primary health care and first aid", "people", "individuals", Decimal("0.5")),
            _indicator("Number of people reached with community-based health and epidemic prevention messages", "people", "individuals", Decimal("0.8")),
        ),
        "activities": (
            _activity(
                "Deploy mobile health units to affected areas", 0, "direct_delivery", "national_society", Decimal("0.40"),
                _STEADY, split=(36, 24, 22, 18),
                notes={1: "Two mobile units deployed with Ministry of Health staff.", 3: "A third unit joined and reached remote settlements."},
            ),
            _activity(
                "Provide psychosocial support to affected families", 0, "direct_delivery", "national_society", Decimal("0.20"),
                _LATE, split=(40, 22, 20, 18),
                notes={2: "Group sessions started three weeks late because facilitators were redeployed to first response."},
            ),
            _activity(
                "Community health volunteers: epidemic control and hygiene messaging", 1, "community_engagement_training",
                "national_society", Decimal("0.30"), _FAST, split=(34, 28, 20, 18),
            ),
            _activity(
                "Restock first aid kits and essential medicines", 0, "procurement", "ifrc", Decimal("0.10"), _DONE,
            ),
        ),
    },
    {
        "key": "water_sanitation_and_hygiene",
        "budget": Decimal("0.18"),
        "people": Decimal("0.25"),
        "indicators": (
            _indicator("Number of people provided with safe drinking water", "people", "individuals", Decimal("0.6")),
            _indicator("Number of households provided with hygiene kits", "households", "households", Decimal("0.2")),
        ),
        "activities": (
            _activity(
                "Distribute water purification tablets and jerrycans", 0, "direct_delivery", "national_society",
                Decimal("0.25"), _FAST, notes={3: "Distribution completed. Stocks were replenished once during the period."},
            ),
            _activity(
                "Rehabilitate damaged community water points", 0, "direct_delivery", "national_society", Decimal("0.45"),
                _STEADY, burn=Decimal("1.05"),
                notes={2: "Eleven water points repaired. Spare parts were delayed at customs."},
            ),
            _activity(
                "Distribute hygiene kits", 1, "direct_delivery", "national_society", Decimal("0.20"), _STEADY,
            ),
            _activity(
                "Hygiene promotion sessions in communities and schools", 1, "community_engagement_training",
                "national_society", Decimal("0.10"), _FAST, split=(36, 24, 22, 18),
            ),
        ),
    },
    {
        "key": "multi_purpose_cash_grants",
        "budget": Decimal("0.20"),
        "people": Decimal("0.15"),
        "indicators": (
            _indicator("Number of households receiving multi-purpose cash assistance", "households", "households", Decimal("0.25")),
            _indicator("Number of households covered by post-distribution monitoring", "households", "households", Decimal("0.1")),
        ),
        "activities": (
            _activity(
                "Register and verify households for cash assistance", 0, "preparedness_design", "national_society",
                Decimal("0.05"), _DONE, people=False,
                notes={1: "Registration and verification finished in all targeted municipalities."},
            ),
            _activity(
                _CASH_GRANTS, 0, "direct_delivery", "national_society", Decimal("0.85"), _BLOCKED, split=(44, 20, 20, 16),
                notes={
                    2: "Distribution is blocked until the contract with the financial service provider is signed.",
                    3: "Contract signed. The first payments reached households at the end of the period.",
                },
            ),
            _activity(
                "Post-distribution monitoring of cash assistance", 1, "quality_review", "ifrc", Decimal("0.10"),
                _PLANNED, people=False,
            ),
        ),
    },
    {
        "key": "protection_gender_and_inclusion",
        "budget": Decimal("0.08"),
        "people": Decimal("0.06"),
        "indicators": (
            _indicator("Number of people reached with protection, gender and inclusion services", "people", "individuals", Decimal("0.6")),
        ),
        "activities": (
            _activity(
                "Set up child-friendly spaces in temporary settlements", 0, "direct_delivery", "national_society",
                Decimal("0.50"), _LATE, split=(15, 10, 40, 35),
            ),
            _activity(
                "Train staff and volunteers on protection, gender and inclusion minimum standards", 0,
                "community_engagement_training", "national_society", Decimal("0.30"), _FAST, split=(45, 35, 10, 10),
            ),
            _activity(
                "Map referral pathways and distribute dignity kits", 0, "direct_delivery", "national_society",
                Decimal("0.20"), _STEADY, split=(70, 5, 15, 10),
            ),
        ),
    },
    {
        "key": "community_engagement_and_accountability",
        "budget": Decimal("0.05"),
        "people": Decimal("0.04"),
        "indicators": (
            _indicator("Number of people reached through community feedback mechanisms", "people", "individuals", Decimal("1.0")),
        ),
        "activities": (
            _activity(
                "Set up community feedback mechanisms (hotline and suggestion boxes)", 0, "preparedness_design",
                "national_society", Decimal("0.40"), _DONE, people=False,
                notes={1: "Hotline live in the affected districts and suggestion boxes installed at distribution points."},
            ),
            _activity(
                "Run community meetings and track feedback and rumours", 0, "community_engagement_training",
                "national_society", Decimal("0.60"), _STEADY, split=(34, 28, 20, 18),
                notes={3: "Feedback is reviewed weekly and shared with the operations team."},
            ),
        ),
    },
    {
        "key": "national_society_strengthening",
        "budget": Decimal("0.07"),
        "people": None,
        "indicators": (
            _indicator("Number of volunteers and staff trained and insured", "people", "individuals", Decimal("0.002"), "total"),
        ),
        "activities": (
            _activity(
                "Volunteer insurance, training and equipment", 0, "community_engagement_training", "national_society",
                Decimal("0.60"), _FAST, split=(40, 48, 6, 6),
            ),
            _activity(
                "Branch response coordination and logistics support", 0, "quality_review", "national_society",
                Decimal("0.40"), _STEADY, people=False,
            ),
        ),
    },
)

_PERIOD_NARRATIVES = (
    "First reporting period. Teams were mobilised, the shelter kits and tarpaulins were ordered, and the "
    "registration of affected households started in the worst-hit municipalities.",
    "Distributions started. Shelter kits reached the first wards, mobile health units were deployed, and the "
    "community feedback hotline went live.",
    "Heavy rains and a road closure slowed deliveries of household items, and cash assistance was held up by the "
    "contract with the financial service provider. Health and water activities continued.",
    "Access improved and delayed activities resumed. Cash grants started to reach households, hygiene promotion "
    "expanded, and a second round of shelter distribution began.",
)

# (activity title, period column, reason)
_DELAYS = (
    (
        _SHELTER_ITEMS,
        2,
        "Flooding cut the main access road to two of the affected municipalities for nine days, so household item "
        "sets could not be trucked in. Distributions resumed once the road reopened.",
    ),
    (
        _CASH_GRANTS,
        2,
        "The contract with the financial service provider was delayed by its due diligence review, so cash "
        "distributions could not start until the agreement was signed.",
    ),
    (
        "Provide psychosocial support to affected families",
        1,
        "Trained facilitators were redeployed to the first response phase, which pushed the start of group "
        "sessions back by three weeks.",
    ),
)

# (item, milestone, note)
_PROCUREMENT = (
    ("Emergency shelter kits (4,000 sets)", "distributed", "Distribution is under way in the first two districts."),
    ("Heavy duty tarpaulins", "distributed", ""),
    ("Household item sets (blankets, kitchen sets)", "received", "In the regional warehouse, waiting for road access to the last two municipalities."),
    ("Hygiene kits", "ordered", "Delivery expected in about three weeks."),
    ("Water purification tablets", "received", ""),
    ("First aid kits and essential medicines", "requested", "Request approved by the logistics unit."),
)

# (channel, period column, summary)
_FEEDBACK = (
    (
        "Hotline",
        1,
        "Callers asked when the next round of shelter kits will reach their village and whether tarpaulins can be "
        "replaced after the heavy rains.",
    ),
    (
        "Community meetings",
        2,
        "Communities in two wards asked for clearer information on how households are selected for cash assistance.",
    ),
    (
        "Suggestion boxes",
        2,
        "Several women asked for separate, lit water points and latrines close to the temporary shelters.",
    ),
    (
        "Volunteer reports",
        3,
        "Elderly residents reported difficulty collecting relief items and asked for delivery to their homes.",
    ),
)

# (title, likelihood, impact, status, mitigation). An open risk carries no mitigation note.
_RISKS = (
    ("Further heavy rains and flooding block access to affected areas", "high", "high", "open", ""),
    (
        "Delay in the cash provider contract postpones assistance",
        "medium",
        "high",
        "mitigated",
        "Contract signed. Weekly follow-up with the provider, with in-kind items as a fallback.",
    ),
    ("Waterborne disease outbreak in crowded temporary shelters", "medium", "high", "open", ""),
    (
        "Volunteer fatigue and turnover in the affected branches",
        "medium",
        "medium",
        "mitigated",
        "Rotation schedule agreed, psychosocial support offered and insurance renewed.",
    ),
    (
        "Price increases for tarpaulins after the market disruption",
        "low",
        "medium",
        "closed",
        "Framework agreement price held for the whole order.",
    ),
)


# --- helpers ---------------------------------------------------------------------------------------


def _round_to(value, step: int) -> int:
    return int((Decimal(value) / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) * step


def _money(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _month_start(day: date, back: int = 0) -> date:
    index = day.year * 12 + (day.month - 1) - back
    return date(index // 12, index % 12 + 1, 1)


def _stamp(day: date, today: date, days: int = 0, hour: int = 10) -> datetime:
    """A moment ``days`` after ``day`` that is never later than the morning of ``today``."""
    moment = datetime.combine(day + timedelta(days=days), time(hour, 0))
    return min(moment, datetime.combine(today, time(8, 0)))


@dataclass
class _Built:
    """What the plan step made, so the reports can point at it."""

    activities: dict = field(default_factory=dict)  # title -> (DrefActivity, spec, group)
    indicators: dict = field(default_factory=dict)  # (group key, index) -> DrefIndicator
    groups: dict = field(default_factory=dict)  # key -> DrefGroup


def _reporting_window(operation: DrefOperation, today: date) -> list[tuple[int, date, date, date]]:
    """The past reporting periods to fill in, oldest first."""
    start, end = operation.start_date, operation.end_date
    if start is None or end is None:
        raise DemoSeedError(
            f"{operation.appeal_code} has no start or end date yet. Run Sync from GO and try again."
        )
    frequency = operation.reporting_frequency if operation.reporting_frequency in (FREQ_MONTHLY, FREQ_BIWEEKLY) else FREQ_MONTHLY
    anchor = min(today, end)
    begin = max(start, _month_start(anchor, _LOOKBACK_MONTHS))
    if today <= start or begin > end:
        raise DemoSeedError(f"{operation.appeal_code} has not started yet, so there is nothing to report on.")
    past = [row for row in build_periods(begin, end, frequency) if row[3] < today]
    if not past:
        raise DemoSeedError(
            f"{operation.appeal_code} has no reporting period that has ended yet. Try again once its first period is over."
        )
    return past[-SEEDED_PERIODS:]


def _column(index: int, count: int) -> int:
    """The curve column a seeded period uses. The last period always uses the last column."""
    return index + (SEEDED_PERIODS - count)


def _period_for_column(periods: list, column: int, count: int):
    """The seeded period a story beat (written for four periods) belongs to."""
    return periods[max(0, min(count - 1, column - (SEEDED_PERIODS - count)))]


# --- wipe ------------------------------------------------------------------------------------------


def _clear_monitoring(operation: DrefOperation) -> None:
    """Remove the periods, reports and operation-level records a seed (re)creates."""
    period_ids = [row[0] for row in db.session.query(DrefPeriod.id).filter_by(operation_id=operation.id)]
    report_ids = [row[0] for row in db.session.query(DrefReport.id).filter_by(operation_id=operation.id)]
    if report_ids:
        DrefActivityUpdate.query.filter(DrefActivityUpdate.report_id.in_(report_ids)).delete(synchronize_session=False)
        DrefIndicatorValue.query.filter(DrefIndicatorValue.report_id.in_(report_ids)).delete(synchronize_session=False)
    DrefDelay.query.filter_by(operation_id=operation.id).delete(synchronize_session=False)
    DrefReport.query.filter_by(operation_id=operation.id).delete(synchronize_session=False)
    if period_ids:
        DrefEscalation.query.filter(DrefEscalation.period_id.in_(period_ids)).delete(synchronize_session=False)
        DrefDraft.query.filter(DrefDraft.period_id.in_(period_ids)).update(
            {DrefDraft.period_id: None}, synchronize_session=False
        )
    DrefPeriod.query.filter_by(operation_id=operation.id).delete(synchronize_session=False)
    for model in (DrefProcurement, DrefFeedback, DrefRisk, DrefFundsEvent, DrefChangeRequest):
        model.query.filter_by(operation_id=operation.id).delete(synchronize_session=False)
    db.session.flush()
    for plan in DrefPlan.query.filter_by(operation_id=operation.id, source=DEMO_PLAN_SOURCE).all():
        _delete_plan_tree(plan)
    db.session.expire_all()


# --- the plan --------------------------------------------------------------------------------------


def _build_plan(operation: DrefOperation, today: date, first_start: date, user_id: int | None) -> tuple[DrefPlan, _Built]:
    appeal = is_emergency_appeal(operation.appeal_type or "")
    total = Decimal(
        operation.total_approved
        or operation.amount_approved
        or (_DEFAULT_TOTAL_CHF if appeal else _DEFAULT_DREF_TOTAL_CHF)
    )
    people_total = int(operation.people_targeted or (_DEFAULT_PEOPLE if appeal else _DEFAULT_DREF_PEOPLE))
    plan = _new_plan(operation, DEMO_PLAN_SOURCE, today)
    interventions = []
    group_people: dict[str, int | None] = {}
    for spec in _SECTORS_PLAN:
        people = None if spec["people"] is None else _round_to(people_total * spec["people"], 100)
        group_people[spec["key"]] = people
        indicators = []
        for item in spec["indicators"]:
            base = people_total if item["base"] == "total" else (people or 0)
            indicators.append({"title": item["title"], "target": max(10, _round_to(base * item["factor"], 10))})
        interventions.append(
            {
                "key": spec["key"],
                "label": SECTOR_LABELS[spec["key"]],
                "budget": _round_to(total * spec["budget"], 1000),
                "people_targeted": people,
                "indicators": indicators,
            }
        )
    _apply_application(plan, operation, interventions)

    built = _Built()
    activity_end = operation.end_date
    for order, spec in enumerate(_SECTORS_PLAN):
        group = next(item for item in groups_for(plan.id) if item.key == spec["key"])
        built.groups[spec["key"]] = group
        rows = {row.title: row for row in indicators_for_group(group.id)}
        for index, item in enumerate(spec["indicators"]):
            row = rows[item["title"][:255]]
            row.unit = row.unit or item["unit"]
            row.beneficiary_unit = item["beneficiary"]
            built.indicators[(spec["key"], index)] = row
        sharing = {}
        for item in spec["activities"]:
            if item["people"]:
                sharing[item["indicator"]] = sharing.get(item["indicator"], 0) + 1
        for position, item in enumerate(spec["activities"]):
            indicator = built.indicators[(spec["key"], item["indicator"])]
            target = None
            if item["people"] and indicator.target is not None:
                target = _money(Decimal(indicator.target) / sharing[item["indicator"]])
            budget = _money(int(Decimal(group.budget_chf) * item["share"]) // 100 * 100)
            end = activity_end
            if item.get("extend_end_days") and activity_end - timedelta(days=item["extend_end_days"]) > operation.start_date:
                end = activity_end - timedelta(days=item["extend_end_days"])
            activity = DrefActivity(
                group_id=group.id,
                indicator_id=indicator.id,
                title=item["title"][:255],
                status="planned",
                percent=0,
                budget_chf=budget,
                target=target,
                activity_type=item["type"],
                carried_out_by=item["by"],
                start_date=operation.start_date,
                end_date=end,
                sort_order=position,
            )
            db.session.add(activity)
            db.session.flush()
            built.activities[item["title"]] = (activity, item, group)
    plan.status = PLAN_VALIDATED
    plan.validated_at = _stamp(first_start, today, days=-3)
    plan.validated_by_user_id = user_id
    db.session.flush()
    return plan, built


# --- reports ---------------------------------------------------------------------------------------


def _write_reports(operation: DrefOperation, built: _Built, periods: list, today: date, user_id: int | None) -> list[DrefReport]:
    count = len(periods)
    statuses = [REPORT_REVIEWED, REPORT_REVIEWED, REPORT_VALIDATED, REPORT_SUBMITTED][-count:]
    reports: list[DrefReport] = []
    people_driven = {
        built.indicators[(group.key, item["indicator"])].id
        for (_activity, item, group) in built.activities.values()
        if item["people"] and _activity.target is not None
    }
    for index, period in enumerate(periods):
        column = _column(index, count)
        status = statuses[index]
        report = DrefReport(
            period_id=period.id,
            operation_id=operation.id,
            status=status,
            narrative=_PERIOD_NARRATIVES[column],
            submitted_at=_stamp(period.end_date, today, days=2),
            submitted_by_user_id=user_id,
        )
        if status in (REPORT_VALIDATED, REPORT_REVIEWED):
            report.validated_at = _stamp(period.end_date, today, days=4)
            report.validated_by_user_id = user_id
        if status == REPORT_REVIEWED:
            report.reviewed_at = _stamp(period.end_date, today, days=7)
            report.reviewed_by_user_id = user_id
        db.session.add(report)
        db.session.flush()

        spent_total = Decimal("0")
        reached: dict[int, int] = {}
        percents: dict[int, list[int]] = {}
        for _title, (activity, item, group) in built.activities.items():
            state, percent = item["curve"][column]
            indicator = built.indicators[(group.key, item["indicator"])]
            households = individuals = None
            disaggregation = None
            skipped = False
            if item["people"] and activity.target is not None and percent > 0:
                units = int((Decimal(activity.target) * percent / 100).to_integral_value(rounding=ROUND_HALF_UP))
                reached[indicator.id] = reached.get(indicator.id, 0) + units
                if indicator.beneficiary_unit == "households":
                    households, individuals = units, units * _HOUSEHOLD_SIZE
                else:
                    individuals = units
                women, men, girls, boys = item["split"]
                disaggregation = {
                    key: int(round(individuals * share / 100))
                    for key, share in zip(("women", "men", "girls", "boys"), (women, men, girls, boys))
                }
            elif not item["people"]:
                skipped = True
                disaggregation = {key: None for key in ("women", "men", "girls", "boys")}
                disaggregation["reason"] = "No direct participants: this is a preparation, logistics or quality step."
            percents.setdefault(indicator.id, []).append(percent)
            spent = None
            if percent > 0:
                spent = _money(Decimal(activity.budget_chf) * percent / 100 * item["burn"])
                spent_total += spent
            db.session.add(
                DrefActivityUpdate(
                    report_id=report.id,
                    activity_id=activity.id,
                    status=state,
                    percent=percent,
                    people_households=households,
                    people_individuals=individuals,
                    disaggregation=disaggregation,
                    disaggregation_na=skipped,
                    expenditure=spent,
                    note=item["notes"].get(column, ""),
                )
            )
            if index == count - 1:
                activity.status = state
                activity.percent = percent
        for (_key, _position), indicator in built.indicators.items():
            if indicator.id in people_driven:
                # Counted from the people the activities reached, so it is 0 until delivery starts.
                actual = Decimal(reached.get(indicator.id, 0))
            else:
                average = sum(percents.get(indicator.id, [0])) / max(1, len(percents.get(indicator.id, [0])))
                actual = (Decimal(indicator.target or 0) * Decimal(average) / 100).to_integral_value(rounding=ROUND_HALF_UP)
            db.session.add(DrefIndicatorValue(report_id=report.id, indicator_id=indicator.id, actual=_money(actual)))
        report.expenditure_total = spent_total
        reports.append(report)
    db.session.flush()
    return reports


def _write_operation_records(
    operation: DrefOperation, plan: DrefPlan, built: _Built, periods: list, reports: list, today: date, user_id: int | None
) -> dict:
    count = len(periods)

    def at(column: int):
        return _period_for_column(periods, column, count)

    def report_at(column: int):
        return reports[periods.index(at(column))]

    for title, column, reason in _DELAYS:
        activity = built.activities[title][0]
        db.session.add(
            DrefDelay(
                operation_id=operation.id,
                activity_id=activity.id,
                report_id=report_at(column).id,
                reason=reason,
                created_by_user_id=user_id,
                created_at=_stamp(at(column).end_date, today, days=1),
            )
        )
    for item, milestone, note in _PROCUREMENT:
        db.session.add(DrefProcurement(operation_id=operation.id, item=item, milestone=milestone, note=note))
    for channel, column, summary in _FEEDBACK:
        received = at(column).end_date - timedelta(days=3)
        db.session.add(
            DrefFeedback(
                operation_id=operation.id,
                channel=channel,
                summary=summary,
                received_on=received,
                created_by_user_id=user_id,
                created_at=_stamp(received, today, days=1),
            )
        )
    for title, likelihood, impact, status, mitigation in _RISKS:
        db.session.add(
            DrefRisk(
                operation_id=operation.id,
                title=title,
                likelihood=likelihood,
                impact=impact,
                mitigation=mitigation,
                status=status,
                created_by_user_id=user_id,
                created_at=_stamp(periods[0].start_date, today, days=5),
            )
        )

    received_on = min(today, (operation.date_of_approval or operation.start_date) + timedelta(days=10))
    operation.funds_received = True
    operation.funds_received_on = received_on
    db.session.add(
        DrefFundsEvent(
            operation_id=operation.id,
            received=True,
            received_on=received_on,
            note="Funds received from the IFRC Secretariat. The first tranche went to the operation account.",
            user_id=user_id,
            created_at=_stamp(received_on, today, days=1),
        )
    )

    extended, _spec, _group = built.activities[_SHELTER_ITEMS]
    if extended.end_date and extended.end_date < operation.end_date:
        old_end, new_end = extended.end_date, operation.end_date
        justification = (
            "Road closures delayed the household item sets by several weeks, so the end date of this activity moves "
            "to the end of the operation."
        )
        extended.end_date = new_end
        db.session.add(
            DrefDateHistory(
                activity_id=extended.id,
                field="end_date",
                old_value=old_end.isoformat(),
                new_value=new_end.isoformat(),
                justification=justification,
                user_id=user_id,
                created_at=_stamp(at(2).end_date, today, days=3),
            )
        )
        db.session.add(
            DrefChangeRequest(
                operation_id=operation.id,
                plan_id=plan.id,
                target_type="activity",
                target_id=extended.id,
                field="end_date",
                old_value=old_end.isoformat(),
                new_value=new_end.isoformat(),
                within_bounds=True,
                status=CHANGE_APPROVED,
                justification=justification,
                created_by_user_id=user_id,
                decided_by_user_id=user_id,
                decided_at=_stamp(at(2).end_date, today, days=3),
                created_at=_stamp(at(2).end_date, today, days=3),
            )
        )
    shelter = built.groups["shelter_and_basic_household_items"]
    raised = _round_to(Decimal(shelter.budget_chf) * Decimal("1.08"), 1000)
    db.session.add(
        DrefChangeRequest(
            operation_id=operation.id,
            plan_id=plan.id,
            target_type="group",
            target_id=shelter.id,
            field="budget_chf",
            old_value=str(shelter.budget_chf),
            new_value=str(raised),
            within_bounds=False,
            status=CHANGE_PENDING,
            justification=(
                "A second wave of heavy rains damaged additional homes. More shelter kits are needed than the "
                "approved shelter budget covers."
            ),
            created_by_user_id=user_id,
            created_at=_stamp(periods[-1].end_date, today, days=1),
        )
    )
    db.session.flush()
    return {
        "delays": len(_DELAYS),
        "procurement": len(_PROCUREMENT),
        "feedback": len(_FEEDBACK),
        "risks": len(_RISKS),
        "changes": 2,
    }


def _mirror_assignments(periods: list, reports: list, today: date, user_id: int | None) -> int:
    """Put the project cycles of the filed periods in the same state as their reports. Returns how many."""
    from app.models.assignments import AssignmentEntityStatus
    from app.models.enums import AssignmentEntityStatusValue, EntityType

    mirrored = 0
    for period, report in zip(periods, reports):
        if not period.assigned_form_id:
            continue
        aes = (
            AssignmentEntityStatus.query.filter_by(
                assigned_form_id=period.assigned_form_id, entity_type=EntityType.project.value
            )
            .order_by(AssignmentEntityStatus.id.asc())
            .first()
        )
        if aes is None:
            continue
        filed = report.status == REPORT_SUBMITTED
        aes.status = AssignmentEntityStatusValue.submitted if filed else AssignmentEntityStatusValue.approved
        aes.status_timestamp = report.validated_at or report.submitted_at
        aes.submitted_at = report.submitted_at
        aes.submitted_by_user_id = user_id
        aes.status_changed_by_user_id = user_id
        if not filed:
            aes.approved_by_user_id = user_id
        mirrored += 1
    db.session.flush()
    return mirrored


# --- entry point -----------------------------------------------------------------------------------


def seed_demo_monitoring(
    appeal_code: str = DEMO_APPEAL_CODE, user_id: int | None = None, today: date | None = None
) -> dict:
    """Fill the stored appeal with demo monitoring data and commit. Raises ``DemoSeedError`` when it cannot.

    Safe to run again: the earlier demo plan and everything filed against the appeal are replaced.
    Either everything is written or nothing is.
    """
    try:
        return _seed(appeal_code, user_id, today)
    except Exception:
        db.session.rollback()
        raise


def _seed(appeal_code: str, user_id: int | None, today: date | None) -> dict:
    from app.models.core import User
    from plugins.emergency_operations_monitoring.services.project_link import open_cycles
    from plugins.emergency_operations_monitoring.services.reporting import ensure_periods, periods_for

    today = today or date.today()
    code = (appeal_code or "").strip().upper()
    operation = DrefOperation.query.filter_by(appeal_code=code).first()
    if operation is None:
        raise DemoSeedError(f"Appeal {code} is not stored yet. Run Sync from GO first, then seed again.")
    if user_id and db.session.get(User, int(user_id)) is None:
        user_id = None
    window = _reporting_window(operation, today)

    _clear_monitoring(operation)
    operation.reporting_start = window[0][1]
    first_start = window[0][1]
    plan, built = _build_plan(operation, today, first_start, user_id)
    operation.workflow_status = WORKFLOW_CLOSURE if operation.operation_status == "closed" else WORKFLOW_MONITORING

    ensure_periods(operation)
    cycles = 0
    try:
        with db.session.begin_nested():
            cycles = open_cycles(operation)
    except Exception:
        logger.warning("Demo seed could not open the reporting cycles for %s", code, exc_info=True)
    periods = periods_for(operation.id)[: len(window)]
    if len(periods) != len(window) or periods[0].start_date != first_start:
        raise DemoSeedError(f"The reporting periods of {code} could not be built from its dates.")

    reports = _write_reports(operation, built, periods, today, user_id)
    records = _write_operation_records(operation, plan, built, periods, reports, today, user_id)
    mirrored = 0
    try:
        with db.session.begin_nested():
            mirrored = _mirror_assignments(periods, reports, today, user_id)
            db.session.flush()
    except Exception:
        logger.warning("Demo seed could not update the cycle statuses for %s", code, exc_info=True)

    # The assignment mirror may have moved a report on its own. The seed decides what the periods look like.
    statuses = [REPORT_REVIEWED, REPORT_REVIEWED, REPORT_VALIDATED, REPORT_SUBMITTED][-len(periods):]
    for period, report, status in zip(periods, reports, statuses):
        report.status = status
        if status != REPORT_REVIEWED:
            report.reviewed_at = None
            report.reviewed_by_user_id = None
        period.status = "submitted"
    db.session.commit()

    return {
        "appeal_code": code,
        "operation_id": operation.id,
        "plan_version": plan.version,
        "sectors": len(_SECTORS_PLAN),
        "activities": len(built.activities),
        "indicators": len(built.indicators),
        "periods": len(periods),
        "reports": len(reports),
        "cycles_opened": cycles,
        "cycles_updated": mirrored,
        **records,
    }


def demo_state(appeal_code: str = DEMO_APPEAL_CODE) -> dict:
    """What the settings page shows next to the button."""
    state = {"appeal_code": appeal_code, "operation": None, "seeded": False, "reports": 0}
    try:
        operation = DrefOperation.query.filter_by(appeal_code=appeal_code).first()
        if operation is None:
            return state
        state["operation"] = operation
        state["seeded"] = (
            DrefPlan.query.filter_by(operation_id=operation.id, source=DEMO_PLAN_SOURCE).first() is not None
        )
        state["reports"] = DrefReport.query.filter_by(operation_id=operation.id).count()
    except Exception:
        db.session.rollback()
    return state


def demo_states() -> list[dict]:
    """The state of every demo operation, in the order the settings page lists them."""
    return [demo_state(code) for code in DEMO_APPEAL_CODES]
