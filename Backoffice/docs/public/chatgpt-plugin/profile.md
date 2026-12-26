# ChatGPT plugin listing (IFRC Network Databank)

Copy these into the plugin listing. Limits below are the public-submission caps.

## Developer

The listing publisher is the verified individual account name: `haytham soufi`.

## Display name (max 30 characters)

**IFRC Network Databank**

## Short description (max 30 characters)

```
FDRS and UPR public data
```

Alternative:

```
Public FDRS stats and plans
```

## Long description

```
Explore IFRC public FDRS annual statistics and UPR (Unified Planning & Reporting): indicator trends, country comparisons, funding and key National Society figures, plus cited Unified Plan and report excerpts. Official public data and documents from databank.ifrc.org. Private submissions and internal-only documents are excluded.
```

## Starter prompts (max 3, 128 characters each)

ChatGPT plugin listings allow up to **3** starter prompts. Use the recommended set:

| # | Domain | Prompt |
|---|--------|--------|
| 1 | **FDRS** | How many volunteers were reported globally each year? Show the trend. |
| 2 | **UPR documents** | Summarize the strategic focus areas in Syria’s Unified Plan 2026. |
| 3 | **UPR documents** | Which countries mention migration activities in their 2026 Unified Plans? Summarize by country with citations. |

### Extra prompts for testing (not listing starters)

| Domain | Prompt |
|--------|--------|
| **FDRS** | Compare paid staff in Kenya and Bangladesh for the latest annual period. |
| **FDRS** | Top 10 countries by number of volunteers in Annual 2023 |
| **Coverage** | How many countries submitted FDRS data, across all years? |
| **UPR documents** | How many countries have a public Unified Plan for 2026? |

Use literal country/year values (e.g. Syria, 2026).

---

## Capabilities blurb (website, share card, `/gpt` landing copy)

> The **IFRC Network Databank assistant** answers questions from **public** Federation data in two complementary programmes:
>
> - **FDRS** — annual National Society statistics (volunteers, staff, branches, people reached, income/expenditure, and related KPIs).
> - **UPR** — Unified Planning & Reporting: **numeric** plan/report indicators (key NS figures, funding, impact metrics) and **documents** (Unified Country Plans, Unified Country Reports, strategic priorities) when marked public in the Knowledge Base.
>
> Ask for global trends, country comparisons, indicator definitions, funding figures, or cited plan/report summaries. Source: [databank.ifrc.org](https://databank.ifrc.org). Private submissions and internal-only documents are excluded.

---

## Listing URLs

| Field | URL |
|-------|-----|
| Website | `https://databank.ifrc.org` |
| Support | `https://databank.ifrc.org/support` |
| Privacy | `https://databank.ifrc.org/privacy` |
| Terms | `https://databank.ifrc.org/terms` |

## What *not* to promise

- Non-public NS submissions or full PDF downloads
- Real-time emergency operations data
- Logged-in Backoffice / focal-point workflows
- Complete coverage for every country, plan year, or document (depends on public reporting and `is_public` documents)
