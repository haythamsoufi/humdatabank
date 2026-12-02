"""Read-only data layer for the NSD admin project overview.

Projects come from the core ``project`` table. Reports are AES rows with
``entity_type=project`` on per-project cycle assignments
(``scope=project_cycle``, period ``<ref> · Y1Q2`` / ``Final``).
Legacy shared-slot and profile assignments remain readable during migration.
"""
import calendar
import datetime as dt
import json
import re
from collections import defaultdict
from typing import Dict, Iterable, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload

from app import db
from app.models import (AssignedForm, AssignmentEntityStatus, Country, FormData, FormItem, FormTemplate,
                        FormTemplateVersion)
from app.models.projects import Project
from app.utils.common.datetime_helpers import utcnow

from plugins.nsd_projects import nsia_labels as nl
from plugins.nsd_projects.constants import ENTITY_TYPE, FINAL_SLOT
from plugins.nsd_projects.importer import layout

PROFILE, QUARTER, FINAL = 'profile', 'CBF quarter', 'CBF final report'
NSIA_KINDS = nl.KINDS
REPORT_KINDS = (QUARTER, FINAL) + NSIA_KINDS
QUARTERLY_KINDS = (QUARTER, nl.QUARTER)
FINAL_KINDS = (FINAL, nl.FINAL)
SPENDING_KINDS = (QUARTER,) + NSIA_KINDS  # reports that show a spending rate (the NSIA final one too)
KIND_NAMES = {QUARTER: 'CBF quarter', FINAL: 'CBF final', nl.QUARTER: 'NSIA quarter', nl.SEMI: 'NSIA semi-annual',
              nl.ANNUAL: 'NSIA annual', nl.FINAL: 'NSIA final'}

DONE_STATUSES = ('submitted', 'approved')
IDLE_STATUSES = DONE_STATUSES + ('cancelled',)
PROJECT_STATUSES = layout.STATUSES  # Open, Active, Closed, Archived

PROFILE_LABELS = {
    'ns': 'National Society', 'title': 'Title', 'reference': 'Reference', 'status': 'Status',
    'modality': 'Funding modality', 'categories': 'Categories / thematics', 'start': 'Start date', 'end': 'End date',
    'granted': 'Amount granted (CHF)', 'overview': 'Overview of the initiative as planned',
    'ns_focal': 'NS focal person', 'ns_focal_email': 'NS focal person email',
    'pm': 'IFRC project manager', 'pm_email': 'IFRC project manager email',
}
QUARTER_LABELS = {'overall': 'Overall implementation assessment',
                  'activities': "Activities' implementation according to the plan",
                  'spending': 'Spending', 'author': 'Author(s)'}
FINAL_LABELS = {'overall': 'Please assess your overall implementation',
                'activities': 'Please assess the implementation of your planned activities',
                'author': 'Author(s)', 'frame': 'Outcomes and outputs'}
ACTUAL_CELL = 'Amount (CHF)_Actual amount spent to date (CHF)'
EXPECTED_CELL = 'Amount (CHF)_Expected spending (CHF)'
_NSIA_SHORT = {'overall': None, 'activities': nl.ACTIVITIES, 'spending': nl.SPENDING, 'author': 'Author(s)'}
# the items every report kind is read by (short key -> label)
KIND_LABELS = {
    QUARTER: QUARTER_LABELS,
    FINAL: FINAL_LABELS,
    nl.QUARTER: {**_NSIA_SHORT, 'overall': nl.OVERALL},
    nl.SEMI: {**_NSIA_SHORT, 'overall': nl.OVERALL, 'frame': nl.LOGFRAME},
    nl.ANNUAL: {**_NSIA_SHORT, 'overall': nl.OVERALL, 'frame': nl.LOGFRAME},
    nl.FINAL: {**_NSIA_SHORT, 'overall': nl.FINAL_OVERALL, 'frame': nl.LOGFRAME},
}


def spending_cells(kind: str):
    """(expected cell, actual cell) of the spending table of a report kind."""
    return nl.spending_cells(kind) if kind in NSIA_KINDS else (EXPECTED_CELL, ACTUAL_CELL)


# ------------------------------------------------------------------ helpers
def status_value(s) -> str:
    return str(getattr(s, 'value', s) or '')


