# Emergency Operations (emergency_operations_monitoring)

Tracks emergency operations inside the Backoffice from the approved GO stage through routine monitoring to closure. Emergency Appeals come from the public GO `appeal` API (see "Emergency Appeals" below); response and imminent operations come from `dref3`. The operational guide is at `/help/docs/emergency-operations/overview` and in Admin Documentation at `/admin/docs/emergency-operations/overview`.

The public GO `dref3` API supplies the approved stage (country, dates, allocation, and the 14 sectors). The plugin turns that stage into a draft monitoring plan. A National Society validates the plan, then files activity status, people reached, and reported expenditure on a schedule. Edits that stay inside the latest approved budget, people targeted, and dates apply immediately. Edits outside those bounds become a change request for the sign-off authority (National Society leadership or the IFRC delegation). Reported expenditure is indicative until delegation finance validates it in ERP.

Pages, flashes, and reminder text follow the signed-in user's language: English, French, Spanish, or Arabic. Arabic uses a right-to-left layout. Generated plan labels (sector names, "Deliver Health", units) are stored in English and shown in the current language. Text a person typed — notes, risk titles, custom activity titles, and report chapters — stays as written. Draft 0 language is chosen when the draft is generated, and in plugin settings for scheduled drafts. The on-page preview, the Word file, and the PDF follow that draft language, including Arabic right-to-left text and the Tajawal face in the PDF.

When a newer GO stage changes the allocation or the end date, the validated plan is copied forward as a new draft so the bounds move with the latest approval.

## Permissions

Assign a role, then either grant the user country access or add them on the operation (needed for Partner National Society staff).

| Role | What it allows |
|---|---|
| `emergency_operations_monitoring_entry` | File reports, funds, procurement, delays, feedback, and risks |
| `emergency_operations_monitoring_validation` | Also validate the plan and submitted reports |
| `emergency_operations_monitoring_review` | Also review reports, manage members, and sign off when the delegation is the authority |
| `emergency_operations_monitoring_portfolio` | Every operation, governance, and the Data Explorer tab |
| `admin_emergency_operations_monitoring` | Settings and a manual GO sync, plus portfolio access |

System managers can open settings without the admin role. Portfolio permission sees every operation. Other roles only see operations in their countries or operations they are a member of. A membership tier can narrow a higher role on that one operation.

## Settings

`/admin/plugins/emergency_operations_monitoring/settings` shows the last sync, the plan-validation window, reminder and escalation days, and the Draft 0 switch.

Draft 0 uses the Databank OpenAI provider (`OPENAI_API_KEY` and `OPENAI_MODEL`). It stays off until the switch is enabled. The model receives the approved request with its written application (saved at sync from the GO emergency page), the monitoring history, recent public GO field reports, documents filed for this operation (its DREF, operations updates and situation reports), and the previous draft. It writes in English, French, Spanish, or Arabic and returns GO chapter text, following per-chapter instructions (prompt version 3). A model can be set in plugin settings, with a separate one for final reports. It does not receive community feedback or contacts. Notes, delay reasons, and risks are sent as typed, so keep names and contact details out of them. Every call is stored on the draft (model, prompt version, input hash, language, and whether the model was used). If the call fails, the document is still the monitoring tables. The National Society edits the chapters, then validation posts the report to GO when `GO_API_TOKEN` is set. The same document downloads as a Word file with heading styles and as a PDF. The daily job creates a draft when a reporting period falls due and when the operation end date is reached.

**Editing the narrative.** Each chapter is edited in place in the preview, or on the **Narrative** tab, one card per chapter. Both views share one store and stay in sync. The toolbar offers bold, italic, underline, bullet and numbered lists, undo and redo. Chapters are saved as a small HTML subset (`p`, `br`, `strong`, `em`, `u`, `ul`, `ol`, `li`); everything else is stripped on the server, and a chapter is capped at 6,000 characters of text. Saves are automatic, and a chapter the server refuses stays marked unsaved with the reason. Each card can **reset to the AI text** or **rewrite with AI**. The rewrite is a background job for that one chapter, and the text streams into the card while it is written. Figures-only drafts and validated drafts refuse edits. Routes: `POST drafts/<id>/chapters` (save), `.../chapters/<key>/reset`, `.../chapters/<key>/generate`, `POST drafts/<id>/import.docx`. Old drafts that stored plain text open with that text in the first chapter.

