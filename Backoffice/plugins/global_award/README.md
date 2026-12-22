# Global Award (`global_award`)

Imports the IFRC MARC logframe as a published form template and one project per country. The Data Explorer tab, presentation and A4 report read the submitted project cycles, including the activation breakdown. The country entry form links to the reporting guidance in core documentation (`/help/docs/data-reporting/data-guidance-global-award`).

## Permissions

- `admin.global_award.manage` — plugin settings and the MARC import (also System Manager).
- `admin.data_explore.global_award` — the Global Award tab in Data Explorer.

## Settings

Admin → Plugins → Global Award → Settings (`/admin/plugins/global_award/settings`). The Import tab has two sub-tabs, one per workbook, each with its own files-on-disk list, Preview option and change-log history. The overview links to the project list.

## Uploaded workbooks

Workbooks uploaded on the Import tab are kept with `plugin_storage("global_award")` (`uploads/<id>.xlsx` plus `uploads/index.json` with the name, slot and time of each), so they survive a deploy: `UPLOAD_FOLDER` locally, Azure Blob where `UPLOAD_STORAGE_PROVIDER=azure_blob`. They are not written to `instance/`, which is rebuilt with every container. Workbooks an earlier version left in `instance/global_award_uploads` are not picked up; upload them again. Each uploaded row on Files on disk has a Delete button; that removes the stored copy only. The workbooks stored with the repository are listed too, but only exist where the repository is checked out, and they cannot be deleted from this page.

## The two workbooks

