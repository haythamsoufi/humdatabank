"""Apply a parsed NSD master workbook onto core Project + per-project CBF cycles.

Projects are stored in core ``project``. Each report is an AES on a *per-project*
``AssignedForm`` (``scope=project_cycle``, period ``<ref> · Y1Q2`` / ``Final``)
with ``entity_type=project``.

analyze() reads only. run() writes, one project per transaction, so one bad project
never blocks the others. run() holds the NSD import lock (``lock.py``), so the uploaded-file
import, the daily refresh and ``flask nsd-refresh`` never run at the same time.

What a run may change (see README, "Who owns which field"):
- project fields (title, dates, amounts, contacts, status) follow MOMO;
- the due date, active flag and NSD audience of a report follow MOMO until a Databank admin
  changes them (``ownership.py``);
- report answers are written only into reports nobody worked on yet (or with the overwrite
  option), never into a report that was handed in (submitted, sent for review, approved);
  unchanged values are not rewritten and ``submitted_at`` is never moved by a refresh;
- contacts get access to their own project only; deactivated accounts stay deactivated;
- report templates are not touched: they change only with ``flask nsd-ensure-templates``.
"""
import datetime as dt
import json
import unicodedata
from types import SimpleNamespace
from collections import defaultdict
from typing import Callable, Dict, List, Optional

from sqlalchemy import func

from app import db
from app.models import (AssignedForm, AssignmentEntityStatus, Country, FormData, FormItem, FormSection, FormTemplate,
                        FormTemplateVersion, RepeatGroupData, RepeatGroupInstance, User)
from app.models.enums import AssignmentEntityStatusValue
from app.models.organization import NationalSociety
from app.models.projects import Project
from app.services.assignments.completion_service import AssignmentCompletionService
from app.services.assignments.workflow_service import apply_entity_status_change
from app.utils.common.datetime_helpers import utcnow

from plugins.nsd_projects.constants import ENTITY_TYPE, FINAL_SLOT, parse_quarter_slot, total_years
from plugins.nsd_projects import schedule as nsd_schedule

from plugins.nsd_projects import final_labels as fl
from plugins.nsd_projects import nsia_labels as nl
from . import lock as import_lock
from . import restrictions
from . import layout
from .ownership import FieldOwnership
from .workbook import Book, logframe_structure

ENTITY = 'project'  # contacts get access to the projects that name them, not to the whole country
ENSURE_TEMPLATES_HINT = nsd_schedule.ENSURE_TEMPLATES_HINT

# A report in one of these states was handed in: a refresh never writes into it.
HANDED_IN = frozenset({
    AssignmentEntityStatusValue.submitted.value,
    AssignmentEntityStatusValue.sent_for_review.value,
    AssignmentEntityStatusValue.approved.value,
})

# items the importer prefills in each report; they do not count as report history
PREFILLED = {
    'CBF quarter': ('National Society', 'Title', 'Reference', 'Funding Modality', 'Categories/Thematics', 'Start Date', 'End Date',
                    'Amount Granted (in CHF)', 'NS Focal Person', 'IFRC Project Manager', 'Spending'),
    'CBF final report': ('National Society', 'Title', 'Reference', 'Funding Modality', 'Categories/Thematics', 'Start Date',
                         'End Date', 'Amount Granted (in CHF)', 'NS Focal Person', 'IFRC Project Manager',
                         'Overview of the initiative as planned', 'Outcomes and outputs'),
}
_NSIA_INFO = tuple(label for label, _ in nl.INFO_FIELDS)
PREFILLED.update({
    nl.QUARTER: _NSIA_INFO + (nl.SPENDING,),
    nl.SEMI: _NSIA_INFO + (nl.SPENDING, nl.LOGFRAME),
    nl.ANNUAL: _NSIA_INFO + (nl.SPENDING, nl.LOGFRAME),
    nl.FINAL: _NSIA_INFO + (nl.SPENDING, nl.LOGFRAME),
})
NSIA_KINDS = nl.KINDS


def matrix_rows(rows: List[dict]) -> dict:
    """Core matrix data for rows added in the form: ids u<9-digit sequence>0000 keep the order; empty cells are
    not stored."""
    out = {}
    for n, row in enumerate(rows, 1):
        rid = 'u' + format(n, '09d') + '0000'
        out[f'row_label|{rid}'] = ''
        for col, v in row.items():
            if v not in (None, ''):
                out[f'{rid}_{col}'] = str(v)
    return out


class TemplateProblem(Exception):
    pass


def _norm(s: str) -> str:
    return ' '.join(str(s or '').casefold().split())


def _norm_name(s: str) -> str:
    """National Society names compared loosely: no accents, no punctuation, no leading "The"."""
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().casefold()
    words = ''.join(c if c.isalnum() else ' ' for c in s).split()
    return ' '.join(words[1:] if words[:1] == ['the'] else words)


