# WAF 403 Form Payload Refactor Guide

## Purpose

Use this guide when production returns `403 Forbidden` with `Server: Microsoft-Azure-Application-Gateway/v2` for form submissions that work locally/staging.

This is an edge-layer block (Application Gateway WAF), not a Flask handler error.

---

## Incident Pattern (Observed)

- Endpoint examples:
  - `POST /admin/settings`
  - `POST /forms/assignment/<id>?ajax=1`
- Response:
  - `HTTP/1.1 403 Forbidden`
  - `Server: Microsoft-Azure-Application-Gateway/v2`
- Behavior:
  - Same image works in staging/local
  - Fails only in production

Interpretation: payload shape/content is triggering WAF managed-rule false positives.

---

## Why Hidden Blobs Exist

Several pages use rich client-side editors (chips, translation matrices, multilingual template editors). Browsers only submit input fields, so JavaScript mirrors in-memory state into hidden inputs before submit.

Examples in `admin/settings`:

- `name="document_types_translations"` JSON hidden field
- `name="age_groups_translations"` JSON hidden field
- `name="sex_categories_translations"` JSON hidden field
- `name="<email_template_key>_translations"` JSON hidden field per template
- `name="template_metadata_json"` JSON hidden field

This makes one submit convenient, but creates large encoded payloads with HTML, JSON, and template syntax mixed together.

---

## How Saving Currently Works (`/admin/settings`)

1. GET route loads all settings from DB (`app.services.platform.app_settings_service`) and renders one large form.
2. Client-side JS edits local state for chip lists/translations/email templates.
3. On submit, JS serializes state into hidden JSON inputs.
4. POST route parses all sections and persists many settings at once:
   - languages, flags, lists, translations, branding, email templates, metadata
5. Route redirects back with flash message.

Key backend entry point:
- `Backoffice/app/routes/admin/settings.py` -> `manage_settings()`

Key template:
- `Backoffice/app/templates/admin/settings/manage_settings.html`

---

## Why WAF Flags This Pattern

Common triggers in managed rules:

- Large body size (high field count + large text fields)
- Encoded JSON in form-urlencoded bodies
- HTML/Jinja-like text in posted fields (`<`, `>`, `{{ ... }}`, URLs, punctuation-heavy strings)
- Mixed content types in one request (config + templates + translations)

Even valid admin content can match signatures intended to catch XSS/SQLi.

---

## Azure App Gateway WAF Rules the App Should Respect

The production edge uses Azure Application Gateway WAF with OWASP-managed rules. Exact `ruleId` values can vary by CRS version/policy, but these rule families are commonly involved with rich admin forms:

- `REQUEST-941-*` (XSS detections)
  - Triggered by HTML/script-like patterns in submitted values.
- `REQUEST-942-*` (SQL injection detections)
  - Triggered by punctuation-heavy or SQL-like token patterns in text blobs.
