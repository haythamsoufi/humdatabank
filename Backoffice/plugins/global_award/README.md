# Global Award (`global_award`)

Imports the IFRC MARC logframe as a published form template and one project per country. The Data Explorer tab, presentation and A4 report read the submitted project cycles. The country entry form links to the reporting guidance in core documentation (`/help/docs/data-reporting/data-guidance-global-award`).

## Permissions

- `admin.global_award.manage` — plugin settings and the MARC import (also System Manager).
- `admin.data_explore.global_award` — the Global Award tab in Data Explorer.

## Settings

Admin → Plugins → Global Award → Settings (`/admin/plugins/global_award/settings`). The Import tab has two sub-tabs, one per workbook, each with its own files-on-disk list, Preview option and change-log history. The overview links to the project list.

## Uploaded workbooks

Workbooks uploaded on the Import tab are kept with `plugin_storage("global_award")` (`uploads/<id>.xlsx` plus `uploads/index.json` with the name, slot and time of each), so they survive a deploy: `UPLOAD_FOLDER` locally, Azure Blob where `UPLOAD_STORAGE_PROVIDER=azure_blob`. They are not written to `instance/`, which is rebuilt with every container. Workbooks an earlier version left in `instance/global_award_uploads` are not picked up; upload them again. The workbooks stored with the repository are listed too, but only exist where the repository is checked out.

## The two workbooks

