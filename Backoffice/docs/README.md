# Documentation

This section helps you use the Humanitarian Databank Backoffice.

## Getting started

- [Getting started](getting-started/README.md)
- [Start here](getting-started/start-here.md)
- [How the platform works](getting-started/how-it-works.md)
- [Glossary](getting-started/glossary.md)
- [Account settings](getting-started/account-settings.md)

## In-app admin tools (feature overview)

Administrator capabilities are described screen-by-screen (where they live, who can open them, and what each area does) in **[In-app admin features](in-app-admin-features.md)** — the same structure as the former API-only summary, extended to the whole Admin Panel (General, User Management, Form & Data, Website, Reference Data, Analytics & Monitoring, AI System), plus focal-point cross-links.

## Setup & configuration

Detailed setup for optional features and production:

- [Setup & configuration index](setup/README.md)
- [LibreTranslate](setup/libretranslate.md) – Optional translation service
- [AI chat and RAG](setup/ai-configuration.md) – AI chatbot and document search
- [API keys and permissions](setup/api-keys-and-permissions.md) – Capabilities, data scope, legacy key migration
- [Security](setup/security.md) – SECRET_KEY, CORS, rate limiting, deployment checklist
- [Security review and hardening (Sept 2026)](security/backoffice-security-review-2026-09.md) – Findings, fixes per area, rollout checklist, open items

## User guides (by role)

### Admin

- [Add a user](user-guides/admin/add-user.md)
- [Manage users](user-guides/admin/manage-users.md)
- [Role recipes](user-guides/admin/role-recipes.md)
- [Create a form template](user-guides/admin/create-template.md)
- [Edit a template (Form Builder)](user-guides/admin/edit-template.md)
- [Form Builder (advanced)](user-guides/admin/form-builder-advanced.md)
- [Create and manage assignments](user-guides/admin/manage-assignments.md)
- [Assignment lifecycle](user-guides/admin/assignment-lifecycle.md)
- [Run a reporting cycle](user-guides/admin/run-a-reporting-cycle.md)
- [Review and approve submissions](user-guides/admin/review-approve-submissions.md)
- [Public URL submissions](user-guides/admin/public-url-submissions.md)
- [Export and download data](user-guides/admin/export-download-data.md)
- [Exports: how to interpret files](user-guides/admin/exports-how-to-interpret.md)
- [Indicator Bank](user-guides/admin/indicator-bank.md)
- [NLLB translation](user-guides/admin/nllb-translation.md)
- [AI Knowledge Base and embeddings](user-guides/admin/ai-document-library-and-embeddings.md)
- [AI system: security and privacy](user-guides/admin/ai-system-security-and-privacy.md)
- [Supporting documents (Admin)](user-guides/admin/supporting-documents.md)
- [Troubleshooting access (Admin)](user-guides/admin/troubleshooting-access.md)
- [Troubleshooting templates and assignments (Admin)](user-guides/admin/troubleshooting-templates-and-assignments.md)
- [Notifications and communications (Admin)](user-guides/admin/notifications-and-communications.md)

### Focal point

- [View your assignments](user-guides/focal-point/view-assignments.md)
- [Submit Form Data](user-guides/focal-point/submit-data.md)
- [Submission Status](user-guides/common/submission-statuses-and-permissions.md)
- [Getting help](user-guides/common/getting-help.md)
- [Troubleshooting](user-guides/focal-point/troubleshooting.md)
- [Quality Index](user-guides/focal-point/data-quality-index.md)
- [AI Chatbot](user-guides/common/ai-chatbot.md)
- [AI Use Policy](user-guides/common/ai-use-policy.md)

### Data Reporting

- [Data Guidance, Unified Planning and Reporting (UPR)](data-reporting/data-guidance-upr.md)
- [Data Guidance, Participating National Societies (UPR)](data-reporting/data-guidance-upr-pns.md)
- [Data Guidance, FDRS](data-reporting/data-guidance-fdrs.md)
- [Data Guidance, Global Award](data-reporting/data-guidance-global-award.md)
- [Supporting documents (Focal point)](data-reporting/supporting-documents.md)
- [Data handling and privacy](data-reporting/data-handling-and-privacy.md)

### Common (admin-only or shared reference)

- [Data governance: how the system supports it](user-guides/common/data-governance.md)

## Language

Documentation is shown in the language selected in **Account settings**. Supported guide languages include **English**, **French**, **Spanish**, **Arabic**, and **Russian**. If a page is not yet translated, the English version is shown.

## Public integrations (ChatGPT plugin)

- [ChatGPT plugin configuration](public/chatgpt-plugin/README.md) — plugin package, skill, and MCP connection for the shareable ChatGPT assistant (`/gpt` short link)
- [Public terms of use](public/terms.md) and [public support](public/support.md)

## Interactive tours (workflows)

Step-by-step workflows used by the in-app chatbot to power interactive tours:

- [Workflows index](workflows/README.md)
- [Authoring guide](workflows/AUTHORING_GUIDE.md) – How to write and test workflow docs

## Diagrams

- [Diagrams](diagrams/) – Technical diagrams
  - [AI chat: fast path vs long path](diagrams/ai-chat-fast-path-vs-long-path.md)
- [Template versioning & submission identity](template-version-submission-identity.md) – Proposed design for cross-version field identity and deploy-time data remapping

## Engineering runbooks

- **[Runbooks index](runbooks/README.md)** — Incidents & triage (WAF 403), security guardrails (RBAC audit exemptions), deployment (Azure App Service), data (migrations, backup), observability (logs, AI health), mobile API v1, sessions, integrations, frontend CSS/CSP tooling, AI architecture/cost/RAG/indicators (`runbooks/` is organised by subfolders)