# --------------------------------------------------------------------- lookups
class Lookups:
    """Templates, National Societies and users, loaded once per run."""

    def __init__(self, write: bool = False):
        self.templates: Dict[str, dict] = {}
        self.problems: List[str] = []
        # Templates are never built here: only `flask nsd-ensure-templates` creates or changes them.
        # Profile template is optional (identity lives in core project); quarter + final are required.
        for key, name in layout.TEMPLATE_NAMES.items():
            required = key != 'profile' and write
            self._load_template(key, name, required=required)
        self.ns_index, self.ns_by_country = self._ns_index()
        self.ns_country = {i: c for i, c in db.session.query(NationalSociety.id, NationalSociety.country_id).all()}
        self.user_ids = {restrictions.email_key(e): uid for uid, e in db.session.query(User.id, User.email).all() if e}
        self.nsd_roles = restrictions.load_roles()
        for code in restrictions.missing_roles(self.nsd_roles):
            self.problems.append(f'Role "{code}" does not exist yet. Run the RBAC seed so the NSD admin permission role is created.')
        self.access_groups = {}
        self.editor_role = None
        self.pm_overview_role = None
        if write:
            try:
                self.access_groups = restrictions.ensure_nsd_access_groups()
                self.editor_role = restrictions.ensure_editor_role()
                self.pm_overview_role = restrictions.ensure_pm_overview_role()
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                self.access_groups = {}
                self.editor_role = None
                self.pm_overview_role = None
                self.problems.append(f'Could not prepare NSD Access Groups: {exc}')

    def _load_template(self, key: str, name: str, required: bool = True):
        row = (db.session.query(FormTemplate, FormTemplateVersion)
               .join(FormTemplateVersion, FormTemplateVersion.id == FormTemplate.published_version_id)
               .filter(FormTemplateVersion.name == name).first())
        if not row:
            if required:
                self.problems.append(f'Template "{name}" is not published. {ENSURE_TEMPLATES_HINT}')
            return
        tpl, ver = row
        # plain objects, not ORM rows: ORM rows expire at every commit and would re-query on each access
        sections = {s.id: SimpleNamespace(id=s.id, name=s.name)
                    for s in FormSection.query.filter_by(version_id=ver.id, archived=False).all()}
        items = defaultdict(list)
        for it in FormItem.query.filter_by(version_id=ver.id, archived=False).all():
            items[_norm(it.label)].append(SimpleNamespace(id=it.id, section_id=it.section_id, label=it.label))
        self.templates[key] = {'tpl': SimpleNamespace(id=tpl.id), 'version_id': ver.id, 'sections': sections,
                               'items': items, 'sections_by_name': {_norm(s.name): s for s in sections.values()}}

    @staticmethod
    def _ns_index():
        """(normalised name -> NS ids, ISO3 -> NS ids) over all National Societies (incl. inactive)."""
        by_name, by_country = defaultdict(set), defaultdict(set)
        rows = (
            db.session.query(NationalSociety, Country.iso3)
            .join(Country, Country.id == NationalSociety.country_id)
            .all()
        )
        for ns, iso3 in rows:
            for n in [ns.name] + [v for v in (ns.name_translations or {}).values() if isinstance(v, str)]:
                by_name[_norm_name(n)].add(ns.id)
            if iso3:
                by_country[iso3.upper()].add(ns.id)
        return by_name, by_country

    def match_ns(self, name: str, iso3: str = '') -> Optional[int]:
        """Match an NS by name (active or inactive); ISO3 fallback when the country has exactly one NS.

        Also accepts a workbook name that is a prefix of the stored name (e.g. ``Nicaraguan Red Cross``
        vs ``Nicaraguan Red Cross* dissolved …``).
        """
        key = _norm_name(name)
        ids = set(self.ns_index.get(key, set()))
        if len(ids) != 1 and key:
            cands = set()
            for nkey, nids in self.ns_index.items():
                if nkey == key:
                    cands |= nids
                elif nkey.startswith(key + " ") or key.startswith(nkey + " "):
                    cands |= nids
            if len(cands) == 1:
                ids = cands
            elif not ids and cands:
                ids = cands
        if len(ids) != 1 and iso3:
            ids = set(self.ns_by_country.get(iso3.strip().upper(), set()))
        return next(iter(ids)) if len(ids) == 1 else None

    def item(self, key: str, label: str, section: Optional[str] = None):
        t = self.templates[key]
        cands = t['items'].get(_norm(label), [])
        if section:
            cands = [i for i in cands if _norm(t['sections'][i.section_id].name) == _norm(section)]
        if not cands:
            raise TemplateProblem(f'Template "{layout.TEMPLATE_NAMES[key]}" has no item "{label}"'
                                  + (f' in section "{section}"' if section else '') + f'. {ENSURE_TEMPLATES_HINT}')
        return cands[0]

    def section(self, key: str, name: str):
        s = self.templates[key]['sections_by_name'].get(_norm(name))
        if not s:
            raise TemplateProblem(f'Template "{layout.TEMPLATE_NAMES[key]}" has no section "{name}". {ENSURE_TEMPLATES_HINT}')
        return s