def parse_date(v) -> Optional[dt.date]:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    v = str(v or '').strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            return dt.datetime.strptime(v[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(v) -> Optional[float]:
    if v in (None, ''):
        return None
    try:
        return float(str(v).replace(',', '').replace(' ', ''))
    except ValueError:
        return None


def assessment_light(value: Optional[str]) -> str:
    """green / amber / red / grey for the assessment wordings of the quarterly and final report."""
    v = (value or '').casefold()
    if not v:
        return 'grey'
    if 'partial' in v:
        return 'amber'
    if 'not on track' in v or 'not achieved' in v:
        return 'red'
    if 'on track' in v or 'achieved' in v:
        return 'green'
    return 'grey'


def period_sort_key(period: str):
    m = re.match(r'^Y(\d+)Q(\d+)$', period or '')
    return (0, int(m.group(1)), int(m.group(2)), '') if m else (1, 0, 0, period or '')


def _template_items(key: str):
    """(template id, {label: item id}) of the published version of one NSD template, or (None, {})."""
    row = (db.session.query(FormTemplate.id, FormTemplateVersion.id)
           .join(FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id)
           .filter(FormTemplateVersion.name == layout.TEMPLATE_NAMES[key]).first())
    if not row:
        return None, {}
    items = {label: iid for iid, label in db.session.query(FormItem.id, FormItem.label)
             .filter(FormItem.version_id == row[1], FormItem.archived.is_(False)).all()}
    return row[0], items


class Ctx:
    """Template and item ids, loaded once per request."""

    def __init__(self):
        self.tpl: Dict[str, Optional[int]] = {}
        self.items: Dict[str, Dict[str, int]] = {}
        for key in (PROFILE,) + REPORT_KINDS:
            self.tpl[key], self.items[key] = _template_items(key)
        # Profile template is optional once core projects exist; quarter+final still required for reports
        self.problems = [f'Template "{layout.TEMPLATE_NAMES[k]}" is not published.' for k in (QUARTER, FINAL)
                         if self.tpl[k] is None]

    def ids(self, key: str, labels: Dict[str, str]) -> Dict[int, str]:
        """item id -> short key, for the labels that exist in the template."""
        return {self.items[key][label]: short for short, label in labels.items() if label in self.items[key]}


# ------------------------------------------------------------------ queries
def norm_email(v) -> str:
    return str(v or '').strip().lower()


def _project_dict_from_row(row: Project) -> dict:
    expected = parse_amount(row.expected_spending)
    if expected is None:
        expected = parse_amount(row.amount_granted)
    return {
        'project_id': row.id,
        'reference': row.reference,
        'title': row.title or '',
        'ns': (
            row.national_society.name
            if row.national_society is not None
            else (row.organization_name or '')
        ),
        'status': row.status or 'Open',
        'modality': row.funding_modality or '',
        'categories': row.categories or '',
        'start': row.start_date,
        'end': row.end_date,
        'granted': parse_amount(row.amount_granted),
        'expected': expected,
        'overview': row.planned_overview or '',
        'ns_focal': row.focal_name or '',
        'ns_focal_email': row.focal_email or '',
        'pm': row.manager_name or '',
        'pm_email': row.manager_email or '',
        'country_id': row.country_id,
        'logframe': row.plan_data if isinstance(row.plan_data, list) else None,
        'aes_id': None,
        'period_name': None,
    }


def _profiles_from_registry(reference: Optional[str] = None, with_logframe: bool = False,
                            pm_email: Optional[str] = None) -> Dict[str, dict]:
    q = Project.query.options(joinedload(Project.national_society))
    if reference:
        q = q.filter(Project.reference == reference)
    if pm_email is not None:
        email = norm_email(pm_email)
        if not email:
            return {}
        q = q.filter(func.lower(func.trim(Project.manager_email)) == email)
    out: Dict[str, dict] = {}
    for row in q.all():
        d = _project_dict_from_row(row)
        if not with_logframe:
            d.pop('logframe', None)
            d['logframe'] = None
        out[row.reference] = d
    return out


def _profiles_legacy(ctx: Ctx, reference: Optional[str] = None, with_logframe: bool = False,
                     pm_email: Optional[str] = None) -> Dict[str, dict]:
    """Legacy: hidden profile assignments with period ``<reference> Project``."""
    if ctx.tpl[PROFILE] is None:
        return {}
    by_item = ctx.ids(PROFILE, PROFILE_LABELS)
    spend_id = ctx.items[PROFILE].get('Expected spending')
    frame_id = ctx.items[PROFILE].get('Outcomes and outputs')
    wanted = list(by_item) + ([spend_id] if spend_id else []) + ([frame_id] if with_logframe and frame_id else [])
    q = (db.session.query(AssignedForm.id, AssignedForm.period_name, AssignmentEntityStatus.id,
                          AssignmentEntityStatus.entity_id, FormData.form_item_id, FormData.value,
                          FormData.numeric_value, FormData.disagg_data)
         .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
         .join(FormData, FormData.assignment_entity_status_id == AssignmentEntityStatus.id)
         .filter(AssignedForm.template_id == ctx.tpl[PROFILE], FormData.form_item_id.in_(wanted)))
    if reference:
        q = q.filter(AssignedForm.period_name == layout.period_name(reference, layout.PROFILE_PERIOD))
    if pm_email is not None:
        pm_item = ctx.items[PROFILE].get(PROFILE_LABELS['pm_email'])
        pm_email = norm_email(pm_email)
        if not pm_item or not pm_email:
            return {}
        mine = (db.session.query(AssignmentEntityStatus.assigned_form_id)
                .join(FormData, FormData.assignment_entity_status_id == AssignmentEntityStatus.id)
                .filter(FormData.form_item_id == pm_item, func.lower(func.trim(FormData.value)) == pm_email))
        q = q.filter(AssignedForm.id.in_(mine))
    projects: Dict[int, dict] = {}
    for af_id, period, aes_id, country_id, item_id, value, numeric, disagg in q.all():
        p = projects.setdefault(af_id, {'period_name': period, 'aes_id': aes_id, 'country_id': country_id,
                                        'expected': None, 'logframe': None, 'project_id': None})
        if item_id == spend_id:
            p['expected'] = parse_amount((disagg or {}).get(EXPECTED_CELL))
        elif item_id == frame_id:
            p['logframe'] = disagg if isinstance(disagg, list) else None
        else:
            p[by_item[item_id]] = value if value not in (None, '') else (numeric if numeric is not None else '')
    out: Dict[str, dict] = {}
    for p in projects.values():
        ref = str(p.get('reference') or p['period_name'].rsplit(' ', 1)[0]).strip()
        p['reference'] = ref
        p['status'] = p.get('status') or 'Open'
        p['granted'] = parse_amount(p.get('granted'))
        p['start'], p['end'] = parse_date(p.get('start')), parse_date(p.get('end'))
        out[ref] = p
    return out


def _profiles(ctx: Ctx, reference: Optional[str] = None, with_logframe: bool = False,
              pm_email: Optional[str] = None) -> Dict[str, dict]:
    """reference -> project dict. Prefers core ``project``; fills gaps from legacy profiles."""
    registry = _profiles_from_registry(reference=reference, with_logframe=with_logframe, pm_email=pm_email)
    if reference and registry:
        return registry
    legacy = _profiles_legacy(ctx, reference=reference, with_logframe=with_logframe, pm_email=pm_email)
    if not registry:
        return legacy
    # Merge: registry wins; legacy only for refs not yet migrated
    for ref, p in legacy.items():
        registry.setdefault(ref, p)
    return registry


def _like_escape(text: str) -> str:
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def _report_rows_modern(ctx: Ctx, project_ids: Dict[str, int], with_answers: bool = True) -> Dict[str, List[dict]]:
    """Reports keyed by reference using entity_type=project AES on per-project cycles."""
    if not project_ids:
        return {}
    from app.services.projects.service import parse_cycle_slot

    tpl_ids = {ctx.tpl[k]: k for k in REPORT_KINDS}
    tpl_ids.pop(None, None)
    if not tpl_ids:
        return {}
    id_to_ref = {pid: ref for ref, pid in project_ids.items()}
    q = (db.session.query(AssignedForm.template_id, AssignedForm.period_name, AssignedForm.is_active,
                          AssignedForm.is_closed, AssignedForm.id,
                          AssignmentEntityStatus.id, AssignmentEntityStatus.entity_id, AssignmentEntityStatus.status,
                          AssignmentEntityStatus.due_date, AssignmentEntityStatus.completion_rate,
                          AssignmentEntityStatus.submitted_at, AssignmentEntityStatus.status_timestamp)
         .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
         .filter(AssignedForm.template_id.in_(list(tpl_ids)),
                 AssignmentEntityStatus.entity_type == ENTITY_TYPE,
                 AssignmentEntityStatus.entity_id.in_(list(id_to_ref))))
    # reference -> country_id for API/overview
    country_by_ref = {
        ref: cid for ref, cid in db.session.query(Project.reference, Project.country_id)
        .filter(Project.id.in_(list(id_to_ref.keys()))).all()
    }
    reports: Dict[int, dict] = {}
    for (tpl_id, period_name, active, closed, af_id, aes_id, project_id, status, due, comp,
         submitted_at, status_ts) in q.all():
        ref = id_to_ref.get(project_id)
        if not ref:
            continue
        period = parse_cycle_slot(period_name) or period_name
        reports[aes_id] = {
            'aes_id': aes_id, 'assignment_id': af_id, 'reference': ref, 'period': period,
            'kind': tpl_ids[tpl_id],
            'active': bool(active), 'closed': bool(closed),
            'status': status_value(status), 'due': due,
            'completion': float(comp) if comp is not None else None,
            'submitted_at': submitted_at or status_ts,
            'country_id': country_by_ref.get(ref), 'project_id': project_id,
            'overall': None, 'activities': None, 'actual': None, 'expected': None, 'author': None, 'frame': None,
        }
    if reports and with_answers:
        _attach_answers(ctx, reports)
    by_ref: Dict[str, List[dict]] = defaultdict(list)
    for r in reports.values():
        by_ref[r['reference']].append(r)
    return by_ref


def _report_rows_legacy(ctx: Ctx, reference: Optional[str] = None, with_answers: bool = True,
                        references: Optional[Iterable[str]] = None) -> Dict[str, List[dict]]:
    """Legacy: period_name = ``<reference> Y1Q2``, entity_type=country."""
    tpl_ids = {ctx.tpl[QUARTER]: QUARTER, ctx.tpl[FINAL]: FINAL}
    tpl_ids.pop(None, None)
    if not tpl_ids:
        return {}
    q = (db.session.query(AssignedForm.template_id, AssignedForm.period_name, AssignedForm.is_active,
                          AssignmentEntityStatus.id, AssignmentEntityStatus.entity_id, AssignmentEntityStatus.status,
                          AssignmentEntityStatus.due_date, AssignmentEntityStatus.completion_rate,
                          AssignmentEntityStatus.submitted_at, AssignmentEntityStatus.status_timestamp)
         .join(AssignmentEntityStatus, AssignmentEntityStatus.assigned_form_id == AssignedForm.id)
         .filter(AssignedForm.template_id.in_(list(tpl_ids)),
                 AssignmentEntityStatus.entity_type == 'country'))
    if reference:
        escaped = reference.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        q = q.filter(AssignedForm.period_name.like(escaped + ' %', escape='\\'))
    wanted_refs = set(references) if references is not None else None
    if wanted_refs is not None:
        if not wanted_refs:
            return {}
        q = q.filter(or_(*[AssignedForm.period_name.like(_like_escape(r) + ' %', escape='\\') for r in wanted_refs]))
    reports: Dict[int, dict] = {}
    for tpl_id, period_name, active, aes_id, country_id, status, due, comp, submitted_at, status_ts in q.all():
        ref, _, period = period_name.rpartition(' ')
        if not ref or (reference and ref != reference) or (wanted_refs is not None and ref not in wanted_refs):
            continue
        # Skip shared-slot period names (no reference prefix)
        if period_name in (FINAL_SLOT,) or re.match(r'^Y\d+Q\d+$', period_name or ''):
            continue
        reports[aes_id] = {'aes_id': aes_id, 'reference': ref, 'period': period, 'kind': tpl_ids[tpl_id],
                           'active': bool(active), 'status': status_value(status), 'due': due,
                           'completion': float(comp) if comp is not None else None,
                           'submitted_at': submitted_at or status_ts, 'country_id': country_id,
                           'overall': None, 'activities': None, 'actual': None, 'author': None, 'frame': None}
    if reports and with_answers:
        _attach_answers(ctx, reports)
    by_ref: Dict[str, List[dict]] = defaultdict(list)
    for r in reports.values():
        by_ref[r['reference']].append(r)
    return by_ref


def _report_rows(ctx: Ctx, reference: Optional[str] = None, with_answers: bool = True,
                 references: Optional[Iterable[str]] = None) -> Dict[str, List[dict]]:
    """reference -> report dicts (assignment, status, due date and the answers the overview needs)."""
    if reference:
        wanted = {reference}
    elif references is not None:
        wanted = set(references)
    else:
        wanted = None

    if wanted is not None and not wanted:
        return {}

    all_registry = _profiles_from_registry(reference=reference if reference else None)
    if wanted is not None and not reference:
        profiles = {r: p for r, p in all_registry.items() if r in wanted}
    else:
        profiles = all_registry

    project_ids = {ref: p['project_id'] for ref, p in profiles.items() if p.get('project_id')}
    modern = _report_rows_modern(ctx, project_ids, with_answers=with_answers) if project_ids else {}

    missing = None
    if wanted is not None:
        missing = [r for r in wanted if not modern.get(r)]
        if not missing and modern:
            return modern
    legacy = _report_rows_legacy(
        ctx,
        reference=reference if (wanted is None or len(wanted) == 1) else None,
        with_answers=with_answers,
        references=missing if missing is not None else None,
    )
    if not modern:
        return legacy
    for ref, rows in legacy.items():
        if not modern.get(ref):
            modern[ref] = rows
    return modern


def _attach_answers(ctx: Ctx, reports: Dict[int, dict]):
    ids = {}
    for key, labels in KIND_LABELS.items():
        for item_id, short in ctx.ids(key, labels).items():
            ids[item_id] = (key, short)
    ids_list = list(ids)
    aes_ids = list(reports)
    for i in range(0, len(aes_ids), 5000):
        chunk = aes_ids[i:i + 5000]
        rows = (db.session.query(FormData.assignment_entity_status_id, FormData.form_item_id, FormData.value,
                                 FormData.disagg_data)
                .filter(FormData.assignment_entity_status_id.in_(chunk), FormData.form_item_id.in_(ids_list)).all())
        for aes_id, item_id, value, disagg in rows:
            kind, short = ids[item_id]
            r = reports[aes_id]
            if r['kind'] != kind:
                continue
            if short == 'spending':
                expected_cell, actual_cell = spending_cells(kind)
                r['actual'] = parse_amount((disagg or {}).get(actual_cell))
                r['expected'] = parse_amount((disagg or {}).get(expected_cell))
            elif short == 'frame':
                r['frame'] = disagg if isinstance(disagg, list) else None
            elif value:
                r[short] = str(value)


def _countries() -> Dict[int, dict]:
    return {cid: {'name': name, 'region': region or '', 'iso3': iso3}
            for cid, name, region, iso3 in db.session.query(Country.id, Country.name, Country.region, Country.iso3).all()}


# ------------------------------------------------------------------ MOMO wording and groups
OPEN_GROUP = ('Open', 'Active')        # MOMO: "Open" also covers Ongoing / On hold
CLOSED_GROUP = ('Closed', 'Archived')  # MOMO: "Closed" also covers Archived, Withdrawn ...


def matches_status(status: str, wanted: str) -> bool:
    if wanted == 'Open':
        return status in OPEN_GROUP
    if wanted == 'Closed':
        return status in CLOSED_GROUP
    return status == wanted


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return dt.date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def _quarter_index(period: str) -> Optional[int]:
    m = re.match(r'^Y(\d+)Q(\d+)$', period or '')
    return (int(m.group(1)) - 1) * 4 + int(m.group(2)) - 1 if m else None


def _project_row(p: dict, countries: Dict[int, dict]) -> dict:
    c = countries.get(p['country_id'], {})
    return {**p, 'country': c.get('name') or p.get('ns') or '', 'region': c.get('region', '')}


# ------------------------------------------------------------------ list page (MOMO "welcome")
def project_list(fund: str = '', region: str = '', country: str = '', status: str = '') -> dict:
    """MOMO's welcome page for CBF: filter choices, totals and the project list."""
    ctx = Ctx()
    if ctx.problems:
        return {'problems': ctx.problems}
    countries = _countries()
    rows = [_project_row(p, countries) for p in _profiles(ctx).values()]
    rows.sort(key=lambda r: ((r['country'] or '').casefold(), r['reference']))
    fund_types = ['CBF'] if rows else []
    if fund not in ('', 'CBF'):
        rows = []  # NSIA / ESF are not part of the Databank data yet

    # a country that is not in the selected region is dropped (MOMO)
    if region and country and not any(r['country'] == country and r['region'] == region for r in rows):
        country = ''

    def in_region(r):
        return not region or r['region'] == region

    statuses = {r['status'] for r in rows if in_region(r) and (not country or r['country'] == country) and r['status']}
    if 'Active' in statuses:
        statuses = (statuses - {'Active'}) | {'Open'}   # MOMO leaves "Ongoing" out, "Open" covers it
    regions = {r['region'] for r in rows if r['region'] and (not status or matches_status(r['status'], status))}
    countries_ok = {r['country'] for r in rows if r['country'] and in_region(r)
                    and (not status or matches_status(r['status'], status))}

    base = [r for r in rows if in_region(r) and (not country or r['country'] == country)]  # statistics ignore status
    shown = [r for r in base if not status or matches_status(r['status'], status)]
    stats = {
        'total': len(base),
        'open': sum(1 for r in base if r['status'] in OPEN_GROUP),
        'closed': sum(1 for r in base if r['status'] in CLOSED_GROUP),
        'funds': sum(r['granted'] or 0 for r in base),
        'with_amount': sum(1 for r in base if (r['granted'] or 0) > 0),
    }
    return {'problems': [], 'projects': shown, 'stats': stats,
            'fund_filter': fund if fund == 'CBF' else '', 'region_filter': region, 'country_filter': country,
            'status_filter': status, 'all_fund_types': fund_types, 'all_regions': sorted(regions),
            'all_countries': sorted(countries_ok), 'all_statuses': sorted(statuses)}


# ------------------------------------------------------------------ project page (MOMO "reference_detail")
def output_actual(out: dict) -> Optional[float]:
    """An output's actual amount: typed in the half-year report, else the sum of its activities' actual amounts."""
    typed = parse_amount(out.get('actual_budget'))
    if typed:
        return typed
    acts = [parse_amount(a.get('actual_budget')) for a in (out.get('activities') or []) if isinstance(a, dict)]
    acts = [a for a in acts if a is not None]
    return sum(acts) if acts else None


def _recalculate_outcome_budgets(outcomes):
    """MOMO: an outcome's actual budget is the sum of its outputs' actual budgets."""
    for o in outcomes:
        outs = o.get('outputs')
        if isinstance(outs, list) and outs:
            total = sum(output_actual(x) or 0 for x in outs if isinstance(x, dict))
            o['actual_budget'] = total if total > 0 else ''
    return outcomes


def _outcomes(frame) -> List[dict]:
    if isinstance(frame, str):
        try:
            frame = json.loads(frame)
        except ValueError:
            frame = None
    outcomes = [o for o in (frame if isinstance(frame, list) else []) if isinstance(o, dict)]
    return _recalculate_outcome_budgets(outcomes)


def project_detail(reference: str, pm_email: Optional[str] = None) -> Optional[dict]:
    """The project page data. With ``pm_email`` only a project that names that IFRC project manager is returned."""
    today = utcnow().date()
    ctx = Ctx()
    if ctx.problems:
        return None
    p = _profiles(ctx, reference=reference, pm_email=pm_email, with_logframe=True).get(reference)
    if not p or (pm_email is not None and norm_email(p.get('pm_email')) != norm_email(pm_email)):
        return None
    row = _project_row(p, _countries())
    reports = _report_rows(ctx, reference=reference).get(reference, [])
    quarters = [r for r in reports if r['kind'] in QUARTERLY_KINDS]
    final = next((r for r in reports if r['kind'] in FINAL_KINDS), None)
    base = row.get('expected') or row.get('granted')

    # a final report that was only prefilled by the import (still "pending") has no results to show; an NSIA project
    # without a final report shows the outcomes of its latest annual or half-year report
    outcomes = _outcomes(final['frame']) if final and final['status'] != 'pending' else []
    if not outcomes:
        framed = [r for r in reports if r['kind'] in (nl.ANNUAL, nl.SEMI) and r['frame'] and r['status'] != 'pending']
        if framed:
            outcomes = _outcomes(max(framed, key=lambda r: _naive(r['due']))['frame'])
    for r in reports:
        r['done'] = r['status'] in DONE_STATUSES
        r['submitted'] = r['submitted_at'] if r['done'] else None
        due = r['due'].date() if r['due'] else None
        r['deadline_status'] = None
        if due:
            r['deadline_status'] = 'red' if today > due else ('yellow' if today >= due - dt.timedelta(days=14) else None)
        r['rate'] = None
        r['kind_name'] = KIND_NAMES.get(r['kind'], r['kind'])
        if r['kind'] in NSIA_KINDS and r['kind'] not in FINAL_KINDS:
            idx = _quarter_index(r['period'])
            r['label'] = r['period']
            span = {nl.QUARTER: 3, nl.SEMI: 6, nl.ANNUAL: 12}[r['kind']]
            first = 0 if idx is None else (idx // 4) * 12 if span > 3 else idx * 3  # half-year and annual: from the year start
            r['start'] = add_months(p['start'], first) if idx is not None and p['start'] else None
            r['end'] = add_months(p['start'], first + span) if idx is not None and p['start'] else None
            if r['actual'] is not None and r['expected']:
                r['rate'] = round(100.0 * r['actual'] / r['expected'], 2)
        elif r['kind'] == QUARTER:
            idx = _quarter_index(r['period'])
            r['label'] = r['period']
            # MOMO stores the reporting period; here it follows from the project start (3-month quarters)
            r['start'] = add_months(p['start'], 3 * idx) if idx is not None and p['start'] else None
            r['end'] = add_months(p['start'], 3 * idx + 3) if idx is not None and p['start'] else None
            if r['actual'] is not None and base:
                r['rate'] = round(100.0 * r['actual'] / base, 2)
        elif r['kind'] == nl.FINAL:
            r['label'] = 'Final'
            r['start'], r['end'] = p['start'], p['end']
            if r['actual'] is not None and r['expected']:
                r['rate'] = round(100.0 * r['actual'] / r['expected'], 2)
        else:
            r['label'] = 'Final'
            r['start'], r['end'] = p['start'], p['end']
            planned = sum(parse_amount(o.get('planned_budget')) or 0 for o in outcomes)
            actual = sum(parse_amount(o.get('actual_budget')) or 0 for o in outcomes)
            if planned and actual:
                r['rate'] = round(100.0 * actual / planned, 2)
    reports.sort(key=lambda r: (r['due'] is None, _naive(r['due']), r['kind'] in FINAL_KINDS))

    outcomes_actual = sum(parse_amount(o.get('actual_budget')) or 0 for o in outcomes)
    actuals = [q['actual'] for q in quarters if q['actual'] is not None]
    nsia_actuals = [r['actual'] for r in reports if r['kind'] in (nl.ANNUAL, nl.FINAL) and r['actual'] is not None]
    if outcomes_actual > 0 and not nsia_actuals:
        expenditure = outcomes_actual
    elif nsia_actuals:
        expenditure = sum(nsia_actuals)  # MOMO: the annual and the final report each add their actual amount
    else:
        expenditure = max(actuals) if actuals else None  # quarterly actuals are "to date"
    row.update({'reports': reports, 'expenditure': expenditure, 'outcomes': outcomes,
                'categories_list': [c.strip() for c in re.split(r'[,;]', row.get('categories') or '') if c.strip()]})
    return row


# ------------------------------------------------------------------ personal PM page (MOMO "pm_personal")
SPEND_AMBER, SPEND_GREEN = 45.0, 75.0   # MOMO: spending rate < 45 red, < 75 amber
LIGHT_LABELS = {'green': 'On track', 'amber': 'Partially on track', 'red': 'Not on track', 'grey': 'No data'}


def _naive(d: Optional[dt.datetime]) -> dt.datetime:
    """UTC wall clock with tzinfo removed, so naive and aware instants sort together."""
    if not isinstance(d, dt.datetime):
        return dt.datetime.min
    from app.utils.common.datetime_helpers import naive_utc

    return naive_utc(d) or dt.datetime.min


def spend_light(rate: Optional[float]) -> str:
    if rate is None:
        return 'grey'
    return 'green' if rate >= SPEND_GREEN else ('amber' if rate >= SPEND_AMBER else 'red')


def _pm_project(p: dict, reports: List[dict], countries: Dict[int, dict], today: dt.date) -> dict:
    """One card of the PM page: the latest report's traffic lights, spending rate and next deadline."""
    base = p.get('expected') or p.get('granted')
    done = [r for r in reports if r['overall'] and r['status'] not in ('pending', 'cancelled')]
    latest = max(done, key=lambda r: _naive(r['submitted_at'] or r['due']), default=None)
    overall = activities = rate = None
    if latest:
        overall = assessment_light(latest['overall'])
        if latest['kind'] in NSIA_KINDS:  # NSIA: every report has its own expected spending
            activities = assessment_light(latest['activities']) if latest['activities'] else None
            if latest['actual'] is not None and latest['expected']:
                rate = round(100.0 * latest['actual'] / latest['expected'], 1)
        elif latest['kind'] in QUARTERLY_KINDS:
            activities = assessment_light(latest['activities']) if latest['activities'] else None
            if latest['actual'] is not None and base:
                rate = round(100.0 * latest['actual'] / base, 1)
    lights = [x for x in (overall, activities) if x]
    sr = spend_light(rate)
    if 'red' in lights or sr == 'red':
        severity = 'red'
    elif 'amber' in lights or sr == 'amber':
        severity = 'amber'
    elif lights or rate is not None:
        severity = 'green'
    else:
        severity = 'grey'
    is_open = p['status'] in OPEN_GROUP
    nxt = None
    if is_open:
        # periods before the latest submitted one that were never reported (import history) are not "next"
        cut = max((_naive(r['due']) for r in reports if r['status'] in DONE_STATUSES and r['due']), default=None)
        pending = [r for r in reports if r['status'] not in IDLE_STATUSES and r['due']
                   and (cut is None or _naive(r['due']) >= cut)]
        if pending:
            r = min(pending, key=lambda x: (_naive(x['due']), x['kind'] in FINAL_KINDS))
            due = r['due'].date()
            nxt = {'label': 'Final report' if r['kind'] in FINAL_KINDS else r['period'], 'due': due,
                   'status': 'red' if today > due else ('yellow' if today >= due - dt.timedelta(days=14) else None)}
    c = countries.get(p['country_id'], {})
    return {'reference': p['reference'], 'title': p.get('title') or p['reference'],
            'country': c.get('name') or p.get('ns') or '', 'status': p['status'], 'is_open': is_open,
            'amount': p.get('granted') or 0, 'overall': overall, 'activities': activities, 'spending': rate,
            'spending_light': sr, 'severity': severity, 'next_deadline': nxt}


def pm_projects(email: str) -> dict:
    """The projects whose "IFRC project manager email" equals ``email``."""
    email = norm_email(email)
    empty = {'problems': [], 'projects': [], 'pm_name': '', 'email': email}
    ctx = Ctx()
    if ctx.problems:
        return {**empty, 'problems': ctx.problems}
    profiles = {ref: p for ref, p in _profiles(ctx, pm_email=email).items() if norm_email(p.get('pm_email')) == email}
    if not profiles:
        return empty
    today = utcnow().date()
    reports = _report_rows(ctx, references=list(profiles))
    countries = _countries()
    cards = [_pm_project(p, reports.get(ref, []), countries, today) for ref, p in profiles.items()]
    sev_order = {'red': 0, 'amber': 1, 'green': 2, 'grey': 3}
    cards.sort(key=lambda c: (sev_order.get(c['severity'], 9), (c['country'] or '').casefold(), c['reference']))
    pm_name = next((p.get('pm') for p in profiles.values() if p.get('pm')), '')
    return {'problems': [], 'projects': cards, 'pm_name': pm_name, 'email': email}


# ------------------------------------------------------------------ NSIA tracking table (MOMO "Outcomes & outputs indicators tracking table")
def _year_of(r: dict, years: int) -> Optional[int]:
    m = re.match(r'^Y(\d+)Q(\d+)$', r['period'] or '')
    if m:
        return int(m.group(1))
    return years if r['kind'] == nl.FINAL else None


def _indicator_total(values: List[str]) -> str:
    vals = [v for v in values if v not in (None, '')]
    if not vals:
        return ''
    nums = [parse_amount(v) for v in vals]
    if all(n is not None for n in nums):
        total = sum(nums)
        return str(int(total)) if float(total).is_integer() else str(round(total, 2))
    return str(vals[-1])


def tracking_table(reference: str) -> Optional[dict]:
    """The NSIA tracking table of one project: per outcome, output and indicator the planned baseline and target and
    the values reported in the half-year (semi), annual and final reports, by project year; ``None`` without a plan."""
    ctx = Ctx()
    p = _profiles(ctx, reference=reference, with_logframe=True).get(reference)
    plan = [o for o in (p or {}).get('logframe') or [] if isinstance(o, dict)]
    if not p or not plan or not any(ctx.tpl[k] for k in NSIA_KINDS):
        return None
    reports = [r for r in _report_rows(ctx, reference=reference).get(reference, [])
               if r['kind'] in (nl.SEMI, nl.ANNUAL, nl.FINAL) and r['status'] != 'pending']
    from plugins.nsd_projects.constants import total_years

    years = total_years(p.get('start'), p.get('end')) or max([_year_of(r, 1) or 1 for r in reports] + [1])
    frames = {}  # (kind, year) -> outcomes of that report
    for r in reports:
        year = _year_of(r, years)
        kind = 'semi' if r['kind'] == nl.SEMI else 'annual'
        if year:
            frames[(kind, year)] = _outcomes(r['frame'])

    def cell(kind, year, oi, ui=None, ii=None, field=None):
        oc = (frames.get((kind, year)) or [])
        oc = oc[oi] if oi < len(oc) else None
        if oc is None:
            return None
        if ui is None:
            node = oc
        else:
            outs = oc.get('outputs') or []
            node = outs[ui] if ui < len(outs) else None
            if node is None:
                return None
        if ii is not None:
            inds = node.get('indicators') or []
            node = inds[ii] if ii < len(inds) else None
            return (node or {}).get('actual_target')
        return output_actual(node) if ui is not None else parse_amount(node.get('actual_budget'))

    def indicators(items, oi, ui=None):
        rows = []
        for ii, ind in enumerate(x for x in (items or []) if isinstance(x, dict)):
            values = {y: {k: cell(k, y, oi, ui, ii) for k in ('semi', 'annual')} for y in range(1, years + 1)}
            annual = [values[y]['annual'] for y in values]
            rows.append({'name': ind.get('name'), 'baseline': ind.get('baseline'), 'target': ind.get('target'),
                         'values': values, 'total': _indicator_total(annual)})
        return rows

    def expense(planned, oi, ui=None):
        by_year = {y: cell('annual', y, oi, ui) for y in range(1, years + 1)}
        total = sum(v for v in by_year.values() if v) or None
        planned = parse_amount(planned)
        pct = lambda v: round(100.0 * v / planned) if v is not None and planned else None
        return {'planned': planned, 'by_year': by_year, 'pct': {y: pct(v) for y, v in by_year.items()},
                'total': total, 'total_pct': pct(total)}

    out = []
    for oi, oc in enumerate(plan):
        outputs = []
        for ui, op in enumerate(x for x in (oc.get('outputs') or []) if isinstance(x, dict)):
            outputs.append({'name': op.get('name'), 'expense': expense(op.get('planned_budget'), oi, ui),
                            'indicators': indicators(op.get('indicators'), oi, ui)})
        out.append({'category': oc.get('category'), 'definition': oc.get('definition'),
                    'expense': expense(oc.get('planned_budget'), oi), 'indicators': indicators(oc.get('indicators'), oi),
                    'outputs': outputs})
    return {'years': years, 'outcomes': out}


def nsia_info(project, detail: dict) -> Optional[dict]:
    """The extra project information of an NSIA project (level of implementation, sub-thematic, ICRC liaison), read from
    the prefilled project information of its reports, and the current project year; ``None`` for other funds."""
    from plugins.nsd_projects.constants import is_nsia, total_years

    if not is_nsia(project.fund):
        return None
    ctx = Ctx()
    wanted = {label: short for short, label in (('level', nl.LEVEL), ('sub', nl.SUB_THEMATIC), ('icrc', nl.ICRC_LIAISON))}
    info = {'level': '', 'sub': '', 'icrc': ''}
    for kind in NSIA_KINDS:
        ids = {iid: wanted[label] for label, iid in ctx.items[kind].items() if label in wanted}
        aes_ids = [r['aes_id'] for r in detail.get('reports', []) if r['kind'] == kind][:1]
        if not ids or not aes_ids:
            continue
        for item_id, value in (db.session.query(FormData.form_item_id, FormData.value)
                               .filter(FormData.assignment_entity_status_id == aes_ids[0],
                                       FormData.form_item_id.in_(list(ids))).all()):
            if value and not info[ids[item_id]]:
                info[ids[item_id]] = str(value)
        if all(info.values()):
            break
    years = total_years(project.start_date, project.end_date)
    today = utcnow().date()
    current = None
    if project.start_date and years:
        current = min(years, max(1, (today.year - project.start_date.year) - ((today.month, today.day) < (project.start_date.month, project.start_date.day)) + 1))
    info['current_year'] = f'Year {current} out of {years} total years' if current else ''
    return info
