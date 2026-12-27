# FDRS sync coverage and progress (template 21)

Track what the FDRS import pipeline (`Backoffice/plugins/fdrs/scripts/import_fdrs_form_data.py`) fills from [data-api.ifrc.org](https://data-api.ifrc.org), and what remains manual or blocked.

**Last updated:** 2026-12-19

## Summary

| Category | Template items | Sync status |
|---|---:|---|
| Indicators (via indicator bank `fdrs_kpi_code`) | 32 | **Synced** |
| Questions (direct KPI map) | 8 | **Synced** |
| Income Sources matrix | 1 (943) | **Synced** (matrix `disagg_data`) |
| Document fields | 4 | **Metadata synced** on data sync; files download when **Download document files** is ticked |
| Network Support matrices | 2 (919, 929) | **Synced** (CSV DonCode + amount KPIs → matrix `disagg_data`) |
| Assignment workflow | per `(country, year)` | **Synced** to `assignment_entity_status` and to `assignment_page_status` for Governance, Finance, and Reach. See [FDRS page-level submission](fdrs-page-submission.md). |
| Completion rate | per synced assignment | **Recomputed** after form data, documents, and workflow status are written (`fdrs_completion_sync.py`). |
| Missing assignment years | per sync year × ISO3 | **Created** before KPI/document import when local databank lookups are used (`fdrs_assignment_ensure.py`). |
| **Total published items** | **47** | **47 covered** |

## Done

### Indicators and disaggregation

- All published template indicators with `indicator_bank.fdrs_kpi_code` (including **935 volunteer deaths** after bank KPI fix).
- Sex/age/indirect via `disagg_data` on reach and governance indicators.
- Disability questions (`KPI_*_ddd` / `KPI_*_wgq` logical KPIs) are real yes/no **sub-questions** of the indicator. The sync (`scripts/fdrs_disability_items.py`, stage `disability_items`) creates them in every published and draft version of the template when missing (decimal order after the parent, e.g. 5.1 and 5.2; stable keys from `plugins/fdrs/disability_questions.py`, so re-runs and template clones find them). The Washington Group question has `relevance_condition` "disability question is Yes", so it only shows once the first one is answered Yes. Both set `config.entry_style` (`disability_followup` / `washington_group_followup`). Core only forwards that as `data-entry-style`; the FDRS plugin tucks them into a footer stripe on the parent indicator (same idea as the CHF line on funding items) via `get_entry_form_assets`. Applicable-but-data-not-available and Not applicable on the parent hide both questions. The parent's legacy **Allow disability questions** flag is cleared so the questions are not shown twice. `--dry-run` reports what would be created without writing. When an indicator has no sub-questions (for example remote-lookup sync mode), the old behaviour applies: answers go to `disagg_data.values.disability`.
- Data quality (`fdrs_v1` disaggregation score) reads the sub-question answers first and falls back to `disagg_data.values.disability`.
- `data_not_available` / `not_applicable` from `_IsDataNotAvailable` / `_isDataNotCollected` KPI variants.
- `KPI_Climate_trees` and `KPI_Climate_plastic` are yes/no sub-items under the climate people-reached indicator. FDRS true/false is stored as `yes` / `no`.
- `KPI_ReachM_Favour` and `KPI_ReachM_IntegratedPlan` are yes/no sub-items under the migration people-reached indicator. FDRS true/false is stored as `yes` / `no`. A comment whose text is `None` is an empty comment. A network-support amount with no partner list is not stored.
- A sex-only direct total such as `KPI_ReachSI_D_Tot_UnknownSex` is stored when that National Society reported no age breakdown and no headline total. The grand `_D_Tot` and `_D_Tot_age_*` rows are still discarded.

### Questions (direct KPI → item map)

| item_id | Label | FDRS KPI |
|---:|---|---|
| 924 | Sex of president | `KPI_pr_sex` |
| 934 | Sex of Secretary General | `KPI_sg_sex` |
| 918 | Reporting currency | `KPI_CUR_Code` |
| 928 | Financial reporting start date | `KPI_StartDate` |
| 937 | Financial reporting end date | `KPI_EndDate` |
| stable key | Comments and feedback for section 1: Governance and Structure | `KPI_Notes_NSGS` |
| stable key | Comments and feedback for section 2: Finance and Partnerships | `KPI_Notes_NSFP` |
| stable key | Comments and feedback for section 3: Reach | `KPI_Notes_NSR` |

The five dated and choice questions use fixed item ids in `FDRS_QUESTION_KPI_TO_ITEM`. The three section comments are textareas in a Comments section at the end of each page. Their item ids differ per database, so import resolves `FDRS_SECTION_NOTES` by `stable_key`. A blank comment is skipped. Text is stored as the question value and the field is excluded from the completion rate.

### Income Sources matrix (item 943)

- FDRS income-source KPIs (`h_gov_CHF`, `corp_CHF`, …) aggregated per `(ISO3, year)` into matrix cells `{row_label}_Funding`.
- Builder: `build_income_sources_matrix_rows()` in `import_fdrs_form_data.py`.
- Row map: `FDRS_INCOME_KPI_TO_MATRIX_ROW` in `fdrs_sync_constants.py` (aligned with `fdrs_v1_catalog.INCOME_SOURCE_KPI_CODES`).

### Network Support matrices (items 919, 929)

- FDRS stores bilateral NS support as parallel CSV fields per slot (1–10):
  - **919** (support given): `supported{N}` (DonCodes) + `supported{N}_amount`
  - **929** (support received): `received_support{N}` + `received_support{N}_amount`
- Builder: `build_network_support_matrix_rows()` in `import_fdrs_form_data.py`.
- DonCode → matrix row label via `NationalSociety.name` (country iso3) with fallback to entities/ns `NSO_DON_name`.
- Matrix cell keys: `{NS Name}_Funding provided` / `{NS Name}_Funding Received`.

### Assignment workflow (`assignment_entity_status`)

- FDRS exposes **per-section** workflow KPIs (Governance `KPI_NSGS_*`, Finance `KPI_NSFP_*`, Reach `KPI_NSR_*`):
  - `WasStarted`, `WasSubmitted`, `WasValidated`, `WasPublished`
  - `ValidationDate`, `PublishDate` (ISO datetimes on raw fdrsdata rows)
- Module: `Backoffice/plugins/fdrs/scripts/fdrs_assignment_status_sync.py` (runs after form_data upsert).
- Mapping to the whole-assignment status (rollup of the three pages):
  - all 3 sections validated/published → `approved`
  - all 3 submitted → `submitted`
  - any section submitted/validated → `submitted` (partial)
  - any section started only → `in_progress`
- Sets `status_timestamp` / `submitted_at` from FDRS dates when available (`SubmitDate`, then `ValidationDate` / `PublishDate`; `StartDate` counts toward the status timestamp).
- Does **not** set `submitted_by_user_id` / `approved_by_user_id` (FDRS has no user identity).
- FDRS workflow KPIs **always** overwrite databank assignment status during sync (no downgrade protection).
- CLI opt-out: `--no-sync-assignment-status`.

### Completion rate (`assignment_entity_status.completion_rate`)

- Module: `Backoffice/plugins/fdrs/scripts/fdrs_completion_sync.py` (runs after form_data upsert, document metadata, and assignment status).
- Recomputes the stored rate for every country assignment in the synced years, including assignments whose form_data did not change. File imports refresh the assignment ids present on the imported rows.
- Dry-run does not write rates.
- Dashboard and assignment lists read this stored value. Opening the entry form still recomputes it.

### Missing assignment years (auto-create)

KPI and document import join FDRS rows to `assignment_entity_status` by `(period_name, iso3)`. Years (or country AES rows) that were never opened in the Backoffice would otherwise be skipped.

- Module: `Backoffice/plugins/fdrs/scripts/fdrs_assignment_ensure.py` (runs after local databank lookups, before row build).
- For each sync year: create `AssignedForm` (`period_name=YYYY`) if missing, with `enable_page_submission=True`, and one country AES per ISO3 country not already on that period.
- Seeds page-status rows via `apply_page_submission_mode_change` (same path as the assignment editor).
- Default **on** for admin/CLI sync with in-process lookups; skipped when `--databank-base-url` points at a remote API.
- CLI opt-out: `--no-create-assignments`. Dry-run reports planned creates without writing.

### Page-level submission (required before per-page workflow import)

Every FDRS assignment, including inactive years, needs **Allow save and submit per page** (`enable_page_submission`). New years created by sync get this flag automatically; for older assignments see [FDRS page-level submission](fdrs-page-submission.md).

The same workflow KPIs are imported as `assignment_page_status` for the matching published page (matched by page name):

| Prefix | Page |
|---|---|
| `KPI_NSGS` | NS Governance & Structure |
| `KPI_NSFP` | NS Finance & Partnerships |
| `KPI_NSR` | NS Reach |

Per page: validated/published → `approved`, submitted → `submitted`, started only → `in_progress`. A section with no flags leaves that page row unchanged. The whole-assignment status stays the rollup of those three pages. Page names are on `FDRS_SECTION_WORKFLOW_SPECS`.

### Documents (metadata on data sync, files on the URL scan)

- API: `GET /api/DocumentAdmin?apiKey=…`
- Module: `Backoffice/plugins/fdrs/scripts/fdrs_documents_sync.py`
- Catalog only. There is no fallback to `GET /api/documents`. The file URL is the row's `Migrationlink` (a YouTube `Link` when `Migrationlink` is empty). `NewName` is not turned into a URL.
- Questionnaire slots map FDRS `document_type` → form items 923, 933, 1309, 1310. Each catalog file is its own row.
- Other National Society types (`Other`, statutes/laws, Picture of the Year, …) import as library `SubmittedDocument` rows on the same assignment (`form_item_id=NULL`), one row per catalog file.
- Global publication types (`EveryoneCounts`, `Analysis`, videos, guides) are skipped here — resource sync owns those. The document URL scan marks those rows `not_importable` and leaves them out of the not-migrated counts.
- The data sync creates and updates `SubmittedDocument` metadata and approval status. Tick **Download document files** on Data and documents to also fetch catalog files. Private `Public` codes stay non-public. A recorded 403 or 404 is not probed again until the URL changes.
- File bytes download during data sync when **Download document files** is ticked. Only URLs that respond 200 or 206 are fetched. **Documents Verification** stays a read-only URL scan.
- Uploader: the catalog's `CreatedBY`, `ModifiedBy` and `CreatedAt` are stored as `fdrs_created_by`, `fdrs_modified_by` and `fdrs_created_at`. The entry-form card shows the creator and creation time, with the last editor in a tooltip. Rows with no catalog creator (and user uploads) fall back to `uploaded_by_user_id`, which for imported rows is only the account that ran the sync. Existing rows fill in on the next data sync. A plan with no uploader fields never blanks stored ones.
- Idempotency: `fdrs_import_key` (unique). The key uses the catalog `Name`, not `Migrationlink`. Unchanged rows are not written.

Migration: `add_fdrs_submitted_document_metadata.py` (`source_url`, `thumbnail_source_url`, `fdrs_import_key`, `file_pending`, nullable `storage_path`).

## How to run

Admin UI: **FDRS Tools → Sync → Data and documents** (same job as KPI sync; document metadata runs after form_data upsert unless **Sync document records** is unchecked). Tick **Download document files** to fetch catalog files in the same job. Reported `fdrsdata` is fetched per year with retries. Year writes stay sequential and the progress table shows fetch, build, form-data, and assignment-status detail for each year. The imputed KPI cache is reused for 24 hours unless the sync panel's cache box is unchecked. A reported `fdrsdata` fetch with min status 100 or lower is reused for section workflow status; a narrower import-state list fetches workflow rows separately.

CLI:

```bash
cd Backoffice
python plugins/fdrs/scripts/import_fdrs_form_data.py --fdrs-from-data-api --fdrs-years 2024
# Opt out of creating missing AssignedForm / AES rows:
# python plugins/fdrs/scripts/import_fdrs_form_data.py --fdrs-from-data-api --fdrs-years 2018,2019 --no-create-assignments
```

### Verify API vs database

After a sync (or to see what a sync would skip), compare every FDRS data point to `form_data`:

```bash
cd Backoffice
python scripts/dev/verify_fdrs_sync.py --years 2024
python scripts/dev/verify_fdrs_sync.py --years 2020-2024 --problems-only
```

Writes `instance/plugin_scratch/fdrs/fdrs_sync_verification.xlsx` (the container's local scratch folder, emptied by a deploy; pass `--output` to keep it elsewhere) with `data_points`, `summary`, and `kpi_coverage`. Status is `matched`, `skipped_intentionally` (blank values, unpublished, unmapped KPIs, no assignment, a section with no workflow flags, …), `missing`, or `mismatch`. Numeric zero is imported. Indicator rows include `fdrs_data_not_available` and `fdrs_not_applicable` beside the databank flag columns; `fdrs_availability_kpis` names the sibling codes that set them. `KPI_NSGS`, `KPI_NSFP`, and `KPI_NSR` are one row per section: `fdrs_page_status` and `fdrs_submitted_at` compared to `assignment_page_status`. `received_supportN` / `received_supportN_amount` are checked against matrix item 929, and `supportedN` / `supportedN_amount` against item 919. Exit code 1 when any missing/mismatch rows exist.

Optional env:

- `FDRS_DATA_API_KEY` — required for data-api.ifrc.org
- `FDRS_FDRSDATA_YEAR_WORKERS` — parallel per-year `fdrsdata` requests (default 3, cap 4)
- `FDRS_SYNC_USER_ID` — user id for imported document rows (defaults to first active user)

Dry-run still counts document rows when `dry_run=true`.

## Tests

- `Backoffice/plugins/fdrs/tests/test_fdrs_fdrsdata_fetch.py` — per-year fdrsdata fetch, retries, and partial year failure
- `Backoffice/plugins/fdrs/tests/test_fdrs_sync_helpers.py` — income matrix, network support matrix, assignment status, document plan
- `Backoffice/plugins/fdrs/tests/test_fdrs_completion_sync.py` — stored completion-rate refresh after sync
- `Backoffice/tests/unit/test_fdrs_sync_verify.py` — API vs DB verification classification

## Change log

| Date | Change |
|---|---|
| 2026-12-27 | Data sync fetches `fdrsdata` per year with retries, writes years sequentially, and keeps document records, completion, and KPI compare as later stages. FDRS Tools Sync now holds Data and documents, Documents Verification, and Resources as sub-tabs. Document file download is a Data and documents option. The Year progress table stays collapsed until opened and shows Fetch, Build, Form data, and Assignment for each year. Assignment status runs for one reporting year at a time, after that year's form data. Completion refresh logs a summary, and the Sync page waits to load the verification table until the data sync finishes. The Data and documents comparison table loads every verification row. |
| 2026-12-19 | Data sync recomputes stored assignment completion rates after writing form data, documents, and workflow status. |
| 2026-12-12 | Document sync keeps the catalog uploader (`CreatedBY`, `ModifiedBy`) and creation time. Entry-form cards show them instead of the sync account. Migration `add_submitted_doc_fdrs_uploader`. |
| 2026-12-11 | Data sync writes document metadata only. File downloads run from the document URL scan when Sync files is ticked. Imputed KPI requests run in parallel and the cache expires after 24 hours. |
| 2026-12-11 | `_ddd` / `_wgq` are no longer skipped: sync creates them as yes/no sub-questions (Washington Group relevant only when the disability question is Yes) with a custom entry-form style |
| 2026-12-08 | Sex-only direct totals are kept when they are the only reported figure for an indicator |
| 2026-12-08 | `KPI_ReachM_Favour` imports as a yes/no sub-item of the migration indicator |
| 2026-12-08 | `KPI_ReachM_IntegratedPlan` imports as a yes/no sub-item of the migration indicator |
| 2026-12-08 | `KPI_Climate_trees` and `KPI_Climate_plastic` import as yes/no sub-items of the climate indicator |
| 2026-12-08 | Section comments `KPI_Notes_NSGS` / `KPI_Notes_NSFP` / `KPI_Notes_NSR` import as textareas on the three FDRS pages |
| 2026-10-20 | All FDRS assignments must use per-page submit so `KPI_NSGS` / `KPI_NSFP` / `KPI_NSR` can become page status. Ops script and prod guide: [fdrs-page-submission.md](fdrs-page-submission.md) |
| 2026-09-18 | Added `scripts/dev/verify_fdrs_sync.py` to compare FDRS API values to synced form_data |
| 2026-06-05 | Disability `_ddd` / `_wgq` KPIs merged into `disagg_data.values.disability` on indicator sync |
| 2026-06-05 | Assignment workflow sync from FDRS section WasSubmitted/WasValidated KPIs |
| 2026-06-05 | Network Support matrices 919/929 synced from supported*/received_support* KPI CSV pairs |
| 2026-06-05 | Income matrix 943, finance questions 918/928/937, document metadata sync, progress doc created |
| 2026-06-05 | User fixed item 935 `fdrs_kpi_code` in indicator bank |