# -------------------------------------------------------------------- analysis
def analyze(book: Book) -> dict:
    """What an import would do, without writing anything."""
    lk = Lookups()
    projects = book.rows['Projects']
    refs = [p['reference'] for p in projects]
    existing = set()
    if refs:
        existing = {
            r for (r,) in db.session.query(Project.reference).filter(Project.reference.in_(refs)).all()
        }
    unmatched_ns = sorted({p['ns_name'] for p in projects if lk.match_ns(p['ns_name'], p['country_iso3']) is None})
    emails = {restrictions.email_key(p[k]) for p in projects for k in ('ns_focal_email', 'ifrc_pm_email') if p.get(k)}
    unknown_emails = sorted(e for e in emails if e not in lk.user_ids)

    sched = book.rows['Schedule']
    types = defaultdict(int)
    for r in sched:
        types[r['report_type']] += 1
    missing = nsd_schedule.missing_templates()
    problems = list(lk.problems) + ([f'NSD report templates are not published: {", ".join(missing)}. '
                                     f'{ENSURE_TEMPLATES_HINT}'] if missing else [])
    return {
        'problems': problems,
        'projects': {'total': len(projects), 'new': len(projects) - len(existing), 'existing': len(existing)},
        'ns': {'matched': len(projects) - sum(1 for p in projects if lk.match_ns(p['ns_name'], p['country_iso3']) is None),
               'unmatched_names': unmatched_ns[:30], 'unmatched_count': len(unmatched_ns)},
        'access': {
            'emails': len(emails),
            'matched': len(emails) - len(unknown_emails),
            'unknown': len(unknown_emails),
            'unknown_sample': unknown_emails[:10],
            'will_create': len(unknown_emails),
            'will_create_sample': unknown_emails[:10],
            'focal_group': restrictions.FOCAL_GROUP_NAME,
            'pm_group': restrictions.PM_GROUP_NAME,
        },
        'logframe_projects': len({r['reference'] for r in book.rows['Logframe']}),
        'logframe_rows': len(book.rows['Logframe']),
        'schedule': dict(types),
        'quarterly': len(book.rows['Quarterly']),
        'final': len(book.rows['FinalCBF']),
        'nsia_reports': len(book.rows['NSIAReports']),
    }


