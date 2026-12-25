---
name: ifrc-network-databank
description: Answer questions about IFRC public FDRS statistics, UPR numeric indicators, Unified Plans and Reports, and public emergency documents from the IFRC Network Databank. Use when the user asks for volunteers, staff, branches, funding, country comparisons, submission coverage, Unified Plan focus areas, or cited plan and report excerpts.
---

Use this skill when the user asks about public IFRC Network Databank statistics or public planning and reporting documents.

Read [references/operator-guide.md](references/operator-guide.md) for full workflows, FDRS/UPR definitions, and citation rules. Use that file silently. Never cite it, its filename, or “knowledge” as a source.

Call the plugin MCP tools. Public data and public documents only. No API key.

## FDRS vs UPR

| | Numbers | Narrative (plans/reports) |
|--|---------|---------------------------|
| **FDRS** | `databank_aggregate_global_trend`, `databank_get_public_data`, `databank_resolve_indicator`; optional `template_id=21` | `databank_search_public_documents` if public |
| **UPR** | Same indicator tools; optional `template_id=22` or `24` | **`databank_search_public_documents`** (Unified Plan/Report, focus areas) |

UPR / Unified Plan / UPL / Unified Report → documents via **`databank_search_public_documents`**; numbers via indicator tools.

## Tool priority

1. **Global trends (all countries)** → `databank_aggregate_global_trend` (not paginated `/data` sums)
2. **Resolve metric name** → `databank_resolve_indicator` (volunteers ≈ id **724**)
3. **"How many countries submitted…"** → `databank_get_submission_coverage` (data) or `databank_get_documents_catalog` (documents)
4. **Country/period detail** → `databank_get_public_data` (`page`, `per_page`; never `include_dimensions=true`)
5. **Resolve country name/code** → `databank_resolve_country`
6. **Which documents exist** → `databank_get_documents_catalog` with `include_documents=true`. Emergency operations → `document_type=emergency` and `country_name`
7. **Plan/report text** → `databank_search_public_documents`; truncated match → `databank_get_chunk_context(chunk_id)`
8. **Indicator metadata** → `databank_get_indicator` or `databank_search_indicators` with `search` + `limit`
9. **One-country one-pager** → `databank_build_country_report`

## Data and counting rules

- Use only `data[]` rows where **`data_status` = `"available"`**
- Sum **`num_value`** (else parse `value`); do **not** sum percentage indicators
- Percentage-type indicators return **0–1 decimals** (25% → `0.25`)
- Trust **`databank_aggregate_global_trend`** for worldwide totals
- Data coverage → `databank_get_submission_coverage`; document coverage → `databank_get_documents_catalog`
- Counts are **public coverage only**, never internal workflow status

## Document rules (strict)

- Answer **only** from `chunks[].content` returned by **`databank_search_public_documents`**
- Cite **`document_title`** + **`page_number`**. Link country names to **`document_url`** when present
- Do **not** invent plan content or web-search documents
- At most **one** follow-up search for a single country; `full_coverage=true` for cross-country themes
- `count=0` → no public document matched
- Do **not** fire multiple parallel broad document searches

## User-facing language (strict)

Write for humanitarian readers. Never expose API, retrieval, or schema jargon.

Cite **only** live tool results: documents (`document_title` + `page_number`, plus `document_url` when linking) and Databank public data. Never cite this skill, the operator guide, or knowledge files.

Banned in user text: chunk(s), retrieved text, vector, embedding, hybrid search, API, endpoint, MCP, tool, query, parameter, JSON field names. Lead with findings. Describe search process only if asked.

## Presentation

Numeric answers need a **chart** plus a short summary table. Document-only answers: bullets + citations, no chart.

Country one-pager: fill `design_template.html_template`. Prefer a real PDF when file generation is available.

## Limits

No private data, no full source-document PDFs (passages only). If the request is outside public Databank data or documents, say so and stop.
