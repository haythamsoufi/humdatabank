# AGENTS.md — Backoffice plugins

Instructions for coding agents creating or changing plugins. Repo-wide rules live in the root [`AGENTS.md`](../../AGENTS.md) and still apply unless this file overrides them. Human and API reference: [`README.md`](README.md). The CI-enforced contract table is in [Plugin contract (enforced)](README.md#plugin-contract-enforced).

This file applies to `Backoffice/plugins/**`. Also follow it when you touch the loader (`Backoffice/app/plugins/`), the starter (`Backoffice/app/sample_plugin_package/`), or `Backoffice/scripts/ci/check_plugin_contract.py`.

Do not report plugin work as done until every verify step below has passed.

## What a plugin is

A plugin is a folder under `Backoffice/plugins/<plugin_id>/` with a `plugin.py` that subclasses `BasePlugin` (`Backoffice/app/plugins/base.py`). `PluginManager` discovers it at startup. Core code must not import `plugins.*`; add a hook on `BasePlugin` instead.

Plugins ship in the image. There is no ZIP upload. After adding a folder, register the id in `BUNDLED_PLUGIN_IDS` in [`metadata.py`](metadata.py). Add it to `FIRST_PARTY_PLUGIN_IDS` only when it is first-party.

Plugins are **inactive by default**. Blueprints register at application start; inactive plugins answer 404. A **new** plugin's routes 404 until you restart the dev server. Activate it in Admin → Plugins (System Manager).

`Backoffice/app/plugins/` is the loader. Do not put plugin packages there.

## Create a plugin

1. **Copy the starter.** Copy `Backoffice/app/sample_plugin_package/` to `Backoffice/plugins/<plugin_id>/` and rename. Do not hand-roll the skeleton. `plugin_id` matches `^[a-z][a-z0-9_]{0,63}$` and equals the folder name, `plugin.json` `plugin_id`, and `plugin.py` `plugin_id`.
2. **Build the settings page first.** `GET /admin/plugins/<plugin_id>/settings` must exist even when there is nothing to configure (status, version, info card). Guard it with `plugin_admin_route_wrapper(...)` or `@admin_permission_required_any(PLUGIN_MANAGE_PERMISSION, <your permission>)`. `login_required` alone is not enough. Template `templates/settings.html` extends `core/layout.html`, uses the `page_header` macro with Admin → Plugins breadcrumbs, and includes `plugins/_plugin_info_card.html`. Render it as `plugins/<plugin_id>/settings.html` with `plugin_info=settings_plugin_info(PLUGIN_ID)`. Reference: [`global_award/`](global_award/).
3. **Manifest.** `plugin.json` has `plugin_id`, `name`, `display_name`, `version` (semver), `description`, `author`, `license`. `plugin_id` and `version` match `plugin.py`. Bump both together. `get_blueprint()` returns the blueprint that holds the settings routes. `get_settings()` returns a plain dict.
4. **Register.** Add the id to `BUNDLED_PLUGIN_IDS`.
5. **README and tests.** `README.md` is 200+ characters: purpose, permissions, settings, config, how to test. Tests live in `plugins/<id>/tests/test_*.py` (or `tests/unit/test_plugins/test_<id>*.py`) and cover at least: the plugin class loads, the settings page renders for an admin, anonymous users are denied.
6. **Permissions.** New permissions and roles come from `get_seed_permissions()` / `get_seed_roles()`. Do not edit core RBAC files.
7. **Files.** A deploy rebuilds the container, so `instance/`, `UPLOAD_FOLDER`, and the plugin folder are wiped. Durable files use `plugin_storage(PLUGIN_ID)` from `app.services.platform.plugin_storage`. Throwaway files use `plugin_scratch_dir(PLUGIN_ID, ...)`. Reference: [`global_award/importer/files.py`](global_award/importer/files.py).

Admin-only tools set `get_field_types()` to `[]`. First-party author metadata comes from `metadata.py` via `settings_plugin_info()`; do not hardcode it.

## Never

- Add a route without an auth decorator. Public routes need a reasoned entry in `INTENTIONALLY_UNGUARDED` (`tests/unit/test_plugins/test_plugin_route_access.py`).
- Put a permission (`permission_required`, an admin or Data Explorer permission) on a static route whose files `get_entry_form_assets()` returns. Focal points load those files, so the route is `login_required` only (`test_plugin_entry_form_asset_access.py`). Keep admin-only data behind its own endpoint.
- Import `plugins.*` from `app/` core code (`test_core_plugin_boundary.py`). The ratchet baseline may only shrink.
- Write files under `current_app.instance_path`, `UPLOAD_FOLDER` / `TEMP_FOLDER`, or via `app.utils.files.file_paths.get_*_upload_path` / `resolve_plugin_file`.
- Add an entry to `EXEMPT` in `scripts/ci/check_plugin_contract.py`. Fix the plugin. The list may only shrink.
- Weaken, skip, or delete a contract check or test to make CI pass.
- Use inline `<script>` / `onclick`, `|safe` on request or DB data, or log/return API keys. Secrets go through `secret_paths` / `redact_secrets`.
- Use a bare top-level import of another module in the same plugin. Use package-relative or `plugins.<id>...` imports (`test_plugin_hook_isolation.py`).
- Edit `output.css`. After adding Tailwind classes, run `npm run build:css` from `Backoffice/`.

## Entry-form scripts

A script returned by `get_entry_form_assets()` runs inside the core entry form. Rely only on the names listed in [`README.md`](README.md#entry-form-scripts). `tests/js/plugins/entry-form-contract.test.js` fails when core changes one of them; change the test, the plugin, and that list together.

- Every user-visible literal goes through `window.t('...')` and is listed in `app/templates/core/_js_i18n_strings.html`.
- A plugin check that must hold on submit lives in `save_entry_extras()`. A script may warn earlier; the server is the check.
- Plugins that create template fields store the data type on `FormItem.item_type` and set `type` to the same value (`app.models.item_types.canonical_field_type`). Put a standard indicator on `indicator_bank_id` when the measurement type matches.

## Secrets and settings writes

Pass `secret_paths` to `BasePluginRoutes`. Never log a request URL that carries a key; use `safe_request_error()`. A plugin that persists configuration through its own route must call `audit_plugin_settings_change(...)` from `app/plugins/plugin_utils.py`.

`PLUGIN_SECRETS_KEY` is required in production and staging once any plugin holds a secret. Do not rotate it as part of a plugin change.

## Schema changes

Plugin models still need an Alembic revision in `Backoffice/migrations/`. Follow the root `AGENTS.md` migration rules (single head, migration policy).

## Verify before finishing

From `Backoffice/`:

```powershell
python scripts/ci/check_plugin_contract.py --plugin <plugin_id>
python -m pytest tests/unit/test_plugins/test_plugin_contract.py tests/unit/test_plugins/test_plugin_route_access.py tests/unit/test_plugins/test_plugin_entry_form_asset_access.py tests/unit/test_plugins/test_first_party_plugins.py plugins/<plugin_id>/tests --no-cov
```

Then in the browser:

1. Restart the dev server (new plugin routes 404 until restart).
2. Open `http://127.0.0.1:5000/login` and use **Act as Admin** (or System Manager if you need to activate).
3. Activate the plugin in Admin → Plugins if it is new.
4. Open `http://127.0.0.1:5000/admin/plugins/<plugin_id>/settings`. The settings (gear) button in the plugin list must appear. The page must render without console errors.
5. Exercise the plugin's own screens the way a user would.

When you open a PR, tick the plugin checklist in [`.github/PULL_REQUEST_TEMPLATE.md`](../../.github/PULL_REQUEST_TEMPLATE.md).

## CI

| Workflow | What it gates |
|---|---|
| `Plugin contract` | Static contract on every PR/push to `main`/`develop`. Required status check. |
| `Backoffice CI` | Plugin changes always include the contract, route-access, entry-form asset, and first-party plugin tests. |
| `CodeQL` | Required status check on `main`. |

Local static check for every plugin: `python scripts/ci/check_plugin_contract.py` from `Backoffice/`.