**Word round trip.** The Word export marks text Databank writes from the figures with the *Generated text* and *Generated bullet* styles, and carries the draft reference in the file properties. **Import Word file** on the draft page reads a file edited in Word, matches chapters by their heading (in any of the four languages), and shows a review with the words before and after for each chapter. Nothing is stored until the person confirms. Tables and figure-generated text are skipped, text under unrecognised headings is listed as ignored, and a file exported from a different report gets a warning.

The entry form of each reporting cycle has **Operational update** and **Final report** buttons in its header, for people with data-entry access on the operation. The final report button appears only on the last cycle. Each opens a dialog that picks the narrative: AI-generated (only when the Draft 0 switch is on), written by hand, or data only. A data-only draft has the monitoring tables and no narrative chapters.

An AI draft runs as a background job (`emergency_operations.draft`, an `AIJob`), because a reasoning model takes a minute or more. Finished jobs are kept for 7 days. The resume sweep restarts a job only while this plugin is active. The form posts with `Accept: application/json` and gets `202` with the job; `report_actions.js` then polls `GET /emergency-operations/operations/<id>/drafts/jobs/<job_id>` and shows the stage as the message above the bar (`collecting`, `background`, `field_reports`, `documents`, `analysing` while the model is silent before its first words, `writing`, `saving`) and, while writing, "Writing chapter n of N" counted from the streamed reply with a progress bar and a Cancel button (`POST .../cancel`, which stops the stream between chunks and stores no draft). The same request from the same person reuses the running job, and a reloaded operation or draft page picks the job up again. A job is visible only to the person who started it. A draft without a model (written by hand or data only) is still created in the request. Without JavaScript the form posts normally and the request waits for the model.

**Demo data.** The **Demo data** tab has one button per demo operation: `MDRNP022` (an Emergency Appeal) and `MDRBD041` (a DREF). A button fills that stored operation with invented but coherent monitoring data for a presentation: a confirmed plan (source "Demo data") with seven sectors, indicators and activities, the last four ended reporting periods filed as reviewed, reviewed, validated and submitted, cumulative progress and spending, delays, procurement, community feedback, risks, a funds event, an approved date extension and a pending budget change. A draft generated afterwards has real inputs. Each operation must already be stored, so run **Sync from GO** first. Seeding replaces everything filed for that operation and any earlier demo plan, and leaves GO's data, other plan versions and report drafts alone. The same code runs as `flask emergency-operations-seed-demo --appeal-code MDRBD041`. Use it on staging only.

## Emergency Appeals

GO's `dref3` feed has no Emergency Appeals. Its rows tagged `EA` are DREFs allocated as loans against an appeal, and they share the appeal code. Real Emergency Appeals come from `https://goadmin.ifrc.org/api/v2/appeal/` (`atype=1`), read for active appeals and for appeals started since the configured year, whatever their status (settings: **Emergency Appeals**, default since 2025; the same page can switch them off).