# ----------------------------------------------------------------------- write
class Run:
    def __init__(self, book: Book, user_id: int, overwrite_reports: bool, progress: Callable[[int, int, str], None],
                 cancelled: Callable[[], bool]):
        self.book, self.uid, self.overwrite = book, user_id, overwrite_reports
        self.progress, self.cancelled = progress, cancelled
        self.lk = Lookups(write=True)
        self.ownership = FieldOwnership.load()
        self.stats = defaultdict(int)
        self.roles = {}
        self.messages: List[str] = []
        # Collected for the compact summary at the top of the change log.
        self.inactive_contacts: Dict[str, List[str]] = defaultdict(list)   # email -> project references
        self.ambiguous_contacts: Dict[str, List[str]] = defaultdict(list)
        self.revoked: List[str] = []
        self.team_changes: Dict[str, List[str]] = {'added': [], 'removed': []}
        self._touched = False  # did the current report get a changed value?
        self.logframes = defaultdict(list)
        for r in book.rows['Logframe']:
            self.logframes[r['reference']].append(r)
        self.sched = defaultdict(list)
        for r in book.rows['Schedule']:
            self.sched[r['reference']].append(r)
        self.quarterly = defaultdict(dict)
        for r in book.rows['Quarterly']:
            self.quarterly[r['reference']][r['period']] = r
        self.final = {r['reference']: r for r in book.rows['FinalCBF']}
        self.nsia = {(r['reference'], r['report_type'], r['period']): r for r in book.rows['NSIAReports']}

    def note(self, msg: str):
        if len(self.messages) < 200:
            self.messages.append(msg)

    def flag_missing_projects(self) -> None:
        """NSD projects in the Databank that this workbook no longer has. They are listed, never deleted."""
        refs = {p['reference'] for p in self.book.rows['Projects']}
        rows = db.session.query(Project.reference).filter(Project.portfolio == 'NSD').all()
        self.missing_projects = sorted(r for (r,) in rows if r and r not in refs)
        self.stats['projects_not_in_momo'] = len(self.missing_projects)

    def summary(self) -> List[str]:
        """Short lines for the top of the change log (it shows only the first messages)."""
        lines = []

        def sample(values, n=8):
            values = list(values)
            return ', '.join(values[:n]) + (f' and {len(values) - n} more' if len(values) > n else '')

        kept = self.ownership.kept
        if kept:
            names = {'due': 'due date', 'active': 'active flag', 'audience': 'NSD groups'}
            lines.append(f'Kept {len(kept)} Databank change(s) an admin made after the last import (MOMO not applied): '
                         + sample(f"{k['cycle']} {names.get(k['field'], k['field'])}" for k in kept))
        if self.inactive_contacts:
            lines.append(f'{len(self.inactive_contacts)} MOMO contact(s) have a deactivated account; they were not '
                         'reactivated and got no access: '
                         + sample(f"{e} ({', '.join(sorted(set(r)))})" for e, r in sorted(self.inactive_contacts.items())))
        if self.ambiguous_contacts:
            lines.append(f'{len(self.ambiguous_contacts)} MOMO contact email(s) match more than one active account; '
                         'no access granted: ' + sample(sorted(self.ambiguous_contacts)))
        if self.revoked:
            lines.append(f'Removed project access of {len(self.revoked)} former contact(s): ' + sample(self.revoked))
        added, removed = self.team_changes.get('added') or [], self.team_changes.get('removed') or []
        if added or removed:
            lines.append(f'NSD Team group synced with the NSD admins: {len(added)} added'
                         + (f' ({sample(added)})' if added else '') + f', {len(removed)} removed'
                         + (f' ({sample(removed)})' if removed else '') + '.')
        missing = getattr(self, 'missing_projects', [])
        if missing:
            lines.append(f'{len(missing)} NSD project(s) are in the Databank but not in this MOMO workbook '
                         '(left unchanged, check in MOMO): ' + sample(missing))
        if self.ownership.first_tracked:
            lines.append(f'{self.ownership.first_tracked} due date / active / group value(s) set from MOMO for the '
                         'first time since change tracking started.')
        return lines

    def result(self, failed: int, cancelled: bool = False) -> dict:
        return {'stats': dict(self.stats), 'messages': self.summary() + self.messages, 'failed': failed,
                'cancelled': cancelled}

    # -- low level writers
    @staticmethod
    def same_answer(fd, value=None, disagg=None, dtype=None) -> bool:
        """True when the stored answer already is what the import would write."""
        if fd.data_not_available or fd.not_applicable:
            return False
        if disagg is not None:
            return fd.value is None and fd.disagg_data == disagg and (fd.disagg_type or None) == (dtype or None)
        stored = fd.disagg_data
        if stored not in (None, {}, []):
            return False
        return (fd.value if fd.value not in ('',) else None) == (None if value is None else str(value))

    def put(self, aes, item, value=None, disagg=None, dtype=None, when=None):
        """Write one answer. An answer that is already what MOMO has is left alone, so a refresh does not touch the
        row (``FormData.submitted_at`` has ``onupdate=utcnow`` and would otherwise move on every run)."""
        fd = FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=item.id).first()
        if fd is not None and self.same_answer(fd, value, disagg, dtype):
            self.stats['values_unchanged'] += 1
            return
        if fd is None:
            fd = FormData(assignment_entity_status_id=aes.id, form_item_id=item.id, created_by_user_id=self.uid)
            db.session.add(fd)
        if disagg is not None:
            fd.value = None
            fd.numeric_value = None
            fd.disagg_data = disagg
            fd.disagg_type = dtype
            fd.data_not_available = False
            fd.not_applicable = False
        else:
            fd.set_simple_value(value)
        # Set explicitly, so the column's onupdate does not pick "now" for an answer MOMO dates.
        fd.submitted_at = when or utcnow()
        self._touched = True
        self.stats['values'] += 1

    def get_assignment(
        self,
        key: str,
        suffix: str,
        due: Optional[dt.datetime],
        proj: SimpleNamespace,
        *,
        period_start=None,
        period_end=None,
    ):
        """AES on a per-project cycle assignment (period = ``<ref> · Y1Q2`` / Final).

        Profile key is no longer written as an assignment; project identity lives in core ``project``.
        """
        if key == 'profile':
            raise TemplateProblem('NSD project profiles are stored in the core project registry, not as assignments')
        slot = FINAL_SLOT if key in ('CBF final report', nl.FINAL) or suffix == layout.FINAL_PERIOD else suffix
        tpl_id = self.lk.templates[key]['tpl'].id
        from app.services.projects.service import cycle_period_name

        period = cycle_period_name(proj.project.reference, slot)
        existed_af = AssignedForm.query.filter_by(template_id=tpl_id, period_name=period).first()
        existed_aes = None
        if existed_af is not None:
            existed_aes = AssignmentEntityStatus.query.filter_by(
                assigned_form_id=existed_af.id, entity_type=ENTITY_TYPE, entity_id=proj.project.id
            ).first()
        was_active = bool(existed_af.is_active) if existed_af is not None else None
        aes = nsd_schedule.ensure_project_aes(
            proj.project,
            slot,
            due=due,
            active=proj.active,
            template_id=tpl_id,
            period_start=period_start,
            period_end=period_end,
            ownership=self.ownership,
        )
        # An admin's "reopen after close" stays, unless this import is what closes the cycle (or creates it closed).
        af_now = db.session.get(AssignedForm, aes.assigned_form_id)
        if af_now is not None and not af_now.is_active and was_active in (None, True) and aes.reopened_after_close:
            aes.reopened_after_close = False
        if existed_af is None:
            self.stats['assignments_created'] += 1
        if existed_aes is None:
            self.stats['entities_created'] += 1
        return aes

    def has_history(self, aes, key: str) -> bool:
        """Answers beyond what the importer prefills (project information, planned budget and structure)."""
        prefilled = {self.lk.item(key, label).id for label in PREFILLED.get(key, ())}
        q = db.session.query(FormData.id).filter(FormData.assignment_entity_status_id == aes.id)
        if prefilled:
            q = q.filter(FormData.form_item_id.notin_(prefilled))
        if q.first() is not None or \
                db.session.query(RepeatGroupInstance.id).filter_by(assignment_entity_status_id=aes.id).first() is not None:
            return True
        if key == 'CBF quarter':  # the Spending table is prefilled with the expected amount; an actual amount is history
            fd = FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=self.lk.item(key, 'Spending').id).first()
            return bool(fd and (fd.disagg_data or {}).get('Amount (CHF)_Actual amount spent to date (CHF)'))
        if key in NSIA_KINDS:
            fd = FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=self.lk.item(key, nl.SPENDING).id).first()
            return bool(fd and (fd.disagg_data or {}).get(nl.spending_cells(key)[1]))
        return False

    def finish_aes(self, aes, status: str, when: Optional[dt.datetime]):
        """Recount completion and set the MOMO status, only when something changed (no new timestamps otherwise)."""
        new = AssignmentEntityStatusValue.submitted if status == 'Submitted' else AssignmentEntityStatusValue.in_progress
        current = getattr(aes.status, 'value', aes.status)
        if not self._touched and current == new.value:
            return
        db.session.flush()
        AssignmentCompletionService.refresh_and_persist(aes.id)
        if current != new.value:
            apply_entity_status_change(aes, new, self.uid, now=when or utcnow())

    def repeat_rows(self, aes, key: str, section_name: str, rows: List[dict], fields: Dict[str, str]):
        """Replace the instances of one repeat section; fields maps item label -> key in the row dict."""
        sec = self.lk.section(key, section_name)
        for inst in RepeatGroupInstance.query.filter_by(assignment_entity_status_id=aes.id, section_id=sec.id).all():
            RepeatGroupData.query.filter_by(repeat_instance_id=inst.id).delete()
            db.session.delete(inst)
        db.session.flush()
        n = 0
        for row in rows:
            if not isinstance(row, dict) or not any(str(row.get(k) or '').strip() for k in fields.values()):
                continue
            n += 1
            inst = RepeatGroupInstance(assignment_entity_status_id=aes.id, section_id=sec.id, instance_number=n,
                                       created_by_user_id=self.uid, is_hidden=False)
            db.session.add(inst)
            db.session.flush()
            for label, k in fields.items():
                v = str(row.get(k) or '').strip()
                if not v:
                    continue
                item = self.lk.item(key, label, section_name)
                d = RepeatGroupData(repeat_instance_id=inst.id, form_item_id=item.id, created_by_user_id=self.uid,
                                    created_at=utcnow())
                d.set_simple_value(v)
                db.session.add(d)

    # -- one project
    def import_project(self, p: dict):
        ref = p['reference']
        ns_id = self.lk.match_ns(p['ns_name'], p['country_iso3'])
        country_id = self.lk.ns_country.get(ns_id) if ns_id else None
        if country_id is None:
            self.stats['skipped_no_national_society'] += 1
            self.note(f'{ref}: National Society "{p["ns_name"]}" not found, project skipped')
            return
        frame = logframe_structure(self.logframes.get(ref, []))
        before = Project.query.filter_by(reference=ref).first()
        existed = before is not None
        previous_contacts = {restrictions.email_key(e) for e in ((before.focal_email, before.manager_email) if before else ())
                             if e and e.strip()}
        project = nsd_schedule.upsert_project_from_import(p, country_id, logframe=frame or None)
        self.stats['projects_updated' if existed else 'projects_created'] += 1
        self.stats['profiles'] += 1

        proj = SimpleNamespace(
            reference=ref,
            country_id=country_id,
            active=(p['status'] or 'Open').strip().capitalize() in ('Open', 'Active'),
            p=p,
            project=project,
        )

        self._ensure_contacts(p, project, previous_contacts)

        for s in self.sched.get(ref, []):
            self.write_schedule_row(proj, s)
        if ref in self.final and not any(s['report_type'] == 'CBF final report' for s in self.sched.get(ref, [])):
            self.write_schedule_row(proj, {'report_type': 'CBF final report', 'period': layout.FINAL_PERIOD, 'deadline': ''})

    def _ensure_contacts(self, p: dict, project: Project, previous_contacts=frozenset()) -> None:
        """Give the project's MOMO contacts access to this project's reports.

        A contact gets (or keeps) an account, the NSD Access Group of their role and access to this one project
        (``UserEntityPermission('project', id)``), not to the whole country. Deactivated accounts are not reactivated
        and get nothing; they are listed in the change log. When MOMO names a different contact than last time, the
        previous contact's access to this project is removed (other access they have is not touched).
        """
        groups = getattr(self.lk, 'access_groups', None) or {}
        editor = getattr(self.lk, 'editor_role', None)
        pm_role = getattr(self.lk, 'pm_overview_role', None)
        ref = p['reference']

        contacts = (
            ('ns_focal_email', 'ns_focal_name', 'focal', False),
            ('ifrc_pm_email', 'ifrc_pm_name', 'pm', True),
        )
        current = set()
        for email_field, name_field, group_key, is_pm in contacts:
            email = (p.get(email_field) or '').strip()
            if not email or '@' not in email:
                continue
            current.add(restrictions.email_key(email))
            group = groups.get(group_key)
            if group is None:
                raise RuntimeError('NSD Access Groups are not ready; no access was granted')
            also = [r for r in (editor, pm_role if is_pm else None) if r is not None]
            try:
                user, outcome = restrictions.ensure_contact_user(
                    email=email,
                    name=(p.get(name_field) or '').strip(),
                    group=group,
                    also_roles=also,
                )
            except ValueError:
                continue
            if outcome == restrictions.CONTACT_INACTIVE:
                self.inactive_contacts[restrictions.email_key(email)].append(ref)
                self.stats['contacts_inactive'] += 1
                continue
            if outcome == restrictions.CONTACT_AMBIGUOUS or user is None:
                self.ambiguous_contacts[restrictions.email_key(email)].append(ref)
                self.stats['contacts_ambiguous'] += 1
                continue
            if getattr(user.add_entity_permission(ENTITY, project.id), 'id', 0) is None:  # new, not yet flushed
                self.stats['access_grants'] += 1
            self.lk.user_ids[restrictions.email_key(email)] = user.id
            if outcome == restrictions.CONTACT_CREATED:
                self.stats['users_created'] += 1
            self.stats['group_memberships'] += 1

        for old in sorted(previous_contacts - current):
            for user in restrictions.users_with_email(old):
                if user.remove_entity_permission(ENTITY, project.id):
                    self.revoked.append(f'{old} on {ref}')
                    self.stats['access_revoked'] += 1

    @staticmethod
    def _date(v: str) -> str:
        return dt.date.fromisoformat(v).strftime('%d/%m/%Y') if v else ''

    @staticmethod
    def _money(v) -> str:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return ''
        return f'{f:,.0f}' if f.is_integer() else f'{f:,.2f}'

    @staticmethod
    def _person(name: str, email: str) -> str:
        return f'{name} ({email})' if name and email else (name or email or '')

    def _expected(self, p: dict) -> str:
        return p['expected_spending_chf'] or p['amount_granted_chf'] or ''

    def prefill(self, aes, key: str, p: dict, period: str = ''):
        """Project information in a report is a locked copy of the project record, refreshed on every import."""
        L = self.lk.item
        values = [('National Society', p['ns_name']), ('Title', p['title']), ('Reference', p['reference']),
                  ('Funding Modality', p['funding_modality']), ('Categories/Thematics', p['categories']),
                  ('Start Date', self._date(p['start_date'])), ('End Date', self._date(p['end_date'])),
                  ('Amount Granted (in CHF)', self._money(p['amount_granted_chf'])),
                  ('NS Focal Person', self._person(p['ns_focal_name'], p['ns_focal_email'])),
                  ('IFRC Project Manager', self._person(p['ifrc_pm_name'], p['ifrc_pm_email']))]
        if key in NSIA_KINDS:
            values += [(nl.LEVEL, p['implementation_level']), (nl.SUB_THEMATIC, p['sub_thematic']),
                       (nl.CURRENT_YEAR, self._current_year(p, period)),
                       (nl.ICRC_LIAISON, self._person(p['icrc_liaison_name'], p['icrc_liaison_email']))]
        for label, v in values:
            if v:
                self.put(aes, L(key, label), value=v)
        if key in (nl.SEMI, nl.ANNUAL, nl.FINAL) or key == 'CBF final report':
            if key == 'CBF final report' and p['planned_overview']:
                self.put(aes, L(key, 'Overview of the initiative as planned'), value=p['planned_overview'])
            frame_item = L(key, nl.LOGFRAME if key in NSIA_KINDS else 'Outcomes and outputs')
            frame = logframe_structure(self.logframes.get(p['reference'], []))
            if frame and not FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=frame_item.id).first():
                self.put(aes, frame_item, disagg=frame, dtype='plugin')
        elif key not in NSIA_KINDS:
            self._expected_cell(aes, key, self._expected(p), None)

    @staticmethod
    def _current_year(p: dict, period: str) -> str:
        parsed = parse_quarter_slot(period)
        years = str(p.get('max_annual_year') or total_years(p.get('start_date'), p.get('end_date')) or '').strip()
        total = f' out of {years} total years' if years else ''
        if parsed:
            return f'Year {parsed[0]}{total}'
        return f'Year {years}{total}' if years else ''

    def _expected_cell(self, aes, key: str, expected, actual: Optional[str], when=None):
        """Spending table: set the expected cell (and the actual one when given) without touching other cells."""
        nsia = key in NSIA_KINDS
        item = self.lk.item(key, nl.SPENDING if nsia else 'Spending')
        expected_cell, actual_cell = (nl.spending_cells(key) if nsia else
                                      ('Amount (CHF)_Expected spending (CHF)', 'Amount (CHF)_Actual amount spent to date (CHF)'))
        fd = FormData.query.filter_by(assignment_entity_status_id=aes.id, form_item_id=item.id).first()
        cells = dict((fd.disagg_data or {}) if fd else {})
        if expected:
            cells[expected_cell] = expected
        if actual:
            cells[actual_cell] = actual
        if cells:
            self.put(aes, item, disagg=cells, dtype='matrix', when=when)

    def write_schedule_row(self, proj: SimpleNamespace, s: dict):
        rtype, period = s['report_type'], s['period']
        key = rtype
        if key not in self.lk.templates:
            return
        due = dt.datetime.fromisoformat(s['deadline']) if s.get('deadline') else None
        suffix = layout.FINAL_PERIOD if rtype in ('CBF final report', nl.FINAL) else period
        aes = self.get_assignment(
            key,
            suffix,
            due,
            proj,
            period_start=s.get('period_start'),
            period_end=s.get('period_end'),
        )
        self.stats['schedule_rows'] += 1
        status = getattr(aes.status, 'value', aes.status)
        if status in HANDED_IN:
            # Handed in (submitted, sent for review or approved): the report is left exactly as it is.
            self.stats['reports_skipped_handed_in'] += 1
            return
        self._touched = False
        self.prefill(aes, key, proj.p, suffix)
        if rtype in NSIA_KINDS:
            row = (self.nsia.get((proj.reference, rtype, period))
                   or self.nsia.get((proj.reference, rtype, layout.FINAL_PERIOD)))
            if row:
                self.write_nsia(aes, proj, rtype, row)
            else:
                self.finish_prefilled(aes)
        elif rtype == 'CBF quarter':
            row = self.quarterly.get(proj.reference, {}).get(period)
            if row:
                self.write_quarterly(aes, proj, row)
            else:
                self.finish_prefilled(aes)
        elif proj.reference in self.final:
            self.write_final(aes, proj, self.final[proj.reference])
        else:
            self.finish_prefilled(aes)

    def finish_prefilled(self, aes):
        """A report with only the prefilled information keeps its status; completion is recounted only on change."""
        if not self._touched:
            return
        db.session.flush()
        AssignmentCompletionService.refresh_and_persist(aes.id)

    def _guard(self, aes, key: str) -> bool:
        if self.has_history(aes, key) and not self.overwrite:
            self.stats['reports_skipped_existing'] += 1
            return False
        return True

    def write_quarterly(self, aes, proj: SimpleNamespace, r: dict):
        key = 'CBF quarter'
        if not self._guard(aes, key):
            return
        L = self.lk.item
        when = dt.datetime.fromisoformat(r['review_date']) if r['review_date'] else None
        for label, v in (('Author(s)', r['review_author']), ('Date', r['review_date']),
                         ('Overall implementation assessment', r['overall_assessment']),
                         ("Activities' implementation according to the plan", r['activities_status']),
                         ('OPTIONAL extra KPI (if helpful)', r['extra_kpi']), ('OPTIONAL Comments', r['implementation_comments'])):
            if v:
                self.put(aes, L(key, label), value=v, when=when)
        self._expected_cell(aes, key, self._expected(proj.p), r['actual_spending_chf'] or None, when)
        for label, rows, cols in (
            ('Last quarter action points', r['last_action_points'],
             (('Action Points', 'action'), ('Follow up/comments', 'follow_up'))),
            ('Next quarter action points', r['next_action_points'],
             (('Action Points', 'action'), ('By whom (Names)', 'by_whom'), ('By when', 'by_when'))),
        ):
            data = [{col: x.get(k) or '' for col, k in cols} for x in (rows or [])
                    if isinstance(x, dict) and any(str(x.get(k) or '').strip() for _, k in cols)]
            if data:
                self.put(aes, L(key, label), disagg=matrix_rows(data), dtype='matrix', when=when)
        self.finish_aes(aes, r['status'], when)
        self.stats['quarterly_reports'] += 1

    def write_final(self, aes, proj: SimpleNamespace, r: dict):
        key = 'CBF final report'
        if not self._guard(aes, key):
            return
        L = self.lk.item
        when = dt.datetime.fromisoformat(r['review_date']) if r['review_date'] else None
        simple = (('Author(s)', r['review_author']), ('Date', r['review_date']),
                  ('Overview of achieved results', r['achieved_results']),
                  (fl.PLAN_CHANGES, r['major_changes']),
                  (fl.OVERALL, r['overall_assessment']),
                  (fl.ACTIVITIES, r['activities_assessment']),
                  ('To the National Society development', r['ns_development']),
                  ('To the National Society humanitarian impacts and resilience of communities', r['humanitarian_impacts']),
                  (fl.UNEXPECTED, r['unexpected_outcomes']),
                  (fl.LESSONS, r['lessons_learned']),
                  (fl.DIFFERENTLY, r['advice']),
                  (fl.TIPS, r['tips_tools']),
                  (fl.ADDITIONAL, r['additional_information']))
        for label, v in simple:
            if v:
                self.put(aes, L(key, label), value=v, when=when)
        if r['collab_gov']:
            self.put(aes, L(key, 'Home government'), value=r['collab_gov'].lower(), when=when)
        if isinstance(r['collab_rcrc'], list) and r['collab_rcrc']:
            self.put(aes, L(key, 'RCRC partners'), value=json.dumps([str(x) for x in r['collab_rcrc']]), when=when)
        if isinstance(r['collab_other'], list) and r['collab_other']:
            self.put(aes, L(key, fl.OTHER_PARTNERS), disagg=matrix_rows([{'Partner name': str(x)} for x in r['collab_other']]),
                     dtype='matrix', when=when)
        if isinstance(r['new_partnerships'], list) and r['new_partnerships']:
            rows = [{'Type of partner': x.get('type'), 'Who': x.get('who'), 'Purpose': x.get('purpose')}
                    for x in r['new_partnerships'] if isinstance(x, dict)]
            self.put(aes, L(key, fl.NEW_PARTNERSHIPS), disagg=matrix_rows(rows),
                     dtype='matrix', when=when)
        if isinstance(r['logframe_json'], list) and r['logframe_json']:
            self.put(aes, L(key, 'Outcomes and outputs'), disagg=r['logframe_json'], dtype='plugin', when=when)
        self.finish_aes(aes, r['status'], when)
        self.stats['final_reports'] += 1


    # -- NSIA reports
    def write_nsia(self, aes, proj: SimpleNamespace, key: str, r: dict):
        """One NSIA report (quarterly, half-year, annual or final): answers, spending table, outcomes and outputs."""
        if not self._guard(aes, key):
            return
        L = self.lk.item
        when = dt.datetime.fromisoformat(r['review_date']) if r['review_date'] else None
        if key == nl.QUARTER:
            simple = [('Author(s)', r['review_author']), ('Date', r['review_date']),
                      ('Overall implementation assessment', r['overall_assessment']),
                      (nl.ACTIVITIES, r['activities_status']),
                      ('OPTIONAL extra KPI (if helpful)', r['extra_kpi']), ('OPTIONAL Comments', r['implementation_comments'])]
        elif key == nl.FINAL:
            simple = [('Author(s)', r['review_author']), ('Date', r['review_date']),
                      (nl.FINAL_OVERALL, r['overall_assessment']), (nl.ACTIVITIES, r['activities_status']),
                      (nl.NS_DEVELOPMENT, r['ns_development']), (nl.HUMANITARIAN, r['humanitarian_impacts']),
                      (nl.UNEXPECTED, r['unexpected_outcomes']), (nl.SUSTAINABILITY, r['sustainability']),
                      (nl.INEQUALITIES, r['social_inequalities']), (nl.LESSONS, r['lessons_learned']),
                      (nl.GOOD_PRACTICES, r['good_practices']), (nl.ADDITIONAL, r['additional_key_info'])]
        else:
            simple = [('Author(s)', r['review_author']), ('Date', r['review_date']),
                      (nl.OVERALL, r['overall_assessment']), (nl.ACTIVITIES, r['activities_status']),
                      (nl.ACTION_NEEDED, r['action_needed']), (nl.NS_DEVELOPMENT, r['ns_development']),
                      (nl.HUMANITARIAN, r['humanitarian_impacts']), (nl.ADDITIONAL, r['additional_key_info'])]
        for label, v in simple:
            if v:
                self.put(aes, L(key, label), value=v, when=when)
        if r['annual_approved_budget_chf']:
            self.put(aes, L(key, nl.ANNUAL_BUDGET), value=self._money(r['annual_approved_budget_chf']), when=when)
        self._expected_cell(aes, key, r['expected_spending_chf'] or None, r['actual_spending_chf'] or None, when)
        if key == nl.QUARTER:
            self._action_points(aes, key, r, when)
        if key == nl.FINAL:
            self._collaboration(aes, key, r, when)
        if key != nl.QUARTER and isinstance(r['logframe_json'], list) and r['logframe_json']:
            self.put(aes, L(key, nl.LOGFRAME), disagg=r['logframe_json'], dtype='plugin', when=when)
        self.finish_aes(aes, r['status'], when)
        self.stats['nsia_reports'] += 1

    def _action_points(self, aes, key: str, r: dict, when):
        L = self.lk.item
        for label, rows, cols in (
            ('Last quarter action points', r['last_action_points'],
             (('Action Points', 'action'), ('Follow up/comments', 'follow_up'))),
            ('Next quarter action points', r['next_action_points'],
             (('Action Points', 'action'), ('By whom (Names)', 'by_whom'), ('By when', 'by_when'))),
        ):
            data = [{col: x.get(k) or '' for col, k in cols} for x in (rows or [])
                    if isinstance(x, dict) and any(str(x.get(k) or '').strip() for _, k in cols)]
            if data:
                self.put(aes, L(key, label), disagg=matrix_rows(data), dtype='matrix', when=when)

    def _collaboration(self, aes, key: str, r: dict, when):
        L = self.lk.item
        if r['collab_gov']:
            self.put(aes, L(key, nl.HOME_GOVERNMENT), value=r['collab_gov'].lower(), when=when)
        if isinstance(r['collab_rcrc'], list) and r['collab_rcrc']:
            self.put(aes, L(key, nl.RCRC_PARTNERS), value=json.dumps([str(x) for x in r['collab_rcrc']]), when=when)
        if isinstance(r['collab_other'], list) and r['collab_other']:
            self.put(aes, L(key, fl.OTHER_PARTNERS), disagg=matrix_rows([{'Partner name': str(x)} for x in r['collab_other']]),
                     dtype='matrix', when=when)
        if isinstance(r['new_partnerships'], list) and r['new_partnerships']:
            rows = [{'Type of partner': x.get('type'), 'Who': x.get('who'), 'Purpose': x.get('purpose')}
                    for x in r['new_partnerships'] if isinstance(x, dict)]
            self.put(aes, L(key, fl.NEW_PARTNERSHIPS), disagg=matrix_rows(rows), dtype='matrix', when=when)


