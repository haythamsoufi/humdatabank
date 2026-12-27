# FDRS (`fdrs`)

Federation-wide Databank & Reporting System. It is backend-only (no form field types) and covers:

- synchronising FDRS data from the data API and fetching its documents;
- Data Explorer tabs: Disaggregation Analysis, Service income, Everyone Counts report, Compliance;
- matrix validation (a validation pack) and the data-quality methodology;
- the public FDRS-compatible data API, and the public mobile data handlers (`get_mobile_handlers()`, served under `/api/mobile/v1/data/`).

## Permissions

| Permission | Role |
|---|---|
| `admin.data_explore.disaggregation` | `admin_data_explorer_disaggregation` |
| `admin.data_explore.service_income` | `admin_data_explorer_service_income` |
| `admin.data_explore.everyone_counts` | `admin_data_explorer_everyone_counts` |
| `admin.data_explore.compliance` | Compliance tab |

The three split tabs are seeded through `get_seed_permissions()` / `get_seed_roles()`. The mobile and public API endpoints are public by design and rate limited.

## Settings

Admin → Plugins → FDRS → Settings (`/admin/plugins/fdrs/settings`) shows the sync script status and the default reporting years. Syncs, document scans and publication jobs run from the Data Explorer and admin panels. Command line tools are in `cli.py`.

A data sync writes form data, then document records and approval status, then recomputes stored assignment completion rates. Reported `fdrsdata` is fetched one year at a time (`FDRS_FDRSDATA_YEAR_WORKERS`, default 3, cap 4) with retries on timeout. Year writes stay sequential: each year writes form data, then that year's assignment status, before the next year starts. The Year progress table stays collapsed until opened and shows Fetch, Build, Form data, and Assignment for each year. Tick **Sync document records** on Data and documents to include catalog metadata (default on). Tick **Download document files** to also fetch catalog files that respond (HTTP 200 or 206). Leave the download tick off to write records only. The Data and documents comparison table loads every verification row. The Documents Verification URL scan is read-only. The imputed-value cache is reused for 24 hours (`FDRS_IMPUTED_CACHE_TTL_HOURS`); uncheck the cache box on the data sync to fetch fresh values. `FDRS_IMPUTED_WORKERS` sets how many imputed requests run at once (default 8).

Admin → FDRS Tools → Endpoints (`/admin/fdrs-tools#endpoints`) chooses, for each legacy public path, whether this server answers from Databank or forwards the request to the legacy data API (`FDRS_DATA_API_BASE`, using `FDRS_DATA_API_KEY`). Forwarding is the contingency when a path should be served by the original system again. The public site keeps calling this server either way. Translations, offices, and the document mailing list always forward, because they have no Databank source.

Admin → FDRS Tools → Sync (`/admin/fdrs-tools#sync`) has three sub-tabs: **Data and documents** (`#sync-data`) runs the data sync, **Documents Verification** (`#sync-verification`, alias `#documents`) scans document URLs, and **Resources** (`#sync-resources`, alias `#resources`) compares the global FDRS catalog with Manage Resources on this server and copies every type: Everyone Counts, analysis, document guides, frontend videos, and video guides. The resource sync writes the database and storage of the server you are signed in to. A file or cover already in storage is kept. A missing file is downloaded, and a missing cover is generated. Resources that exist only in Databank stay.

Admin → FDRS Tools → Embeds (`/admin/fdrs-tools#embeds`) shows the five dashboard types the FDRS frontend requests from `/api/embeddedcontent` (`UNIFIED-PLANNING`, `OVERVIEW-INTERNATIONAL`, `GLOBAL-INITIATIVES`, `OCAC`, `BOCA`) in two columns: **Databank** (the Embed Content rows whose page slot matches) and **Original API** (what the legacy data API serves, read live). The side marked "Live on the website" is the source in use. Website uses switches it per page. Databank can only be chosen when the page has an active embed. A page with none lists the visuals that active plugins offer (`get_embed_visuals`) with a Create button, or an address can be added by hand (an embed with the same address and no other page is reused, never duplicated). "Copy to Databank" creates the embeds the original API serves for that page, and "Copy missing from original" does it for every page with none. The three older types default to Databank. `OCAC` and `BOCA` default to the Original API, so creating an embed does not change the website until the page is switched. A page switched to Databank with no active embed is answered by the original API.

## Configuration

| Key | Purpose |
|---|---|
| `FDRS_DATA_API_KEY` | Key for the legacy data API used for sync and for the public passthrough routes |
| `FDRS_DATA_API_BASE` | Base URL of that API (defaults to the legacy host; must not point at this app) |
| `IFRC_EXCHANGE_RATE_API_KEY` | Exchange rates for currency conversion |

A nightly job (`fdrs_public_export_snapshot`, 04:15 UTC) rebuilds the public CSV and Excel export. UPR is an optional dependency (`get_optional_plugins()`).

## How to test

From `Backoffice/`:

```powershell
python scripts/ci/check_plugin_contract.py --plugin fdrs
python -m pytest plugins/fdrs/tests --no-cov
```

Then activate the plugin, open the settings page as an admin, and open Data Explorer → Disaggregation Analysis.