- **Budget and people.** GO publishes the amount requested and the number of beneficiaries, not an approved plan of sector budgets, indicators, or activities. The plugin uses the amount requested as the approved total and the beneficiaries as the people targeted. Until an operational strategy is drafted, the starting plan is an "Operation" group sized to the appeal budget.
- **Operational strategy.** An appeal has no approved plan, so the sectors, indicators, and activities are taken from the GO appeal document of type Operational strategy (for example `https://go-api.ifrc.org/api/DownloadFile/96486/MDRCO036OS` for MDRCO036). Sync stores that document. When AI draft reports are on, the same OpenAI engine as the Databank AI agent reads the file and drafts the monitoring plan: one group per sector in the strategy, with its indicators and activities. A draft nobody has edited is replaced. A confirmed plan, an Excel import, or a plan someone has changed is left as it is. On the plan tab, **Draft plan from the operational strategy** reads the file again. Review the draft, switch indicators if needed, then confirm.
- **Indicators from the bank.** The plan also gets one sector group per sector of the indicator bank, listing every indicator marked **Emergency** (`IndicatorBank.emergency`), each with its bank id, unit and type. Sector groups carry no budget. Every indicator starts switched on (`DrefIndicator.enabled`). They appear in the plan table like any other sector and indicator. In **Edit plan**, each indicator has a **Report on this indicator** checkbox and each sector has **Switch all on** and **Switch all off** (plus one pair for the whole plan); they save with the rest of the plan and its justification. A switched-off indicator stays on the plan, shown dimmed as "Not monitored", and is left out of the monitoring figures and the reporting form (`plan_indicator_filter`). At least one must be on to confirm. Switching an indicator on a confirmed plan opens a new draft, like adding a sector or activity, and the new draft keeps the switches. A draft appeal plan is topped up with bank indicators it lacks, on every sync, so plans made earlier get them too; switches already set are kept. DREF plans are unchanged and never take bank indicators. Activities and Excel import work as before.
- **Started as a DREF.** GO keeps the appeal code when a DREF is followed by an Emergency Appeal, so the operation holds the DREF stages beside the `Appeal-` stage. The operations list marks such an appeal **From DREF** (tooltip: the stages stored), and the operation page lists them under Overview. This only reports stored stages (`services/origin.py`); it does not copy the DREF plan into the appeal plan yet. A DREF allocated as a loan against an appeal looks the same in the data, so the flag can include loans.
- **Same code as a loan.** The appeal stage is always the latest stage for its code, so a loan DREF never overrides the appeal budget. Loan stages stay as earlier baselines. A loan with no appeal row keeps the sector plan built from its DREF stage.
- **Status.** Active stays active. Frozen, Closed, and Archived close the operation.
- **Event details.** Districts, disaster date, people affected, and the written summary come from the public emergency page (`/api/v2/emergency/{event}/`). A page that cannot be read leaves the stored details as they are.
- **Reports.** Titles, the cover table, and the language-model prompt say Emergency Appeal. GO has no write endpoint for appeal reports, so a validated appeal report stays in the Databank and is downloaded as Word or PDF. It is never posted to GO.
- **Project.** The project keeps portfolio `Emergency Operations` and gets fund `EA`.
- **Failure.** When the appeal API cannot be read, the DREF pull still runs, stored appeals are held as they are, and loan stages of an appeal already stored are ignored until the next successful read.

## Reporting schedule

The monitoring plan tab shows the reporting frequency and a preview of every period it would open (period start, end, and due date), for DREFs and Emergency Appeals alike. The preview comes from `services/schedule.py` and uses the same `build_periods` the cycles use.

- **Frequency.** It is not read from the DREF application. `default_frequency` (`services/periods.py`) sets it once, when the operation is created: Imminent DREF and operations of 60 days or less are biweekly, longer ones monthly. It is stored in `reporting_frequency`. While the plan is a draft and no cycle exists, the plan tab changes it (the table updates without saving; **Use this frequency** saves it). After that, portfolio staff change it under Governance.
- **Periods.** Monthly periods end on the last day of a calendar month, biweekly ones are 14-day blocks, and each report is due on its period end. At most 36 periods are opened.
- **Start.** A DREF counts from its start date. An Emergency Appeal often began months or years earlier, so it counts from the day its plan is confirmed (the current month for monthly): that day is stored in `reporting_start` and never moves. An appeal that has not started yet keeps its start date.

Migration `emergency_operations_monitoring_appeal_plan` adds `dref_mon_indicator.enabled` and `dref_mon_operation.reporting_start`.

## Indicator matching (DREFs)

A DREF application already lists its indicators, so nothing is chosen for it. The **Indicator matching** tab on the operations page (`/emergency-operations/operations?tab=matching`) reports how those titles line up with the indicator bank, on the current monitoring plan of every DREF and Imminent DREF the person can see (the **Show closed** switch applies). Emergency Appeals are left out, because they take their indicators from the bank.

