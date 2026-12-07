# Form item data types + standard-indicator link — handoff (2026-12-05)

**Status:** Open — implementation is in the working tree, **not committed**  
**Branch:** `main` (dirty; mix of this work and unrelated UPR/plugin/CSS)  
**Local DB:** `hum_databank` already upgraded to Alembic head `data_type_form_items`  
**Audience:** next agent continuing form-builder item types / indicator linking  
**Do not** re-open the old “indicator vs question item type” design unless the user asks. That split is gone.

---

## 1. What this work is

`form_item.item_type` is now the **data type** (`number`, `yesno`, `percentage`, …) or a structural kind (`matrix`, `document_field`, `image`, `plugin_*`). A standard indicator is an optional `indicator_bank_id` on any item that holds data.

There is **no user-visible item type “indicator”**. Former indicator rows are Number / Yes-No / Percentage / etc. with a bank link. Reporting options (default value, disaggregation, age groups, indirect reach, disability) belong to a linked field whose type the indicator widget can render.

Later follow-ups in this same uncommitted work:

1. Link UI moved out of the item-modal body into a **separate overlay**.
2. “Use indicator name” / “Use indicator description” **bind** to the bank (live), they do not copy text.
3. When bound, the text boxes are **read-only**; the buttons are pill toggles (off = outline + link icon, on = solid teal + check).

---

## 2. How to resume (paste into next chat)

```text
Continue from docs/handovers/2026-12-05-form-item-data-types-indicator-link.md.

The data-type-first form items and standard-indicator overlay/bind UI are implemented
but uncommitted. Working tree also has unrelated UPR/plugin/CSS dirt — only touch
files for the task I give you. Do not commit unless I ask.

Do not reintroduce an "indicator" item type. Overlay stays last child of
#item-modal-form with data-fb-keep-enabled; never Utils.hideElement on it.
```

---

## 3. Working tree caution

`git status` on `main` is large. **This feature is not the only dirty work.** Diff carefully before any commit.

Treat as **this feature** (non-exhaustive):

| Path | Role |
|------|------|
| `Backoffice/app/models/item_types.py` | Vocabulary, `can_link_indicator`, `bank_link_compatible`, `widget_family_of` |
| `Backoffice/migrations/versions/data_type_form_items.py` | Rewrites legacy `indicator`/`question` `item_type` onto the data type |
| `Backoffice/scripts/ops/audit_item_types.py` | Read-only audit before the migration |
| `Backoffice/app/static/js/form_builder/modules/items/indicator-link.js` | Overlay + bind toggles + reporting UI |
| `Backoffice/app/templates/forms/form_builder/partials/_item_modal_indicator_link.html` | Overlay markup + bind-button CSS |
| `Backoffice/app/templates/forms/form_builder/partials/_item_modal_indicator_apply.html` | Name/description toggle macros |
| `Backoffice/tests/js/form_builder/indicator-link-reporting.test.js` | Overlay + bind + reporting |
| `Backoffice/tests/unit/test_models/test_item_types.py` | Vocabulary |
| Deleted: `modules/items/indicator.js`, `tests/js/form_builder/indicator-disaggregation-default.test.js` | Old indicator item panel |

Plus the form-builder writers/UI, `FormItem` properties, `processing_service` display, Excel/API/AI call sites, handbook, and related tests listed in `git status` under form builder / form items / item updaters.

Likely **unrelated** (leave alone unless the user points at them): UPR analysis/excel/JS, FDRS currency, global award, PPP, NSD projects, underline-tabs / scroll tab bar, theme/RTL/GO CSS, matrix draft/header JS, notification core.

`app/static/css/output.css` is generated — rebuild with `npm run build:css` from `Backoffice/` after Tailwind class changes. Overlay/toggle styles currently live in a nonce `<style>` on `_item_modal_indicator_link.html` (attribute selectors on `aria-pressed` / `.item-link-bound-field`), so those do **not** need a CSS rebuild.

---

## 4. Architecture (do not regress)

### Vocabulary

`app/models/item_types.py` is canonical.

- Data fields: `SCALAR_ITEM_TYPES`.
- Structural: `matrix`, `document_field`, `image`, `plugin_*`.
- Legacy readers still accept `item_type` `indicator` / `question` (`type` holds the data type).
- `FormItem.data_type`, `is_field`, `is_linked_indicator`, `widget_family`.
- `is_indicator` / `is_question` are **widget-family shims**, not item kinds.
- `data_type_label`: `yesno` → `Yes / No`.

Entry-form widget keys stay `indicator_ID` / `question_ID`. Unifying those names is **out of scope**.

### Overlay (must stay inside the item form)

`#item-indicator-link-modal` is the **last child of `#item-modal-form`** so `indicator_bank_id`, reporting fields, and bind flags still POST.

- Panel `#item-indicator-link-panel` has `data-fb-keep-enabled`.
- `HiddenControlsMixin` skips `[data-fb-keep-enabled]` (`hidden-controls.js`).
- Open/close **only** toggles `hidden` / `flex`. **Never** `Utils.hideElement` — that would disable nested named controls and drop them from submit.
- Overlay `z-index: 60`. Lives inside `#item-modal` so the existing focus trap still includes it.
- Escape / `.close-modal` close the overlay first (`IndicatorLink.isOpen` / `.close` in `item-modal.js`).

Open the overlay from `#item-link-open-btn` next to Item Type. When linked, the button is teal and shows the bank name.

### Bind flags (not a copy)

Posted hidden inputs (always present, keep-enabled):

