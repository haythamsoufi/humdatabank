# Global Award activation split: design review

**Date:** 18 Dec 2026  
**Scope:** how the Cross-cutting activation split sits on the core entry form, how far it changes core, and what core should offer so it stops being a special case.

## What the feature does

When a National Society answers yes to "any Pillar 1A activations this quarter", each cross-cutting indicator is entered as an overall figure, a non-activation figure and one figure per named activation. Counts must add up to the overall before the form can be submitted.

## How it is built

| Piece | Where | Core involvement |
|---|---|---|
| Yes/no, activation names (a repeat section), hidden breakdown item | Importer (`importer/apply.py`, `_upsert_activations`) | Ordinary form items and a repeat section. Marked with `entry_style` / `entry_render` / `entry_key` config. |
| Cloning each matrix once per activation, sum warnings | `static/js/activations.js`, loaded by `get_entry_form_assets()` on this template only | Reads core markup (listed in `plugins/README.md`, "Entry-form scripts"). |
| Figures saved | One JSON object in the hidden `activation_store` textarea item | Core saves it as a text answer. |
| Submit check | `activations.py`, called from `save_entry_extras()` | Existing hook. Runs on `submit`, `send_for_review`, `submit_page`. |

## How far it modifies core

The plugin adds no core route, model, migration or template branch. It uses three hooks core already had. The core files changed while building it are all generic fixes, and each helps any repeat section or matrix:

- `repeat-sections.js`: a new entry takes the highest instance number plus one (deleting a middle entry used to hand out a number already in use); restoring saved entries is one call per saved instance with no loop (the loop could never end and held the form on the loading skeleton); gaps left by deleted entries are not refilled.
- `layout.js`: a repeat section is not laid out a second time, which used to clone every field back into the section.
- `matrix-handler.js`: `initializeMatrixContainer(container)` returns a promise, so a script that adds a matrix after load can wait for its restore.
- `dynamic-rows.js`: row helpers find their own `.matrix-container` instead of the first node with that field id.
- `base.py`: the asset-hook docstring now says the route must be `login_required` only, and a CI test enforces it.

`activations.js` itself is the cost: about 650 lines that copy the matrix markup and rewrite ids, and so depend on core's DOM and on its matrix module's restore order.

## Verdict

Acceptable as a first version, not as the long-term design. It keeps core untouched and ships. Its weak point is where the data ends up: the overall figure is normal data, but the per-activation figures exist only inside one JSON text item.

Consequences that follow from that, in order of weight:

1. **Reports cannot read the breakdown.** The Data Explorer, completion rate, field history and the API see no per-activation figures. Nothing in the repository reads the `activation_store` item. The form export code lists every non-archived item of a section (`routes/forms/export.py`), so the hidden item is a candidate for appearing in exports as a question whose answer is JSON. I did not generate an export file to confirm how it looks.
2. **It depends on JavaScript to save.** Without the script the overall still saves, but the breakdown is not captured. The server now says so on submit (a "reload the page" message), so it fails visibly, but a draft saved without the script holds no breakdown.
3. **The client reimplements matrix behaviour.** The clones need the matrix module's restore to finish before their cells are trustworthy. The script has a timeout for that, but the dependency remains.

## Options

| | Change | Data in reports | Core change | User sees |
|---|---|---|---|---|
| A. Keep | Nothing | No | None | What they see today |
| B. Items inside the repeat section | The importer adds a copy of each cross-cutting indicator inside the Activations repeat section. Core already stores, restores, exports and validates repeat-section data. The sum check moves to `save_entry_extras()` reading the posted entries. | Yes, as repeat data | None | Per-activation figures are entered in each activation's entry, not under each indicator |
| C. Per-entry fields in core | A repeat section can mark items as "show once per entry, placed under another section". Core renders and stores them as repeat data. | Yes | Yes, medium | The same layout as today |

**Recommendation:** if the activation split is a permanent part of the award, build C, which removes the cloning script and the JSON item and keeps the layout. If reports need the figures before that, do B first: it needs no core change and gives first-class data at the cost of a different layout. Keep A only while nobody needs the breakdown outside the form.

## Core features worth adding, by value

1. **Per-entry fields (option C).** The only one that removes the structural problem.
2. **An "internal item" flag** (`config.internal: true`): saved with the form, but left out of export, PDF, completion, field history and AI summaries. Needed today by `activation_store` whatever option is chosen, and by any plugin that keeps working state in a form item.
3. **Repeat-section config for the add button label and entry label.** The script now rewrites a `<span>` in core markup to say "Add activation". A config value removes that dependency. The label would need a translation route, which is why it has not been done as a quick change.
4. **Lifecycle events from core** (`entry-form:repeat-entry-added`, `…-removed`, `entry-form:matrix-ready`). The script uses a MutationObserver, three timed re-runs and a debounce to learn the same things. Events would replace those.
5. **A server hook that runs after the form is processed**, with the normalised saved data. `save_entry_extras()` runs before processing, so a check can only read the posted fields, as `activations.py` does.

None of these is needed to run the form correctly today.

## Risks reviewed on 18 Dec

| Risk | Status |
|---|---|
| The server trusted the browser's activation list and figures | The list is now read from the posted repeat entries (what core saves). Figures filed under an activation that is not in that list are ignored. The figures themselves still come from the posted store, which is also what is saved, so what is checked is what is stored. |
| A missing script gave a misleading "list each activation" message | A submit with figures but no breakdown now says to reload the page. A save is never blocked. |
| Messages were English only | Script and server messages go through `window.t` / `gettext`. The six script msgids are in `_js_i18n_strings.html`. The catalogues need the usual extract and translate run before they show in other languages. |
| No test posted through the server check | `plugins/global_award/tests/test_activation_submit.py` runs the check on a stored template and a posted form. |
| A core refactor could silently break the script | `tests/js/plugins/entry-form-contract.test.js` pins the names the script uses. |
| Slow load | Measured at 1.3 s first byte and 3.8 s load with nothing else running; the slow runs coincided with test runs on the same database. |

## What was done on 19 Dec

- **Exports.** Three core hooks were added, all optional and generic: `get_export_hidden_item_ids()` (items an export leaves out), `get_export_blocks()` (tables a plugin adds at the end of the PDF and Excel export) and `after_entry_save()` (runs after a successful save, in the same transaction). The plugin hides the breakdown store item and adds an "Activation breakdown" table: per indicator, the overall, the non-activation figures and each saved activation's figures. Figures filed under an activation that is not a saved entry are left out.
- **Stale figures.** When the saved answer is no, the store is emptied, by the browser on the page and by the server after the save.
- **Translations.** The catalogues were regenerated. The new msgids have no translation yet, so other languages show the English text until they are translated.
- **Data API and Data Explorer.** Two more generic hooks: `get_api_hidden_item_ids()` (items `/api/v1/data` leaves out of `data` and `form_items`) and `get_api_data_tables(scope)` (tables added to the authenticated response, filtered by the request's template, submission, assignment, country, period and item). The plugin hides the store item and adds `activation_breakdown`: one row per report, indicator and slice. Public callers do not receive it. The Explorer Activations subtab lists the same split. Logframe and country totals still use the overall figure.

## Still open

- The per-activation figures still live only inside the JSON store item. Field history records that item as one text answer, and completion rates still count it. Option C (or B) is still the way to make the figures ordinary data.
- The translations for the new msgids are not yet written.
