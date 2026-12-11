# Global Award (`global_award`)

Imports the IFRC MARC logframe as a published form template and one project per country. The Data Explorer tab, presentation and A4 report read the submitted project cycles.

## Permissions

- `admin.global_award.manage` — plugin settings and the MARC import (also System Manager).
- `admin.data_explore.global_award` — the Global Award tab in Data Explorer.

## Settings

Admin → Plugins → Global Award → Settings (`/admin/plugins/global_award/settings`). The Import tab has two sub-tabs, one per workbook, each with its own files-on-disk list, Preview option and change-log history. The overview links to the project list.

## The two workbooks

1. **Logframe** (`Annex 4 … Global Award Framework`, sheet `Logframe_Mastersheet`): the published template and one project per country. Import it first. G-02 (countries and territories supported) is not a question on the country entry form. The Data Explorer counts countries that have a sectoral intervention or have reported a result, against the logframe target.

   **Form items are monitoring questions.** The sheet `Monitoring Questions` has one row per question (indicator id, question no., question, type of measurement, unit, disaggregation, skip logic, Required/Optional). Each row becomes its own form item titled with the question. The indicator code and name from the mastersheet show under it (item description) and in its definition. Without that sheet the importer falls back to the mastersheet's `Monitoring question` column (one item per indicator), and without that to the indicator wording.

   - **Type of measurement** sets the item type: Yes/No, Number or Currency (number), Percentage, Text.
   - **Required/Optional** sets the item's required flag.
   - **Skip logic** (`If question 1 = Yes`, `If question 1 > 0`) becomes a condition on the earlier question's item, combined with the country condition. A monthly question can only be tested for "has a value", so `> 0` on it becomes "is not empty". A rule the form cannot test leaves the question optional.
   - **Disaggregation contains "month"** gives a matrix: three months per round, headed with the calendar months of the cycle (Y1Q1 shows Oct 2026, Nov 2026, Dec 2026; the headers use core's `[assignment_month_1]`–`[assignment_month_3]` tokens, and the Final cycle, which spans the whole award, falls back to "Month 1–3"), each with a *Planned* and an *Actual* column. Rows are Male, Female, Unknown when also split by sex, otherwise one Total row. Currency questions allow decimals.
   - **`O2-OC2.1-01`'s percentage question** (listed in `FIVE_POINT_SCALE_CODES`) is a matrix of five percentages: All, Most, Half, Some, None. The column carries `total_must_equal: 100`, so the entry form shows a live total and blocks submit unless they add up to 100. A draft save is not blocked. `O3-OC3.2-01` and `CC-CVA-03` ask the same question; add their codes once agreed.
   - **One item stands for the indicator** in the Data Explorer (`marc.question.representative`). It keeps the indicator's key and, when it matches an indicator bank row, the bank link. It is the percentage question of a percentage indicator, the number after a "did a survey take place" question, or the first question. When a percentage is calculated from counts (`O1-OC1.2-01`, `O2-OC2.2-02`, `CC-WASH-03`) that item is listed but its own answer is not treated as the indicator value. Monthly matrices are read from their Actual cells: months are added up, or the highest month is taken when the aggregation rule says "Highest month".
2. **Sectoral Interventions** (sheets `Sectoral interventions`, `PMER Focal Points`, `Project Managers`; the other sheets are ignored). For each country project it stores the sectors, pillar and source in `plan_data.sectoral`, and the people in `plan_data.contacts`. The first PMER focal point is also written to the project's focal person, the first project manager to its manager. Re-importing the logframe keeps these keys.

**Regional fallback.** A country uses the PMER focal points and project managers listed for it. When none are listed (Lebanon, Syria, Eswatini, Madagascar, Zimbabwe have no PMER focal point), it uses the region office of its region (`Africa – Regional`, `Region Office - AP`, …). The region comes from the Region column of the `Sectoral interventions` sheet. A country with neither is reported (Panama has no PMER focal point). A project manager row for `Pacific Islands` covers every country listed under it.

**Users.** Everyone named in the two contact sheets, including HQ and region office staff, becomes a user: no password, no welcome email (they sign in through SSO, or an admin sends the welcome email from Manage Users), role `assignment_viewer`. Each user joins the `Global Award` Access Group (created if missing, code `group_global_award`) and gets access to the countries they are the resolved focal point for, when that country has a project. Users that already exist are not changed apart from the group and country access. They are listed after every run: in the CLI output, in a notice on the settings page, and in the change log.

CLI, from `Backoffice/` (`$env:FLASK_APP = "run.py"`):

```powershell
python -m flask global-award-import                      # logframe
python -m flask global-award-sectoral-import --dry-run   # sectoral workbook, nothing saved
python -m flask global-award-sectoral-import
```

## Project → settings → reports

The import creates a core `Project` (portfolio `Global Award`) and report cycles through `ensure_project_cycle_assignment` (`Y1Q1`, `Y1Q2`, `Y1Q3`, `Final`). Those cycles stay `AssignedForm` rows with `scope=project_cycle`. PDF, Excel, review and access are edited once on the project row under Admin → Assignments and copied onto every report. This plugin supplies the official slots, dates and the published template through `BasePlugin.get_project_report_types`. It does not add an extra audience; access groups chosen on the project apply to every report.

`/admin/projects/` redirects to Admin → Assignments filtered to projects.

## How to test

From `Backoffice/`:

```powershell
python -m pytest plugins/global_award/tests -q
```

Open Admin → Assignments as an admin, filter Type to Project, open a Global Award project, enable Export PDF on Settings, save, and open one of its reports. The entry form shows the PDF button. Adding a report from the Reports tab inherits the same flags.