1. **Logframe** (`Annex 4 … Global Award Framework`, sheet `Logframe_Mastersheet`): the published template and one project per country. Import it first. G-02 (countries and territories supported) is not a question on the country entry form. The Data Explorer counts countries that have a sectoral intervention or have reported a result, against the logframe target.

   **Form items are monitoring questions.** The sheet `Monitoring Questions` has one row per question (indicator id, question no., question, type of measurement, unit, disaggregation, skip logic, Required/Optional). Each row becomes its own form item titled with the question. The indicator code and name from the mastersheet show under it (item description) and in its definition. Without that sheet the importer falls back to the mastersheet's `Monitoring question` column (one item per indicator), and without that to the indicator wording.

   - **Type of measurement** sets the item type: Yes/No, Number or Currency (number), Percentage, Text.
   - **Required/Optional** sets the item's required flag.
   - **Skip logic** (`If question 1 = Yes`, `If question 1 > 0`) becomes a condition on the earlier question's item, combined with the country condition. A monthly question can only be tested for "has a value", so `> 0` on it becomes "is not empty". A rule the form cannot test leaves the question optional.
   - **The same opening is asked once per section.** When two or more indicators in one section start with the same questions (the post-distribution monitoring yes/no and how many households were surveyed), those questions are one pair of items. Each indicator keeps its own later question, and that question appears when the shared answer says to ask it (the survey was done). The same wording in another section stays a separate question.
   - **Disaggregation contains "month"** gives a matrix: three months per round. The column header is the calendar month of the cycle (Y1Q1 shows Oct 2026, Nov 2026, Dec 2026; the headers use core's `[assignment_month_1]`–`[assignment_month_3]` tokens, and the Final cycle, which spans the whole award, falls back to "Month 1–3"). There is no planned column. Rows are Male, Female, Unknown when also split by sex, otherwise one Total row. Currency questions allow decimals.
   - **Perception-based survey percentage questions** are a matrix of one percentage per answer option. Basic needs (`O2-OC2.1-01`, `O3-OC3.2-01`, `CC-CVA-03`) uses All, Most, About half, Some (less than half), None, Do not wish to respond. Satisfaction (`O2-OC2.1-02`) uses Very satisfied, Satisfied, Neither satisfied nor dissatisfied, Dissatisfied, Very dissatisfied, Do not know, Do not wish to respond. The column carries `total_must_equal: 100`, so the entry form shows a live total and blocks submit unless they add up to 100. A draft save is not blocked. Only the percentage question of each indicator uses the matrix; a yes/no or count question stays a single value. The Data Explorer reads satisfaction as Very satisfied + Satisfied.
   - **`CC-SHL-01` (non-food items)** is one table. The National Society adds a row per item type (from a suggested list, or a name they type), enters the number distributed in each month of the quarter, and the actual cost per item in USD. The second monitoring question (cost per item) is not asked separately, because that cost is a column of the same table. The row total is the number of items across the months; the unit cost is not added into that total. Item counts add up across activations; the unit cost is repeated and is not added up.
   - **`CC-FOOD-02`'s Food Consumption Score question** (listed in `SURVEY_CATEGORY_CODES`) is a matrix of household counts: one row per response category, then *Total surveyed*. The logframe target covers *Acceptable* only; the PIRS and ITT ask for Poor and Borderline to be reported too, with the survey denominator. The categories are read from the `Response category` column of the workbook's `ITT` sheet (falling back to Poor, Borderline, Acceptable when the sheet is missing), and are not added up or inferred for the user. The Data Explorer reads it back as *Acceptable ÷ Total surveyed* (a fraction, like the logframe's 0.7 targets), needing both cells and a total above zero. Because it is a share, the indicators table shows it as a percentage and averages it across countries instead of adding it up, and the "Targets vs latest reported" chart leaves it out. The ITT lists categories for `O2-OC2.1-01`, `O3-OC3.2-01` and `CC-CVA-03` too (All/Most/Half/Some/None); those are handled by the perception-scale rule above, which also collects Do not wish to respond.
   - **A question that asks for a mean and a median** (the rCSI score, `CC-FOOD-03`) is a matrix of two numbers, Mean and Median. The Data Explorer uses the median, and averages it across countries instead of adding the scores up.
   - **`CC-CVA-01`** is one question. The label is the monitoring question. The rows of the Yes/No table come from the disaggregation cell (`Scalable: … Timely: … Accountable: …`): the row shows that text, and a row can have only one tick. The indicator is yes only when every row is Yes, so the Data Explorer can count the National Societies that meet it.
   - **Pillar 3** opens section 3. The Monitoring Questions rows `P3-1` and `P3-2` (indicator id "Pillar 3 (all O3 indicators)") become a yes/no and a name. No leaves the rest of section 3 hidden. Yes asks for the activation name and shows the questions under "3. Response within Complex Emergencies", including 3.1 and 3.2. A skip of `If P3-1 = Yes; if question 1 = Yes` requires both.
   - **Cross-cutting indicators can be split by activation.** The section starts by asking whether the National Society implemented award-funded activities under approved Pillar 1A activations this quarter. No leaves each indicator as it is. Yes asks for each activation's name, then each indicator is entered as an overall, for non-activation activities, and once per activation. Counts must add up to the overall before the form can be submitted. Percentages, scores and yes/no tables are repeated and are not added up. The logframe and country tables keep using the overall figure. The Activations subtab lists the split.
   - **How the activation split is built (and what it costs).** Core is not changed for it beyond generic fixes. The plugin uses three existing hooks: `get_entry_form_assets()` (loads `static/js/activations.js` on this template only), `save_entry_extras()` (the submit check in `activations.py`) and the `entry_style` / `entry_render` / `entry_key` item and section config. The activation names are an ordinary repeat section. The browser script clones each indicator's matrix once per name and writes the figures as JSON into one hidden textarea item (`activation_store`). **Server check:** on `submit`, `send_for_review` and `submit_page` only, the activation list is read from the posted repeat entries (what core saves), figures filed under an activation that is not listed are ignored, and a missing breakdown (script did not load) gets its own "reload" message instead of the list message. The PDF and Excel exports leave the hidden item out and end with an "Activation breakdown" table (overall, non-activation and each saved activation, per indicator), through the core hooks `get_export_hidden_item_ids()` and `get_export_blocks()`. When the answer is saved as no, the breakdown is emptied (`after_entry_save()`). The data API leaves the hidden item out (`get_api_hidden_item_ids()`) and, for authenticated callers, adds an `activation_breakdown` table (`get_api_data_tables()`). The Data Explorer Activations subtab reads the same rows. **Known limits:** the per-activation figures exist only inside that JSON item, so field history still records it as one text answer, and completion rates still count the hidden item. See `Backoffice/docs/audits/2026-12-global-award-activation-split-design-review.md`.
   - **One item stands for the indicator** in the Data Explorer (`marc.question.representative`). It keeps the indicator's key and, when it matches an indicator bank row, the bank link. It is the percentage question of a percentage indicator, the number after a "did a survey take place" question, or the first question. When a percentage is calculated from counts (`O1-OC1.2-01`, `O2-OC2.2-02`, `CC-WASH-03`) that item is listed but its own answer is not treated as the indicator value. Monthly matrices are read from the month cells: months are added up, or the highest month is taken when the aggregation rule says "Highest month". Cells saved under the old planned columns are ignored.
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
