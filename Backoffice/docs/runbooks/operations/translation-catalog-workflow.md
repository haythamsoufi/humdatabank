# Translation catalog workflow

Who does what, in the order it happens. Run every command from `Backoffice/`.

## How the catalog reaches users

- `translations/messages.pot` decides **which msgids exist**. It is produced by `pybabel extract` from `app/**.py`, `plugins/**.py` and the Jinja templates (`config/babel.cfg`). JavaScript is not scanned: `window.t('...')` literals are listed in `app/templates/core/_js_i18n_strings.html`.
- The **translated text** lives in the database table `translation_string`. At container boot `entrypoint.sh` runs `flask translations compile-catalog`, which rebuilds every locale's `.po`/`.mo` from the `.pot` plus the database. Local `python run.py` compiles `.mo` from the same table, including unreviewed rows, without rewriting the git-tracked `.po` files. The committed `.po` files are only the fallback for msgids that have no database row, and the starting point for a fresh database.
- Consequence: a new msgid reaches the running application only after the `.pot`/`.po` files are regenerated and committed; a translation entered in the admin grid or the in-context review tool is stored in the database, not in git. The manage page compares the database with both the `.pot` and the current source. A string that is still in the source stays on the grid and cannot be deleted when the `.pot` is behind the code. **Remove all** deletes only strings that are absent from both.

## Developer: after adding or changing `_()` strings

1. `python scripts/i18n/extract_update_translations.py --purge-obsolete` (add `--compile` to build the `.mo` files too). New msgids are added untranslated to every locale (English is filled with the msgid), and msgids that no longer exist in the sources are removed instead of being kept as `#~` entries. The script uses `--no-fuzzy-matching`, so no fuzzy guesses are created.
2. `python scripts/i18n/translation_coverage.py` shows percent translated per locale (fuzzy and empty entries do not count; English is the source locale).
3. `python scripts/ci/check_translations_current.py` must pass before you open the PR. It checks:
   - the committed `.pot` contains every msgid found in the sources;
   - every `.po` parses and compiles;
   - placeholders (`%(name)s`, `%s`, `%d`, `{name}`/`{}` for brace-format entries) match between msgid and msgstr;
   - HTML tags in the msgid are present in the msgstr, and the msgstr adds none;
   - no msgstr contains `<script`, `<iframe`, `<object`, `<embed`, `javascript:` or an `on<event>=` attribute (translated text is trusted markup application-wide);
   - coverage per locale against `TRANSLATION_MIN_COVERAGE` (default `60`), as a **warning**.
4. Known pre-existing content problems are tracked in `scripts/ci/translation_content_baseline.txt` and tolerated; any new problem fails. After a translator fixes an entry, delete its line (or regenerate with `python scripts/ci/check_translations_current.py --write-baseline` after checking the diff only removes lines).

To make low coverage fail the build, set `TRANSLATION_COVERAGE_ENFORCE=1` (and optionally `TRANSLATION_MIN_COVERAGE`) in the CI job once the product owner has chosen the threshold.

## Translators

Translate in `/admin/translations/manage` (grid), `/admin/translations/quality` (glossary, inbox) or in context with the Translate button (needs the Translator role for the language). Keep placeholders such as `%(name)s` exactly as in English and do not translate their names. Approved human translations are protected from machine overwrites. Machine translation is available through the auto-translate tool; its output is a product decision, not something to run unattended.

## JavaScript strings

- User-facing text in `app/static/js/**` goes through `window.t('literal')` or `window.tf('Text %(name)s', { name: value })`, and each literal is added to `core/_js_i18n_strings.html` (the guard test fails when one is missing).
- The page inlines only the msgids listed in `_js_i18n_strings.html` (and other strings those call sites can request), not the whole catalog. `filter_js_catalog(..., anchored=...)` in `app/templating/template_context.py` does this. Anchored strings are included even when they are longer than `JS_CATALOG_MAX_LEN` (200). If the anchor file cannot be read, the old length filter is the fallback. A missing msgid still returns the English source.
- Developer-only error strings (`new Error('HTTP 500')`, CSRF/IndexedDB/formula parser messages) are intentionally left in English; the list is `DEVELOPER_ONLY_ERROR_STRING_FILES` in `tests/unit/test_templates/test_frontend_guards.py`.

## Coverage snapshot (2026-12-06, after refresh)

| Locale | Active msgids | Translated | Coverage |
|---|---|---|---|
| ar | 8401 | 5804 | 69.1% |
| es | 8401 | 5804 | 69.1% |
| fr | 8401 | 6175 | 73.5% |
| ru | 8401 | 5804 | 69.1% |
| hi | 8401 | 1175 | 14.0% |
| zh | 8401 | 1211 | 14.4% |
| en | 8401 | source | 100% |

The 949 msgids added since the previous extraction (mostly the frontend remediation: new template wrappers and the JS anchors) are untranslated everywhere except English. Hindi and Chinese were never translated at scale; closing them is a content decision (human translation, machine translation with review, or accepting English fallback).