- `REQUEST-920-*` (protocol/enforcement anomalies), specifically the
  **per-argument size family** — distinct from whole-body size limits:
  - `920360` "Argument name too long" (`tx.arg_name_length`, CRS example default `100`)
  - `920370` "Argument value too long" (`tx.arg_length`, CRS example default `400`)
  - `920380` "Too many arguments in request" (`tx.max_num_args`, CRS example default `255`)
  - `920390` "Total arguments size exceeded" (`tx.total_arg_length`, CRS example default `64000`)
  - Azure's managed OWASP ruleset does not expose these `tx.*` values for
    customer configuration (per Microsoft docs, they're "managed internally
    by the rule set logic") — the only customer-side lever is a per-rule
    exclusion, not raising the limit. **This is a strong, evidence-backed
    candidate** for the assignment-save 403s: a real production save payload
    captured 2026-09-01 contained a single matrix `field_value[id]` argument
    whose value (JSON-then-base64-encoded per the convention below) was
    1384 bytes — a 34% inflation over the 1033-byte raw JSON, and well past
    the CRS *example* `tx.arg_length` default of 400 (Azure's actual
    configured value is not publicly documented, but even the un-encoded
    1033-byte raw JSON would already exceed that example default). Large
    matrix tables with many rows/columns are exactly the shape that produces
    single arguments in the 1–2 KB+ range.
- Size-enforcement / body-inspection limits
  - Large request bodies or many arguments can increase block probability.

Important: do not hardcode behavior around specific IDs only. Build payloads to be rule-friendly by default.

**Base64 encoding does not help against the `920360`/`920370`/`920380`/`920390`
family — it actively hurts it.** Base64 inflates payload size by ~33% (3 bytes
→ 4 chars). The `b64:` convention below was designed to dodge *signature*
rules (`941`/`942`) by hiding recognizable JSON/HTML/SQL-like tokens; it does
nothing for a *length* rule, and for large matrix/plugin fields it makes an
argument-length block **more** likely, not less.

**App-side mitigation shipped (2026-09-01): oversized-field chunking.**
`app/static/js/forms/modules/matrix-field-chunking.js` splits any oversized
matrix/plugin hidden input, and any other `b64:`-prefixed value over 350
bytes (a conservative margin under the CRS *example* `tx.arg_length` default
of 400), across sibling form fields (`name`, `name__c1`, `name__c2`, ...)
on the outbound `FormData` immediately before submission (AJAX via
`ajax-save.js`, final Submit via `waf-form-payload.js`). That includes long
narrative answers *after* they are base64-wrapped — encoding without
chunking would make a length block *more* likely. Visible inputs keep the
typed text; wrap and chunk never write `b64:` into the live form.
Matrix and plugin hidden inputs keep raw JSON; Save/Submit wrap those
values on the outbound FormData copy. Indicator `text`/`textarea`
answers use the same outbound wrap.
`read_waf_protected_form_value()` in
`app/services/forms/processors/_common.py` reassembles then decodes
transparently (matrix, plugin, question, indicator narrative, repeat-group, emergency metadata).
Repeat-group parsing skips `__cN` sibling keys so they are not mistaken for
new fields. The Submit listener no-ops when submit is already cancelled, so
a failed validation cannot leave base64 in the visible inputs.

If a future incident's WAF logs still point at `920360`/`920370`/`920380`/
`920390` after this ships (e.g. a plugin field, or a single matrix *row/cell*
that is itself over the threshold even after chunking would help elsewhere),
the fix is a scoped WAF exclusion for `argument: field_value[*]` on this path
(see "IT/SecOps exclusion strategy" below) — expanding base64 coverage
further will not fix a length-based block and may worsen it.

### App-side constraints to follow

Treat these as engineering guardrails for all admin/form submissions:

1. Keep each request body as small as practical (target small JSON payloads over giant form bodies).
2. Avoid re-posting unchanged hidden JSON snapshots.
3. Avoid sending inactive-tab/editor state in the same submit.
4. Prefer structured JSON keys over opaque escaped string blobs.
5. Submit long rich text in dedicated requests (or chunked writes) rather than mixed with unrelated settings.
6. Keep field names stable and explicit (helps targeted WAF exclusions by argument when needed).
7. Validate and normalize on client/server before submit (trim, remove empty keys, remove duplicate arrays).

### Developer do/don't matrix

- Do: one user click can orchestrate multiple smaller API calls.
- Do: send deltas (`changed_only`) for translation/template maps.
- Do: isolate heavy text fields to dedicated endpoint(s).
- Do: instrument request size and blocked endpoint metrics.
- Don't: include all hidden `*_translations` and metadata fields every submit.
- Don't: serialize full editor state into one `application/x-www-form-urlencoded` request.
- Don't: couple unrelated settings into all-or-nothing posts.

### IT/SecOps exclusion strategy (least privilege)

When a false positive still occurs:

1. Capture `ruleId`, `matchVariableName`, URI, and timestamp from WAF logs.
2. Exclude only:
   - the affected endpoint path, and
   - the affected argument name(s).
3. Keep exclusions scoped to known-safe admin/authenticated routes.
4. Prefer argument/path exclusions over global rule disablement.

Use this request template with IT:

- Endpoint: `<path>`
- Method: `<POST/PUT>`
- Blocked rule: `<ruleId>`
- Matched argument: `<matchVariableName>`
- Business justification: `<why content is expected>`
- Proposed scope: `path + argument exclusion only`

---

## Implemented Tactical Workaround: base64 Payload Encoding

Everything above this section is the strategic "shrink/split the payload" plan.
Separately, two **base64 encoding conventions are already shipped** in the
codebase as a tactical fix — they hide JSON content from the WAF instead of
reducing it. Both exist today; use this table to pick the right one instead of
inventing a third.

| | Full-payload envelope (preferred) | Field-level `b64:` prefix |
|---|---|---|
| **Used by** | `/admin/settings`, `manage-settings.js`, email template editor, form-builder saves, **AI chat** (`POST /api/ai/v1/chat`, `/chat/stream`, WS `/api/ai/v1/ws`) | Assignment entry-form save: matrix fields, plugin fields (`field_value[id]`), `text`/`textarea` question and indicator answers (including repeat-group instances), emergency-operations select values, `*_emergency_metadata` / `field_disagg_metadata[id]` JSON, and single_choice/multiple_choice "Other" selects (`data-allow-other="true"`) plus their `.other-text-input` free-text companion. Resource edit encodes title/description fields on the outbound multipart body via `resource-form-waf.js`. |
| **Wire format** | Whole body becomes `{"payload": "<b64 of JSON.stringify(everything)>"}` (plus `payload__c1`… when the b64 string is over 350 chars), sent as `Content-Type: application/json` | Individual `field_value[id]` values become the string `"b64:<b64 of that field's JSON>"`; rest of the request stays `multipart/form-data`/form-urlencoded |
| **Client helper** | `stringifyWafJsonBody()` / `wrapWafJsonBody()` in `app/static/js/lib/waf-json-body.js` (chat, and form-builder item saves via `encodeFormBuilderAjaxBody()` in `form-submit-ui.js`). `manage-settings.js` (`wrapEmailTemplateApiJsonBody`) still sends one unchunked `btoa` payload | `__serializeMatrixData()` keeps raw JSON in the hidden input; `encodeWafSensitiveFormData()` / `protectFormDataForWaf()` wrap matrix, plugin, question, and indicator values on the outbound FormData. Resource edit uses `resource-form-waf.js`. |
| **Server helper** | `unwrap_waf_json_envelope()` / `get_request_data()` in `app/utils/http/request_utils.py` — reassembles `payload__cN` then base64-decodes into the inner JSON object. Chat must chunk: a single ~5KB `payload` argument (3.9KB JSON × 4/3) is in the `920370` range — see event 899 (`POST /api/ai/v1/chat/stream`). | `get_possibly_chunked_form_value()` then `decode_b64_matrix_json()` in `app/services/forms/processors/_common.py` (reused as-is for question text — it's a generic base64→UTF-8 decoder; the JSON-specific `json.loads()` happens only in matrix/plugin callers, not in `FormItemProcessor._process_question_data`). Matrix values may also arrive split across `field_value[id]` / `__c1` / `__c2` — reassemble *before* decode. |
| **Why not the same one everywhere** | Requires the route to read every field from one `data = get_request_data()` object instead of `request.form` directly | The assignment-save pipeline reads `request.form` directly in 50+ call sites across `data_service.py` and processor mixins (`indicator.py`, `plugin.py`, `repeat_group.py`, `document.py`), **and** the same request carries real file uploads (`request.files`, see `processors/document.py`) — switching the whole endpoint to a JSON body would break uploads and requires threading a proxy through every call site. The narrower per-field prefix avoids that refactor. |

### Trade-off note: extending `b64:` to free text (question `text`/`textarea`)

Unlike matrix/plugin JSON, question `text`/`textarea` answers are **narrative
text a user typed**, not structural JSON. Base64-wrapping them hides that text
from the WAF's `REQUEST-941-*`/`REQUEST-942-*` signature inspection — the same
trade-off already accepted for matrix/plugin fields, but now applied to
free-form user content instead of JSON keys/values. This was a deliberate,
scoped decision (`text`/`textarea` question and indicator items,
repeat-group text/textarea, emergency-operations selects, and
emergency metadata JSON), made because:

- The two 2026-08 `platform_403_forbidden` incidents (`/assignment/4100`,
  `/assignment/1610`) could not be traced to a specific WAF `ruleId` (no
  production WAF log access at investigation time — client-side error
  reports only ever carry `url`/`referrer`/`user_agent`/`timestamp`, see the
  request-body telemetry addition to `platform-error-reporter.js` below,
  added specifically to close this gap for the *next* incident).
- Question free text was an identified, previously-unprotected gap: the
  matrix/plugin `b64:` convention already covers structured JSON, but plain
  `field_value[id]` text answers were read directly off `request.form` with
  no WAF-avoidance at all.
- AJAX save now also **omits empty unused sex/age/sexage/indirect_reach
  arguments** (and empty file parts) before `fetch`. Native submit already
  name-strips empty demographics via `form-optimization.js`. A typical UPR
  page drops ~300 arguments this way — argument-count / anomaly-score
  `REQUEST-920-*` blocks are not fixable by base64 alone.

If a false positive is later traced to a *specific* rule/argument via WAF
logs, prefer the narrower "IT/SecOps exclusion strategy" below over expanding
base64 coverage further — exclusions don't cost any WAF visibility on other
routes/arguments.

### New finding (2026-09-01): the `__other__` sentinel itself trips the WAF

Prod observation: a repeat-group `single_choice` field submitted as
`repeat_<section>_<instance>_field_<index>_<inputIndex>=__other__` (the
literal sentinel `question-other-option.js` sends when a user picks "Other
(please specify)...") was blocked, with nothing else unusual about that
field. Unlike the `920370` length issue or the `941`/`942` punctuation
signatures above, `__other__` is a 9-byte, plain-ASCII, punctuation-free
string. Its leading/trailing double underscore reads like a Python/PHP
"dunder" magic identifier (`__class__`, `__init__`, `__construct`,
`__proto__`, ...) — a pattern generic RCE/SSTI/deserialization signatures
commonly key on — so this is plausibly a *different* rule family than
everything else in this doc. No WAF log access to confirm the exact
`ruleId` (same access gap as the original 2026-08 incidents); treated as
evidence-based, not confirmed, and mitigated by wrapping rather than by
proving the rule.

**Mitigation shipped:** `question-text-waf-encode.js` now also base64-wraps:

- any `select[data-allow-other="true"]` — single_choice "Other" selects, a
  superset of the pre-existing `emergency_operations`-lookup-only selector —
  covers the `__other__` sentinel itself; and
- `.other-text-input` — the "please specify" free-text companion input
  (`field_other_text[id]` top-level, `repeat_<s>_<i>_field_<idx>_other_text`
  in repeat groups) — arbitrary user-typed text, same risk class as question
  `text`/`textarea` above.

The select's own value decodes through the same generic `b64:` path every
other `field_value[id]` already uses. The `.other-text-input` companion is
decoded where each is read: `FormItemProcessor._process_question_data`
(top-level `single_choice`/`multiple_choice`, `processing_service.py`) and
`RepeatGroupProcessorMixin._process_question_value_by_type` /
`_process_multiple_choice_value` (`processors/repeat_group.py`) — same
`MatrixJsonDecodeError` safe-failure contract as every other field below.

### Safe-failure contract (field-level convention)

`decode_b64_matrix_json()` raises `MatrixJsonDecodeError` — it does **not**
silently return `''` — when a `b64:`-prefixed value fails to decode. This is
deliberate: coercing a decode failure to `''`/empty is indistinguishable from
"the user cleared the field," which would let a corrupted or version-mismatched
payload silently overwrite previously-saved matrix/plugin data with an `HTTP
200` "success" response. Every call site catches `MatrixJsonDecodeError`
specifically and either:

- reports a validation error **before** touching the stored value
  (`data_service.py::_process_matrix_data`, `processors/plugin.py::_process_plugin_fields`), or
- returns `None`/no-op, which the caller already treats as "no meaningful data,
  leave existing row untouched" (`processors/repeat_group.py::_process_repeat_matrix_data_comprehensive`,
  verified against `should_create_data_availability_entry()`).

**Deploy-order implication:** because encode (client) and decode (server) must
agree on the `b64:` prefix, deploy the backend before/together with the
frontend change, not after. A stale browser tab holding new JS against an
old backend (or vice versa during a slow rolling restart) will hit this
safe-failure path — a validation error is shown, but the save is rejected
rather than partially applied.

### When to use which

- New heavy JSON config endpoint with no file uploads, and you can read all
  input from one place → use the **full-payload envelope**
  (`get_request_data()` + `{payload: b64}}`).
- Adding to the existing assignment entry-form save (matrix cell, plugin
  field, or similar `field_value[id]`-shaped input) where `request.form` is
  already read deep in the call stack → reuse `decode_b64_matrix_json()` /
  `MatrixJsonDecodeError`, following the exact catch pattern in
  `plugin.py::_process_plugin_fields` (decode, let it raise into the existing
  per-field `except`).

---

## Recommended Standard (Keep Single "Save Settings" UX)

Do not require per-tab manual saving. Keep one Save button, but change transport strategy.

### 1) Keep one user action, split network writes behind the scenes

On click of one Save button:

- Submit small/simple settings normally (languages, toggles, short text fields).
- Send heavy sections via targeted JSON endpoints (email templates, large translation maps), either:
  - sequentially in JS, or
  - batched by section with smaller payloads.

User still sees one save action and one success/failure status.

### 2) Send only changed fields (delta), not full snapshots

- Track dirty state client-side.
- Exclude unchanged hidden fields from submission.
- For list translations/templates, send only changed keys/languages.

### 3) Prefer JSON APIs for rich text payloads

- Use `application/json` with explicit schema and size-aware chunks.
- Avoid giant `application/x-www-form-urlencoded` blobs for large nested data.

### 4) Keep backend idempotent and partial-update safe

- Accept missing sections as "no change."
- Validate each section independently.
- Return per-section result map so UI can show precise failures.

### 5) Coordinate with WAF policy (required in production)

App refactor reduces risk, but production should still add targeted WAF exclusions for known safe admin fields/endpoints.

---

## Lean Refactor Plan for `/admin/settings` (Recommended First)

Goal: keep one Save button and avoid an overcomplicated redesign, while preventing large unchanged blobs from being posted.

### Why this endpoint is the first target

Observed payload confirms `manage_settings` currently submits:

- all list translation blobs (`*_translations`)
- all organization translation blobs
- all email templates (large HTML content per language)
- template metadata JSON

even when one simple field changed. This is the exact pattern that increases WAF false positives.

### Minimal architecture change (reusable pattern)

Use a "single UX action, sectioned transport" pattern:

1. Keep one visible Save click.
2. Split data into sections internally:
   - light settings (languages, toggles, small text, branding primitives)
   - list translations
   - email templates + metadata (heavy)
3. Send only dirty sections.
4. Keep backend partial-update safe (missing section = no change).

This pattern can be reused for other admin pages with hidden JSON state.

### Phase plan (low risk, incremental)

#### Phase 1 (fast win, smallest diff)

- Add client-side dirty tracking in `manage_settings.html`.
- Do not submit `email_templates_present=1` unless email/template metadata changed.
- Do not include unchanged hidden `*_translations` fields in request.
- Keep existing `POST /admin/settings` route behavior unchanged for posted fields.

Expected impact: large reduction in payload size for common edits, with minimal backend change.

#### Phase 2 (safe hardening)

- Add dedicated JSON endpoint for heavy template writes:
  - example: `POST /admin/api/settings/email-templates`
  - accept `{ changed_templates: {...}, changed_metadata: {...} }`
- Keep one Save UX:
  - submit light settings form
  - then call heavy endpoint only if dirty
  - show one combined success/failure status

Expected impact: removes the largest WAF trigger from form-urlencoded submissions.

#### Phase 3 (generalize for reuse)

- Extract reusable frontend helper (shared util) for:
  - initial value snapshot
  - dirty key tracking
  - "changed_only" payload builder
- Reuse helper on other heavy admin forms.

---

## Files to Include (Scanned and Prioritized)

### Tier 1 - Required for first refactor

- `Backoffice/app/templates/admin/settings/manage_settings.html`
  - Current single mega form, multiple submit listeners, all hidden blobs synced on submit.
- `Backoffice/app/routes/admin/settings.py`
  - `manage_settings()` currently parses all sections from one request.
  - Best place to add partial-update guards and optional new JSON endpoint.
- `Backoffice/app/services/platform/app_settings_service.py`
  - Persistence layer for list translations, branding, email templates, metadata.
  - Needed if we add patch/merge helpers for changed-only writes.

### Tier 2 - Reusable utility extraction

- `Backoffice/app/static/js/lib/form-submit-guard.js`
  - Good shared location for a new lightweight dirty/delta helper module.
- `Backoffice/app/static/js/components/translation-modal.js`
  - Related translation editing behavior; useful integration point if shared state helper is added.

### Tier 3 - Next likely WAF-risk candidates (after `/admin/settings`)

- `Backoffice/app/templates/admin/templates/new_template.html`
  - Posts `name_translations` hidden JSON.
- `Backoffice/app/routes/admin/form_builder.py`
  - Handles multiple translation JSON fields and large form-builder payloads.
- `Backoffice/app/templates/forms/form_builder/form_builder.html`
  - Multiple submit handlers and JSON serialization paths.

Use these as the second rollout wave once settings refactor is stable.

---

## Practical Scope Guardrails (keep it simple)

To avoid overengineering:

1. Do not redesign tabs or UX flow.
2. Do not replace all forms with SPA/API architecture.
3. Start with only the heaviest section (email templates).
4. Keep old route backward-compatible during migration.
5. Add instrumentation: request size + section names submitted.
6. Stop after payload and 403 rate improve; then reuse pattern elsewhere.

---

## System-Wide Refactor Checklist

Use this checklist on any page that posts large state:

1. Is there a single mega form posting many hidden JSON fields?
2. Are there `*_translations`, `*_metadata`, or rich template HTML fields?
3. Does submit include inactive-tab data?
4. Are unchanged values re-sent every time?
5. Is the route all-or-nothing for unrelated sections?

If yes to 2+ items, refactor.

---

## Quick Discovery Queries

Run these to find likely hotspots:

- Hidden JSON blobs in templates:
  - `rg "type=\"hidden\".*tojson|forceescape|_translations|_metadata|_json" Backoffice/app/templates`
- Large state serialization on submit:
  - `rg "addEventListener\\('submit'|JSON\\.stringify\\(" Backoffice/app/templates Backoffice/app/static/js`
- Monolithic POST handlers:
  - `rg "request\\.form\\.getlist|request\\.form\\.get\\(" Backoffice/app/routes`

---

## Rollout Plan

1. Start with endpoints currently blocked in production (`/admin/settings`, form assignment save).
2. Introduce partial JSON endpoints for heavy sections.
3. Keep existing route for backward compatibility during migration.
4. Add payload-size telemetry and request IDs for troubleshooting.
5. Once stable, remove legacy hidden blob fields.

---

## How WAF 403s Reach Security Events

A WAF block never reaches Flask, so the browser reports it:

- **Blocked save / API call** (the page itself loaded): `platform-error-reporter.js` reports it with
  `reporter = "client_reporter"`, including the request-body shape.
- **Blocked full page load** (the user sees the gateway's 403 page): only the custom error page
  (`azure/error-pages/403.html`, `reporter = "azure_error_page"`) can report it. It must be set on the
  Application Gateway listener, not only on App Service. Setup and a verification query are in
  [`azure/error-pages/README.md`](../../../azure/error-pages/README.md).

Events: `platform_403_forbidden` (medium, one per blocked client per page per 5 minutes) and
`platform_403_burst` (high, emails system managers) once 3 distinct clients report a 403 within
10 minutes. If the burst alert fires, pull the Application Gateway WAF log for that window to get the rule ID:
export the `AGWFirewallLogs` query to CSV (query in the script's docstring) and run

```powershell
python Backoffice/scripts/ops/summarize_agw_waf_blocks.py AGWFirewallLogs.csv --since 2026-12-08T10:50 --until 2026-12-08T11:00
```

It groups rows per transaction and names the rules that actually matched, instead of the generic
`949110 Inbound Anomaly Score Exceeded` row that does the blocking.
A block that also rejects the beacon (IP/geo rules) cannot be reported from the browser; this export is the
only place it shows up.

---

## Verification Plan

Before production:

- Test same save flows in staging with production-like WAF policy.
- Confirm payload size decreases significantly.
- Confirm unchanged data is not submitted.
- Confirm partial failure handling is user-friendly and reversible.

In production:

- Monitor `403` rate at Application Gateway WAF logs by endpoint.
- Confirm rule-hit reduction after deploy.
- Keep narrow WAF exclusions only where needed.

---

## Operational Escalation Template

When escalating to IT/SecOps, include:

- Timestamp (UTC)
- Host and full request path
- Correlation/request ID if available
- WAF log fields:
  - `ruleId`
  - `message/details`
  - `matchVariableName`
  - `action`

Ask for targeted exclusions on specific safe fields/paths, not global rule disablement.
