# NSD Projects (`nsd_projects`)

CBF and NSIA monitoring of National Society Development funded projects inside the Databank,
on top of **core project reporting** (`app.models.projects.Project`, `entity_type=project`).

## Split of responsibilities

| Layer | Owns |
|---|---|
| **Core** | `project` table, one project row on Admin → Assignments, shared `ProjectAssignment` settings copied onto per-project cycles (`AssignedForm.scope=project_cycle`), EntityService / access via country |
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
3. Focal points with **country** access (and the right assignment roles / NSD Access Groups) open those submissions. The entry form reads the flags on the report, which match the project settings.

**CBF master import** (automates projects + scheduled cycles):  
Settings → Master import. Needs **Admin: NSD funds** (or System Manager).  
The tab uses the standard Excel dropzone. Uploaded workbooks stay on disk (name, size, upload time), and each run records a last-import line plus a change log.  
Missing published templates (`NSD Quarterly report - CBF`, `NSD Final report - CBF`) are auto-created on first import/check.  
Inactive National Societies are matched (not skipped). Missing contact emails create users and add them to Access Groups **NSD Focal Points** (`ns_focal_email`, Final reports only) and **NSD PMs** (`ifrc_pm_email`, all report slots), with country access and Assignment Editor/Submitter.

## Refresh from MOMO on start-up

Like MOMO's own start-up refresh, the plugin can bring the projects up to date when the application starts, then
once a day: it runs a command that rebuilds the master workbook from MOMO, then imports that workbook with the normal
master import (reports that already have answers are left as they are). If the command fails, the import is skipped.
The run shows in the import history as "Scheduled refresh".

It is a core scheduled job, so it runs in one worker only and never in tests or migrations. In development the
scheduler itself is off unless `SCHEDULER_ENABLED=true`. A run within `NSD_REFRESH_MIN_INTERVAL_MINUTES` of the
previous one is skipped, so code reloads and restarts do not repeat it.

| Setting | Default | |
|---|---|---|
| `NSD_REFRESH_ENABLED` | false | turn it on |
| `NSD_REFRESH_COMMAND` | none | shell command run first, e.g. the laptop script `refresh_and_build.py <workbook>` (starts MOMO's SQL Server, refreshes the Postgres copy of MOMO, builds the workbook) |
| `NSD_REFRESH_WORKBOOK` | none | the workbook to import |
| `NSD_REFRESH_TIMEOUT_SECONDS` | 1800 | limit for the command |
| `NSD_REFRESH_INTERVAL_HOURS` | 24 | hours between runs after the first, one minute after start |
| `NSD_REFRESH_MIN_INTERVAL_MINUTES` | 60 | skip a run this soon after the previous one |
| `NSD_REFRESH_OVERWRITE_REPORTS` | false | true replaces answers in existing reports |
| `NSD_REFRESH_USER_EMAIL` | first System Manager | account the import is recorded under |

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
5. Ongoing CBF updates: Settings → Master import.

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