def run(book: Book, user_id: int, overwrite_reports: bool, progress, cancelled) -> dict:
    """Write everything. Returns {'stats', 'messages', 'failed', 'cancelled'} (and 'busy' when the lock is taken).

    Runs under the NSD import lock, so an upload, the daily refresh and ``flask nsd-refresh`` never overlap.
    """
    projects = book.rows['Projects']
    try:
        with import_lock.single_import():
            return _run_locked(book, user_id, overwrite_reports, progress, cancelled)
    except import_lock.ImportBusy:
        return {'stats': {}, 'messages': ['Another NSD import or refresh is running; try again later.'],
                'failed': len(projects), 'cancelled': False, 'busy': True}


def _run_locked(book: Book, user_id: int, overwrite_reports: bool, progress, cancelled) -> dict:
    projects = book.rows['Projects']
    missing = nsd_schedule.missing_templates()
    if missing:
        return {'stats': {}, 'messages': ['NSD report templates are not published: ' + ', '.join(missing) + '. '
                                          + ENSURE_TEMPLATES_HINT], 'failed': len(projects), 'cancelled': False}
    r = Run(book, user_id, overwrite_reports, progress, cancelled)
    if r.lk.problems:
        return {'stats': {}, 'messages': r.lk.problems, 'failed': len(projects), 'cancelled': False}
    try:
        r.team_changes = restrictions.sync_nsd_team()
    except Exception as exc:
        db.session.rollback()
        r.note(f'NSD Team group could not be synced with the NSD admins: {type(exc).__name__}: {str(exc)[:200]}')
    failed = 0
    for i, p in enumerate(projects, 1):
        if cancelled():
            return r.result(failed, cancelled=True)
        try:
            r.import_project(p)
            r.ownership.stage()
            db.session.commit()
            r.ownership.committed()
        except TemplateProblem as exc:
            db.session.rollback()
            r.ownership.rolled_back()
            return {'stats': dict(r.stats), 'messages': [str(exc)], 'failed': len(projects), 'cancelled': False}
        except Exception as exc:  # one project must not stop the others
            db.session.rollback()
            r.ownership.rolled_back()
            failed += 1
            r.note(f'{p["reference"]}: {type(exc).__name__}: {str(exc)[:200]}')
        progress(i, len(projects), p['reference'])
    r.flag_missing_projects()
    return r.result(failed)
