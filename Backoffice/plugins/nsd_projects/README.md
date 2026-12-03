# NSD Projects (`nsd_projects`)

CBF and NSIA monitoring of National Society Development funded projects inside the Databank,
on top of **core project reporting** (`app.models.projects.Project`, `entity_type=project`).

## Split of responsibilities

| Layer | Owns |
|---|---|
| **Core** | `project` table, one project row on Admin → Assignments, shared `ProjectAssignment` settings copied onto per-project cycles (`AssignedForm.scope=project_cycle`), EntityService / access via the project (or its country) |
| **This plugin** | CBF templates & field types, relative slots `Y1Q1`…`Final`, master Excel import, MOMO-style overview / PM / API |

## Admin UI

**Plugin settings (standard):** Admin → Plugins → NSD Projects → Settings  
(`/admin/plugins/nsd_projects/settings`) — Overview (status + tool links) and **Master import** tab.  
Legacy `/admin/nsd-import/` redirects to `?tab=import`.  
Legacy `/admin/nsd-projects/` and `/nsd-funds/pm-overview` redirect to **Admin → Assignments** filtered to projects (`/admin/assignments?type=project`). PM pages are that list filtered to the manager email. `/admin/projects/` redirects to the same list.

**Monitoring tab:** Admin → Assignments → a programme (for example `/admin/assignments/projects/portfolio/NSD#monitoring`) is the portfolio dashboard for
reporting and progress: KPI tiles, report pipeline, deadlines by month, regional view, implementation assessment,
spending pace and follow-up worklists (overdue, due soon, needs attention, ending soon, manager workload, data gaps) with
CSV export. It is core (`app/services/projects/monitoring.py`) and works from report statuses and due dates alone; this
plugin supplies the overall/activities assessment and spending to date of the quarterly and final reports through the
`BasePlugin.get_project_report_answers` hook (`badges.project_report_answers`).

**Core project reporting (manual):**

1. **Admin → Assignments → New project** — create a project (reference, country, dates, contacts, …).
2. Open the project row. **Settings** (PDF, Excel, review, access groups, data owner) is saved once and copied onto every report. **Reports** adds `Y1Qn` or `Final`. Each report keeps its own dates and open or closed state. Plugin audiences stay: Final includes focal points and project managers; quarterly reports include project managers. Admin-chosen groups are added on top.
3. Focal points and project managers with access to the **project** (and the right assignment roles / NSD Access Groups) open those submissions. The entry form reads the flags on the report, which match the project settings.

**CBF master import** (automates projects + scheduled cycles):
Settings → Master import. Needs **Admin: NSD funds** (or System Manager).
The tab uses the standard Excel dropzone. Uploaded workbooks stay on disk (name, size, upload time), and each run records a last-import line plus a change log.
The import needs the published NSD templates (`NSD Quarterly report - CBF`, `NSD Final report - CBF` and the NSIA ones). It never builds or changes templates; when one is missing it stops and says to run `flask nsd-ensure-templates`.
Inactive National Societies are matched (not skipped). Contact emails are matched on `lower(trim(email))`. A missing contact gets a new account; every contact is put in the Access Group **NSD Focal Points** (`ns_focal_email`, the reports the focal point fills) or **NSD PMs** (`ifrc_pm_email`, all reports), gets Assignment Editor/Submitter and access to **that project** (`UserEntityPermission('project', id)`), not to the whole country. A deactivated account is never reactivated and gets nothing; it is listed at the top of the change log. When MOMO names a new contact, the previous contact's access to that project is removed. Two active accounts with the same email get nothing and are listed.

Only one NSD import runs at a time: the upload, the daily refresh and `flask nsd-refresh` share a PostgreSQL advisory lock (`importer/lock.py`, id 915100201, override with `NSD_IMPORT_LOCK_ID`) across workers and App Service instances. A run that finds it taken is skipped.

### What an import writes, and what it leaves alone