Each indicator is in one state, read from `DrefIndicator` and never written by this tab (`services/matching.py`):

- **Matched**: the strict match, an emergency indicator of the same sector.
- **Temporarily matched**: linked by the temporary GO-title adapter (`bank_adapted`).
- **No match**: nothing in the bank corresponds (`unmatched`).

The summary shows totals and the match rate, a breakdown by sector and by DREF (worst first), and the unmatched titles that recur most, which are the first candidates for an alias or a new bank row. The detailed list has one row per indicator with its sector, the linked bank indicator, unit and target, filters for text, match state and sector, 100 rows a page, and an **Export Excel** button (`GET /emergency-operations/operations/indicator-matching/export`) that applies the same filters. The tab uses the same visibility as the operations list, so country staff see only their own DREFs.

## Excel import

On an operation, upload an `.xlsx` workbook with a sheet named `Activities` and columns: Group, Activity, Indicator, Indicator type, Target, Unit, Budget CHF, Start, End, Beneficiary unit. Import replaces a draft plan, or opens a new draft version when the current plan is already validated. Group names must match the sectors of the latest GO stage, the ceilings come from GO and not from the sheet, and a sheet that goes past a sector budget is refused. Up to 2,000 rows and 5 MB.

## Schedule

Two jobs run while the plugin is active: a GO sync at 05:10 UTC, and reminders plus escalation at 06:00 UTC. Sync from GO on the settings page queues the same pull as a background job and the page polls its status and progress, so the request returns immediately. The sync reads the public dref3 feed and, unless switched off, the Emergency Appeals from the `appeal` API. Feed pages and strategy lookups run in parallel. A closed appeal that already has a stored application and operational strategy is not read again. After the pull, monitoring plans that still need to be drafted from an operational strategy continue in a separate background job. An operation that is not a DREF, an Imminent DREF, or an Emergency Appeal is left in place and recorded in the admin audit log. The sync creates or updates a project for each operation whose ISO3 matches a Databank country, and sets that project to closed when GO has closed the operation. Escalation notifies operation members, and people who hold an Emergency Operations role and have access to the operation's country: data entry before and just after the due date, then validation, the delegation, and portfolio as the delay grows. The reminder opens the project cycle on the country dashboard. A plan that is still a draft is reminded to the validation tier from three days before its validation date until it is validated.

Validating a plan opens one cycle per reporting period on the template **Emergency Operations**. That template is a master form: every sector, and every emergency indicator from the indicator bank. An assignment lists only the indicators on that operation's monitoring plan, then the planned activities. Each indicator collects one target for the plan. It does not collect a reported total or a sex or age split. Wording, type, and which extra questions appear are set in `plugins/emergency_operations_monitoring/scripts/report_questions.py`, and `SECTOR_NAME_TO_KEY` there maps a databank sector name onto a GO sector key when the names differ. A focal point for that country files the current cycle from the country dashboard. Saving stores the answers on the assignment. Submit and approve on the cycle move the report from draft to submitted, then to validated or reviewed.

`flask emergency-operations-sync` pulls GO. `flask emergency-operations-backfill-projects` creates projects for operations already synced, and cycles where the latest plan is already validated.

## How to test

From `Backoffice/`:

```powershell
python scripts/ci/check_plugin_contract.py --plugin emergency_operations_monitoring
python -m pytest plugins/emergency_operations_monitoring/tests tests/unit/test_plugins/test_plugin_contract.py tests/unit/test_plugins/test_plugin_route_access.py tests/unit/test_plugins/test_first_party_plugins.py --no-cov
```

Restart the dev server, activate the plugin under Admin > Plugins, sign in with Act as Admin, and open `/admin/plugins/emergency_operations_monitoring/settings`.

Community feedback and the risk register are optional sections on the operation page. Community feedback is not sent to the language model. Risk titles, likelihood, impact, status, and mitigation notes are.