1. **Logframe** (`Annex 4 … Global Award Framework`, sheet `Logframe_Mastersheet`): the published template and one project per country. Import it first. G-02 (countries and territories supported) is not a question on the country entry form. The Data Explorer counts countries that have a sectoral intervention or have reported a result, against the logframe target.

   **Form items are monitoring questions.** The sheet `Monitoring Questions` has one row per question (indicator id, question no., question, type of measurement, unit, disaggregation, skip logic, Required/Optional). Each row becomes its own form item titled with the question. The indicator code and name from the mastersheet show under it (item description) and in its definition. Without that sheet the importer falls back to the mastersheet's `Monitoring question` column (one item per indicator), and without that to the indicator wording.

   - **Type of measurement** sets the item type: Yes/No, Number or Currency (number), Percentage, Text, Date, Select one, Select multiple.
   - **Required/Optional** sets the item's required flag.
   - **Skip logic** (`If question 1 = Yes`, `If question 1 > 0`, `If question 1 is not Yes`, `Per activation`, `If CC-CVA-02 modality includes vouchers`) becomes a condition on the earlier question's item, combined with the country condition. A monthly question can only be tested for "has a value", so `> 0` on it becomes "is not empty". A rule the form cannot test leaves the question optional. `None (required if …)` is not a skip.
   - **The same opening is asked once per section.** When two or more indicators in one section start with the same questions (the post-distribution monitoring yes/no and how many households were surveyed), those questions are one pair of items. Each indicator keeps its own later question, and that question appears when the shared answer says to ask it (the survey was done). The same wording in another section stays a separate question.
   - **Disaggregation contains "month"** gives a matrix: three months per round. The column header is the calendar month of the cycle (Y1Q1 shows Oct 2026, Nov 2026, Dec 2026; the headers use core's `[assignment_month_1]`–`[assignment_month_3]` tokens, and the Final cycle, which spans the whole award, falls back to "Month 1–3"). There is no planned column. Rows are Male, Female, Unknown when also split by sex, otherwise one Total row. Currency questions allow decimals.
   - **Perception-based survey percentage questions** are a matrix of one percentage per answer option. Basic needs (`O2-OC2.1-01`, `O3-OC3.2-01`, `CC-CVA-03`) uses All, Most, About half, Some (less than half), None, Do not wish to respond. Satisfaction (`O2-OC2.1-02`) uses Very satisfied, Satisfied, Neither satisfied nor dissatisfied, Dissatisfied, Very dissatisfied, Do not know, Do not wish to respond. The column carries `total_must_equal: 100`, so the entry form shows a live total and blocks submit unless they add up to 100. A draft save is not blocked. Only the percentage question of each indicator uses the matrix; a yes/no or count question stays a single value. The Data Explorer reads satisfaction as Very satisfied + Satisfied, and basic needs as All + Most. Those country percentages are then weighted by households surveyed.
   - **`CC-SHL-01` (non-food items)** starts with a yes/no. When items were distributed, the National Society adds a row per item type (from a suggested list, or a name they type), enters the number distributed in each month of the quarter, and the actual cost per item in USD. The cost is a column of the same table. The row total is the number of items across the months; the unit cost is not added into that total.
   - **`CC-FOOD-02`'s Food Consumption Score question** (listed in `SURVEY_CATEGORY_CODES`) is a matrix of household counts: one row per response category, then *Total surveyed*. The logframe target covers *Acceptable* only; the PIRS and ITT ask for Poor and Borderline to be reported too, with the survey denominator. The categories are read from the `Response category` column of the workbook's `ITT` sheet (falling back to Poor, Borderline, Acceptable when the sheet is missing), and are not added up or inferred for the user. The Data Explorer reads it back as *Acceptable ÷ Total surveyed* (a fraction, like the logframe's 0.7 targets), needing both cells and a total above zero. Because it is a share, the indicators table shows it as a percentage and averages it across countries instead of adding it up, and the "Targets vs latest reported" chart leaves it out. The ITT lists categories for `O2-OC2.1-01`, `O3-OC3.2-01` and `CC-CVA-03` too (All/Most/Half/Some/None); those are handled by the perception-scale rule above, which also collects Do not wish to respond.
   - **A question that asks for a mean and a median** (the rCSI score, `CC-FOOD-03`) is a matrix of two numbers, Mean and Median. The Data Explorer uses the median, and averages it across countries instead of adding the scores up.
   - **`CC-CVA-01`** is three yes/no questions (Scalable, Timely, Accountable). The indicator is yes only when every question is Yes. An older annex that asked one yes/no with those criteria in the disaggregation still becomes a Yes/No table.
   - **`O2-OC2.2-01`** is a count by organisation type. The indicator value is the sum of the rows.
   - **Calculated lines** `O1-OC1.2-01` and `O3-OC3.1-01` stay on the logframe and in Data Explorer. Countries do not enter them. On-time share is activations with P1A-7 = Yes over activations with P1A-4 = Yes. Average days is the calendar days between P3-5 and P3-6 for activations with P3-4 = Yes.
   - **Pillar 3** opens section 3. `P3-1` is the yes/no. Yes opens a repeatable activation block: name, hazard, whether delivery started, the two dates, and the sectors covered. Each O3 indicator is asked inside that block. An older annex with only `P3-1` and `P3-2` still uses the single name field.
   - **Pillar 1A** opens Cross-cutting. `P1A-1` is the yes/no. Yes opens a repeatable activation block with the same shape, plus whether delivery started on time, people reached, and the sector questions for the sectors selected in that block. Country-level sector questions stay on the form. Data Explorer adds the activation-block counts onto those country-level answers. An older annex with only two Pillar 1A questions still uses the two-slot split.
   - **Slots comparison form.** The same import also publishes `Global Award — activation slots` and creates that form's reporting assignments. It uses the earlier layout: up to two Pillar 1A activation names, with that activation's hazard, dates, sectors and people reached asked under each name, and the same Pillar 3 questions under the Pillar 3 name. Each cross-cutting indicator is still split into Overall, Non-activation, Activation 1 and Activation 2. Data Explorer stays on the repeat-section form.
   - **One item stands for the indicator** in the Data Explorer (`marc.question.representative`). It keeps the indicator's key and, when it matches an indicator bank row, the bank link. It is the percentage question of a percentage indicator, the number after a "did a survey take place" question, or the first question. When a percentage is calculated from counts that item is listed but its own answer is not treated as the indicator value. `O2-OC2.2-02` is communities consulted ÷ communities targeted, summed across the selected quarters and then divided. `CC-WASH-03` is functional sites ÷ sites observed, using each country's latest observation round and pooling those counts. Household-survey percentages (`O2-OC2.1-01`, `O2-OC2.1-02`, `O3-OC3.2-01`, `CC-CVA-03`) are weighted by households surveyed. `CC-FOOD-02` pools Acceptable households over households surveyed. `CC-FOOD-03` takes the median of country medians, weighted by households surveyed, because household-level scores are not collected. Count indicators add the selected quarters, except status and stock lines (`O1-OC1.1-01`, `O1-OC1.1-03`, `CC-CVA-01`) and yes/no gates, which keep the latest quarter. `CC-SHL-01` reports the item count and the quantity-weighted average cost per item. Average-day indicators are averaged across country-quarters. A line with no country list applies to every country. Monthly matrices are read from the month cells: months are added up, or the highest month is taken when the aggregation rule says "Highest month". Cells saved under the old planned columns are ignored. The presentation is a short briefing: each section opens on its own title slide, headline figures and findings each have a slide, reporting this cycle sits with the calendar, country status sits with the region chart, and outcome scorecards share slides. Presentation controls appear when the pointer is near the bottom of the slide. The A4 report uses the same briefing and can add the logframe, country and activation tables as an appendix. Those tables wrap to the A4 page width.
2. **Sectoral Interventions** (sheets `Sectoral interventions`, `PMER Focal Points`, `Project Managers`; the other sheets are ignored). For each country project it stores the sectors, pillar and source in `plan_data.sectoral`, and the people in `plan_data.contacts`. The first PMER focal point is also written to the project's focal person, the first project manager to its manager. Re-importing the logframe keeps these keys.

**Historical activation reports.** Reports saved before the two-slot form was introduced can still show their original activation breakdown in Data Explorer, the `activation_breakdown` API table, and PDF and Excel exports. Only visible, named legacy entries are included, even if a report had more than two. This compatibility is read-only and does not rewrite saved answers. Reports entered with the current slots use those slots.

**Regional fallback.** A country uses the PMER focal points and project managers listed for it. When none are listed (Lebanon, Syria, Eswatini, Madagascar, Zimbabwe have no PMER focal point), it uses the region office of its region (`Africa – Regional`, `Region Office - AP`, …). The region comes from the Region column of the `Sectoral interventions` sheet. A country with neither is reported (Panama has no PMER focal point). A project manager row for `Pacific Islands` covers every country listed under it.

**Users.** Everyone named in the two contact sheets, including HQ and region office staff, becomes a user: no password, no welcome email (they sign in through SSO, or an admin sends the welcome email from Manage Users), role `assignment_viewer`. Each user joins the `Global Award` Access Group (created if missing, code `group_global_award`) and gets access to the countries they are the resolved focal point for, when that country has a project. Users that already exist are not changed apart from the group and country access. They are listed after every run: in the CLI output, in a notice on the settings page, and in the change log.

**Who can open a report.** Both imports create the Global Award Access Group if it is missing, tick it on each country project's **Who can access this assignment**, and copy that onto every report cycle. Other groups an admin already chose stay. A user who is not in the group cannot open the assignment, even with country access. System Managers stay unrestricted. Re-importing either workbook puts the group back if it was removed.

CLI, from `Backoffice/` (`$env:FLASK_APP = "run.py"`):

```powershell
python -m flask global-award-import                      # logframe
python -m flask global-award-sectoral-import --dry-run   # sectoral workbook, nothing saved
python -m flask global-award-sectoral-import
python -m flask global-award-seed-test-data              # invented Y1Q1 answers; development and staging only
```

**Test data.** On development and staging, the settings overview can fill every Y1Q1 country report with invented answers: every indicator type, a mix of approved / submitted / in progress / pending, Pillar 3 yes and no, and activation splits. NFI item rows are stored by lookup-list id, the same way the entry form saves a selected item. Follow-up counts stay within the earlier total, and day counts stay in a realistic range. Later cycles stay pending. The same seed is `flask global-award-seed-test-data`. Production refuses it. Re-seeding replaces the Y1Q1 answers.

## Project → settings → reports

The import creates a core `Project` (portfolio `Global Award`) and report cycles through `ensure_project_cycle_assignment` (`Y1Q1`, `Y1Q2`, `Y1Q3`, `Final`). Those cycles stay `AssignedForm` rows with `scope=project_cycle`. PDF, Excel, review and access are edited once on the project row under Admin → Assignments and copied onto every report. This plugin supplies the official slots, dates and the published template through `BasePlugin.get_project_report_types`. `project_report_audience` also requires the Global Award Access Group on every report, on top of any other groups chosen on the project.

Hovering the status badge on a Global Award report opens **Workflow progress**. Under the assignment statuses, **Reporting calendar** lists the four DHR deadlines for that cycle: Country, Region, Geneva and DHR. The assignment due date remains the country deadline. An info icon beside that due date lists the same four deadlines.

`/admin/projects/` redirects to Admin → Assignments filtered to projects.

## How to test

From `Backoffice/`:

```powershell
python -m pytest plugins/global_award/tests -q
```

Open Admin → Assignments as an admin, filter Type to Project, open a Global Award project, enable Export PDF on Settings, save, and open one of its reports. The entry form shows the PDF button. Adding a report from the Reports tab inherits the same flags.