* **Handed-in reports** (submitted, sent for review, approved) are skipped entirely, also with "overwrite".
* An answer that already has MOMO's value is not written again, so its `submitted_at` and the report's status time stay.
  Reports that already have answers beyond the prefilled project information are left as they are unless "overwrite"
  (`NSD_REFRESH_OVERWRITE_REPORTS` for the refresh) is set.
* **Projects missing from the workbook** are listed in the change log ("not in this MOMO workbook") and never deleted.

### Who owns which field

| Field | Owner |
|---|---|
| Project record (title, dates, amounts, contacts, status, logframe plan) | MOMO: every import writes it |
| Prefilled project information in a report that is not handed in | MOMO |
| Report due date, report active flag, NSD Access Groups on a report | MOMO **until an admin changes it in the Databank** |
| Other report settings (PDF, Excel, review, data owner, other Access Groups), close / reopen | Databank (core project settings) |
| Answers | whoever fills the report; MOMO only fills empty reports (or with "overwrite") |

For the three shared fields the import remembers the value it last took from MOMO (`plugin_data` row
`nsd_projects.momo_import`, written in the same transaction as the project). On the next run it writes MOMO's value only
when the Databank still has that remembered value. If an admin changed it, the admin's value stays and the change log
says so ("Kept … Databank change(s)"). To hand a field back to MOMO, set it to MOMO's value. Data imported before this
tracking existed follows MOMO once and is tracked from then on. `flask nsd-sync-audience` sets the NSD groups on every
report on purpose and records them as MOMO's.

### NSD Team and NSD admins

The **NSD Team** Access Group holds exactly the holders of the role **Admin: NSD funds**: added and removed at every
import and refresh, and with `flask nsd-sync-team`. Core has no hook on role changes, so between runs the two can differ
for up to a day.

## Daily refresh from MOMO

The refresh imports the master workbook MOMO's export builds, with the normal master import (rules above). It shows in
the import history as "Scheduled refresh" or "flask nsd-refresh".

* **Scheduled job** (`NSD_REFRESH_ENABLED=true`): a core cron job once a day at `NSD_REFRESH_HOUR_UTC:NSD_REFRESH_MINUTE_UTC`
  (like the Emergency Operations GO sync). It only imports the workbook; it never runs the refresh command. In
  development the scheduler itself is off unless `SCHEDULER_ENABLED=true`.
* **`flask nsd-refresh`**: runs `NSD_REFRESH_COMMAND` first (`--skip-command` to leave it out), then the same import.
  Use it from cron or a WebJob, and wherever `SCHEDULER_DISABLE_ALL_WORKERS=true`. If the command fails the import is
  skipped. Exit code 1 when it failed, 2 when some projects failed.