- `use_indicator_name` → `item.config.use_indicator_name`
- `use_indicator_definition` → `item.config.use_indicator_definition`

Saved by `_apply_indicator_text_binding` in `item_updaters.py` **after** `_update_item_config` (and after the optional link). Called from `items.py` on update and from `item_factories.py` on create.

When a flag is on:

- Display uses localized bank name / definition (`processing_service._apply_linked_indicator_text_display`, after translations so it wins).
- Builder list uses `FormItem.uses_indicator_name` in `item_label_content`.
- Stored `label` / `definition` (or `description` for document/matrix/plugin) is a snapshot for NOT NULL / fallback; `label_translations` / definition translations are cleared.
- Modal: field `readOnly`, class `item-link-bound-field`, language button hidden, description checkbox disabled when definition is bound.
- Toggle off (click the pill again) to edit custom text. Typing cannot unbind while read-only.

Populate heuristic (JS only, when the config key is **absent**): if the stored label equals the bank name, start bound. Same for definition. Explicit `false` stays custom even if the text matches.

`_setup_indicator_properties` respects the same flag (`True` → bank, `False` → custom, absent → old “label matches bank name” heuristic).

### Reporting

Only a **linked data field** whose type is in `INDICATOR_WIDGET_DATA_TYPES`. Choice / blank / structural items can still link but get no disaggregation UI. `_apply_indicator_reporting_settings`.

### Link rules

- Notes (`blank`) and `image`: cannot link.
- Data fields: `bank_link_compatible` (measurement type must match).
- Matrix / document / plugin: any bank row; keep their own unit.

---

## 5. UI map

| Control | Where |
|---------|--------|
| Item type picker | Data types only. No “From Indicator Bank” tile. |
| Link indicator | Button next to Item Type → overlay |
| Use indicator name | Next to Question Text / document label / matrix title / plugin label |
| Use indicator description | Next to Description |

Plugin template `base_plugin_builder.html` inlines the buttons (cannot import the Jinja macros easily). English strings there are untranslated, same as the rest of that template.

Builder row icons: **data-type icon** on the label, **link icon** on the “Standard indicator: …” line — not a link icon on the row itself.

---

## 6. Verify locally

Dev server: `http://127.0.0.1:5000`. Playwright MCP isolated Chrome; after JS/CSS/template changes prefer a fresh navigation (logout → Act as System Manager). Admin preset is redirected away from template edit.

1. `/logout` then **Act as System Manager**.
2. `/admin/templates/edit/33`.
3. Edit item **1368** (Number, linked to people-reached KPI).
4. Confirm: Link button shows the bank name; overlay opens from it; **Using indicator name** is on, question text read-only; description toggle is off/outline until clicked.
5. Do not save unless you intend to persist bind flags. Earlier in this work item 1368 was saved then restored.

Vitest (already green this session):

```powershell
cd Backoffice
npx vitest run tests/js/form_builder/indicator-link-reporting.test.js
```

Python (subset run this session; all passed):

```powershell
python -m pytest tests/unit/test_routes/test_form_builder_item_updaters.py::TestApplyIndicatorTextBinding tests/unit/test_models/test_item_types.py tests/unit/test_models/test_form_items_model.py::TestQuestionType::test_uses_indicator_name_requires_link_and_flag tests/unit/test_services/test_form_processing_service.py::TestSetupIndicatorProperties -q
```

Full suite was **not** run at handoff. Pre-existing: `test_validation_message_translations_set` (`fr` not in `SUPPORTED_LANGUAGES`). Pytest `--timeout=` is not installed (exit 4 if you pass it).

PowerShell: no heredoc. Write temp `.py` if you need a multi-line script.

---

## 7. Still open / not requested

- **Commit / PR** — user has not asked.
- **Staging / PROD** `audit_item_types.py` and `data_type_form_items` upgrade. Local only so far. Staging SSH tunnel was unavailable during the original plan. Run the audit before migrating any other environment.
- ~~Handbook paragraph, leftover `.edit-indicator-btn`, AI “linkable kinds”~~ — done in the follow-up review pass (handbook “Form item data types” now covers bound text, link/unlink notice, reporting rules, audit-before-migrate; `item_actions` no longer has an indicator branch; `template_ai_service` writes bind flags and links matrix/document items).
- Follow-up review pass also: UPR extracts read data-type rows, `/api` template payload carries `data_type` + bound text, Excel export writes live bank text for bound items, migration downgrade limited to indicator-widget types, server-side reporting-rule guard.
- P5/P6 from the original plan (drop `type` column, unify entry widget names, disaggregation on unlinked numbers) stay later releases.
- Four unrelated failing tests from earlier in the broader tree — do not mix into this commit.

---

## 8. Quick symbols

| Symbol | File |
|--------|------|
| `can_link_indicator` / `bank_link_compatible` / `widget_family_of` | `app/models/item_types.py` |
| `FormItem.uses_indicator_name` / `uses_indicator_definition` | `app/models/form_items.py` |
| `_apply_optional_indicator_link` | `item_updaters.py` |
| `_apply_indicator_reporting_settings` | `item_updaters.py` |
| `_apply_indicator_text_binding` | `item_updaters.py` |
| `_apply_linked_indicator_text_display` | `processing_service.py` |
| `IndicatorLink` | `modules/items/indicator-link.js` |
| Overlay markup | `_item_modal_indicator_link.html` |
| Bind toggles | `_item_modal_indicator_apply.html` |
| Migration | `migrations/versions/data_type_form_items.py` (`down_revision`: `rename_emergency_operations_monitoring`) |