| Setting | Default | |
|---|---|---|
| `NSD_REFRESH_ENABLED` | false | turn the scheduled job on |
| `NSD_REFRESH_HOUR_UTC` / `NSD_REFRESH_MINUTE_UTC` | 4 / 40 | time of the daily run (UTC) |
| `NSD_REFRESH_WORKBOOK` | none | the workbook to import (required) |
| `NSD_REFRESH_USER_EMAIL` | none | active service account the import is recorded under (required; there is no fallback) |
| `NSD_REFRESH_COMMAND` | none | `flask nsd-refresh` only: shell command run first, e.g. `refresh_and_build.py <workbook>` (starts MOMO's SQL Server, refreshes the Postgres copy of MOMO, builds the workbook) |
| `NSD_REFRESH_TIMEOUT_SECONDS` | 1800 | limit for the command |
| `NSD_REFRESH_MAX_AGE_HOURS` | 36 | warn in the change log when the workbook is older (0 = no check) |
| `NSD_REFRESH_OVERWRITE_REPORTS` | false | true replaces answers in reports that are not handed in |

## Templates

`flask nsd-ensure-templates` creates the NSD report templates that do not exist (first version published, PDF export
on, so new reports get PDF through the core template default) and brings existing ones up to the NSD structure:

* a published version no report uses yet is updated in place;
* a published version reports use only gets setting changes (hints, placeholders, table style, order); structural
  changes are refused and listed. Create a draft in the Form Builder, run `flask nsd-ensure-templates --draft`, review
  the draft and deploy it there (deploy moves the answers);
* an item that holds answers is never renamed, archived or retyped; a draft is never published;
* `--dry-run` shows the changes without writing them; `--enable-pdf` turns PDF export on where it is off.

## CLI

| Command | |
|---|---|
| `flask nsd-refresh [--skip-command]` | refresh command, then import (cron) |
| `flask nsd-ensure-templates [--dry-run] [--draft] [--enable-pdf]` | create / update the NSD templates safely |
| `flask nsd-sync-team [--dry-run]` | NSD Team = holders of Admin: NSD funds |
| `flask nsd-revoke-country-grants [--apply]` | list (default) or remove the country grants old imports gave to MOMO contacts; removes only when the person has no other roles and never worked in a non-project report, after giving access to their NSD projects |
| `flask nsd-sync-audience` | NSD Access Groups on every NSD report (overrides admin changes on purpose) |
| `flask nsd-migrate-projects`, `nsd-migrate-slots`, `nsd-clean-empty-outcomes`, `nsd-convert-action-points`, `nsd-convert-partner-lists` | one-off data migrations (`--dry-run`) |

## Assignment model

Each project report is its own `AssignedForm`:

- `scope = project_cycle`
- `project_id` → the core project
- `period_name = "<reference> · Y1Q2"` (unique with template)
- Exactly one AES (`entity_type=project`)

These rows are filtered out of campaign lists, Gantt and campaign counts. The Assignments page shows one row per project. Settings live on `ProjectAssignment` and are copied onto the reports when an admin saves, and onto a report when it is first created. A later import does not overwrite a report that already exists. Close, reopen and dates stay on the report.

## Install / migrate

1. Run migrations (`add_assigned_form_scope_project` adds `scope` + `project_id`).
2. Enable the **Projects** entity group in System Settings if it is not already on.
3. Legacy profile → project: `flask nsd-migrate-projects`
4. Shared slots → per-project cycles: `flask nsd-migrate-slots` (also runs as part of `nsd-migrate-projects`)
5. Templates: `flask nsd-ensure-templates`.
6. Ongoing CBF updates: Settings → Master import, or the daily refresh.
7. Once, after upgrading from country access: `flask nsd-revoke-country-grants` (list), then `--apply`.

## NSIA reports

NSIA projects (`fund = NSIA`) have four report kinds, each with its own published template (`NSD Quarterly report - NSIA`,
`NSD Semi-annual report - NSIA`, `NSD Annual report - NSIA`, `NSD Final report - NSIA`), built by `ensure_templates.py` /
`ensure_nsia.py` in MOMO's wording (`nsia_labels.py`). Slots (`constants.nsia_key_for_slot`): quarterly in Q1 and Q3 of
each project year, half-year in Q2, annual in Q4, and `Final`.

| Report | Filled by |
|---|---|
| Quarterly | IFRC project manager |
| Half-year, annual, final | NS focal point together with the project manager |

* **Import:** the master workbook has an `NSIAReports` sheet (one row per report, see Settings → Master import for the
  columns) next to `Projects`, `Logframe` and `Schedule` (report types `NSIA quarter`, `NSIA half`, `NSIA year`,
  `NSIA final report`). The Projects sheet has extra NSIA columns (level of implementation, sub-thematic, number of years,
  ICRC liaison).
* **Outcomes and outputs:** the `nsd_logframe` field has `level: output` (half-year report: outputs carry their own actual
  amount) and `outcome_comment_hint` (annual and final).
* **Tracking table:** the read-only `nsd_tracking` field (end of the half-year, annual and final report) and the project
  page show baseline, target and the values reported per project year; data from `/nsd-funds/tracking/<reference>`.
* **KPIs and project page:** read by label like CBF (`overview/data.py` `KIND_LABELS`); the spending rate of an NSIA report is
  its actual amount divided by its own expected amount.
