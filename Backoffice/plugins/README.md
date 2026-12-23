# Plugin System Documentation

## Overview

The Humanitarian Databank supports a plugin system that allows developers to extend the application with custom field types, functionality, and integrations.

> **Security notice:** Plugins execute in the host process with full application privileges (database, file system, network, secrets). There is no OS-level sandbox. Only install plugins from trusted sources.

## Plugin contract (enforced)

Plugins are written by different people, teams and AI agents. Everything below is checked automatically; a pull request or push to `main`/`develop` that breaks it fails CI and cannot merge.

**Start from the starter** (`Backoffice/app/sample_plugin_package/`, also `GET /admin/api/plugins/starter/download`). It already satisfies the contract. Do not start from an empty folder.

| # | Rule | Check id | Reference |
|---|---|---|---|
| 1 | Folder name = `plugin_id` = `plugin.json` `plugin_id` (`^[a-z][a-z0-9_]{0,63}$`). | `naming` | |
| 2 | `plugin.json` has `plugin_id`, `name`, `display_name`, `version` (semver), `description`, `author`, `license`; `plugin_id` and `version` equal `plugin.py`. Bump both together. | `manifest` | `global_award/plugin.json` |
| 3 | **Settings page.** `GET /admin/plugins/<plugin_id>/settings` exists, even when the plugin has nothing to configure (show status, version, the info card). Plugin Management only shows the settings button when this URL resolves. | `settings-route` | `global_award/routes.py` |
| 4 | The settings route is guarded: `plugin_admin_route_wrapper(...)` or `@admin_permission_required_any(PLUGIN_MANAGE_PERMISSION, <your permission>)`. Never expose it with `login_required` alone. | `settings-guard` | |
| 5 | `templates/settings.html` extends `core/layout.html`, uses the `page_header` macro with Admin > Plugins breadcrumbs, and includes `plugins/_plugin_info_card.html` (pass `plugin_info=settings_plugin_info(PLUGIN_ID)`). Render it as `plugins/<plugin_id>/settings.html`. | `settings-template` | |
| 6 | `get_blueprint()` returns the blueprint that holds those routes. `get_settings()` returns a plain dict (it feeds the Plugin Management API). Secrets go through `secret_paths` (see below). | runtime test | |
| 7 | Every other route has an auth decorator (`plugin_route_wrapper`, `plugin_admin_route_wrapper`, `login_required`, `permission_required`, ...). Public routes need an entry in `INTENTIONALLY_UNGUARDED` with a reason. | `test_plugin_route_access.py` | |
| 8 | New permissions and roles come from `get_seed_permissions()` / `get_seed_roles()`. Do not edit core RBAC files. | `test_rbac_catalog_completeness.py` | |
| 9 | `README.md` (200+ characters): what the plugin does, permissions, settings, config, how to test. | `readme` | `nsd_projects/README.md` |
| 10 | Tests in `plugins/<id>/tests/test_*.py` (or `tests/unit/test_plugins/test_<id>*.py`): at least the plugin class loads, the settings page renders for an admin, and it is denied to anonymous users. | `tests` | `global_award/tests/` |
| 11 | The id is listed in `BUNDLED_PLUGIN_IDS` in `plugins/metadata.py` (any plugin folder committed to the repo ships with the image). Add it to `FIRST_PARTY_PLUGIN_IDS` only when it is first-party. | `bundled` | `test_first_party_plugins.py` |
| 12 | Core code never imports `plugins.*`. Add an extension point on `BasePlugin` instead. | `test_core_plugin_boundary.py` | |
| 13 | **Files go through core storage.** A deploy rebuilds the container, so `instance/`, `UPLOAD_FOLDER` and the plugin folder are wiped. Durable files (uploads, snapshots, caches worth keeping) use `app.services.platform.plugin_storage.plugin_storage(PLUGIN_ID)` (Azure Blob or `UPLOAD_FOLDER`, category `plugins/<id>`); throwaway files use `plugin_scratch_dir(PLUGIN_ID, ...)`. Never use `current_app.instance_path`, `config["UPLOAD_FOLDER"]` / `["TEMP_FOLDER"]`, or the `get_*_upload_path` helpers in `app.utils.files.file_paths`. | `storage` | `global_award/importer/files.py` |
| 14 | **Entry-form assets load for everyone who can open the form.** A plugin that returns files from `get_entry_form_assets()` serves them from a static route guarded by `login_required` only. A permission on that route (Data Explorer, admin, `permission_required`) gives focal points a 403: the form renders without the plugin's script or stylesheet and nothing says why. Data an admin-only screen needs stays behind its own endpoint, never behind the static route. | `test_plugin_entry_form_asset_access.py` | `fdrs/currency_routes.py` |

### Entry-form scripts

A script returned by `get_entry_form_assets()` runs inside the core entry form. Core exports no API for it, so it works from page markup. These names are what a script may rely on. `tests/js/plugins/entry-form-contract.test.js` fails when core changes one, so change the test, the plugin and this list together.

- **Item and section markers:** `data-entry-style` on an item block (from the item's `entry_style` config), `data-entry-render` and `data-entry-key` on a section container (from `entry_render` / `entry_key`).
- **Repeat sections:** an entry is `.repeat-entry[data-repeat-instance=N]`, N unique within the section and never reused while the page is open. Its fields post as `repeat_<section id>_<N>_field_<item index>[_<input index>]`. A script must wait for the first `.repeat-entry` before it moves or removes the section's own fields, because core builds that entry from them. The add button label is the `<span>` inside `.repeat-add-entry-btn__main`.
- **Matrices:** `.matrix-container[data-field-id]` with `data-matrix-config`, cells as `[data-cell-key]`, and `window.matrixHandler.initializeMatrixContainer(container)` for a container a script added after load. It returns a promise that settles when saved rows are restored. A script must not wait on it without a timeout.
- **Strings:** every literal shown to the user goes through `window.t('...')` and is listed in `app/templates/core/_js_i18n_strings.html`. A server message uses `flask_babel.gettext` with the same msgid.
- **Submit:** buttons are `button[type=submit][name=action]`. Only the actions `submit`, `send_for_review` and `submit_page` move an assignment forward. A plugin check on those actions lives in `save_entry_extras()`, which runs on the server whatever the script did. A script may warn earlier, but the server is the check.
- **Not guaranteed:** the DOM inside an entry's layout rows, CSS classes other than those above, and the order scripts run in.

Plugins that create template fields should store the data type on `FormItem.item_type` (`number`, `text`, `yesno`, ...) and set `type` to the same value. Use `app.models.item_types.canonical_field_type`. Put a standard indicator on `indicator_bank_id` when the measurement type matches. `plugin_*` item types are unchanged. Core does not import plugins; plugins may import `app.models.item_types`.

Also required by repository-wide CI, not by this contract: no inline `<script>` / `onclick` in templates, no `|safe` on request or DB values, `SafeDom` for DOM writes, Tailwind rebuilt (`npm run build:css`) after adding utility classes, Alembic migrations for schema changes (plugin models under `plugins/` still need a migration in `Backoffice/migrations/`).

### Run the checks locally

From `Backoffice/`:

```powershell
python scripts/ci/check_plugin_contract.py                       # static rules, a few seconds, no database
python scripts/ci/check_plugin_contract.py --plugin my_plugin    # one plugin
python -m pytest tests/unit/test_plugins/test_plugin_contract.py tests/unit/test_plugins/test_plugin_route_access.py tests/unit/test_plugins/test_plugin_entry_form_asset_access.py tests/unit/test_plugins/test_first_party_plugins.py --no-cov
```

### What runs in GitHub

| Workflow | Trigger | Gate |
|---|---|---|
| `Plugin contract` (`.github/workflows/plugin-contract.yml`) | every PR to `main`/`develop`, every push to `main`/`develop` | Static contract above; the exemption list may only shrink. Required status check on `main`. |
| `Backoffice CI` (`.github/workflows/backoffice-ci.yml`) | PR / push touching `Backoffice/**` | Code guards, Bandit, then pytest on the changed files. Plugin changes always include `test_plugin_contract.py`, `test_plugin_route_access.py`, `test_plugin_entry_form_asset_access.py` and `test_first_party_plugins.py`. |
| `CodeQL` | PR / push | Required status check on `main`. |

### Exemptions

`EXEMPT` in `scripts/ci/check_plugin_contract.py` lists exceptions (each with a reason). Every bundled plugin now meets the contract, so only the starter template's missing tests remain. It can only shrink: a stale entry fails CI, and the `Plugin contract` workflow rejects any added entry. New plugins comply; they do not get exemptions.

### Instructions for AI agents

Coding agents read [`AGENTS.md`](AGENTS.md) in this folder (and the repo-root [`AGENTS.md`](../../AGENTS.md)). `.cursor/rules/plugin-development.mdc` attaches the same contract in Cursor whenever a file under `Backoffice/plugins/` or `Backoffice/app/plugins/` is touched. An agent creating or changing a plugin must: copy the starter, add the settings page first, run the commands above, and open the settings URL in the browser (log in with the dev "Act as Admin" preset) before reporting the work as done. Activate the plugin in Admin > Plugins and restart the dev server: blueprints register at application start, so a new plugin's routes return 404 until restart.

## Plugin Directory Structure

All plugins must be placed in the `Backoffice/plugins/` directory and follow this structure:

```
Backoffice/plugins/
├── plugin_name/
│   ├── plugin.py              # Main plugin class and field type definitions
│   ├── routes.py              # Plugin-specific routes and API endpoints
│   ├── static/                # Static assets (JS, CSS, images)
│   │   ├── js/               # JavaScript files
│   │   ├── css/              # CSS files
│   │   └── images/           # Image files
│   └── templates/             # HTML templates
│       ├── builder.html       # Form builder configuration template
│       └── field.html         # Entry form field rendering template
```

## Required Files

### 1. `plugin.py`
- Must contain a class that inherits from `BasePlugin`
- Must define custom field types that inherit from `BaseFieldType`
- Must implement all required methods and properties

### 2. `routes.py` (required: holds the settings page, see the contract above)
- The manager only calls `BasePlugin.get_blueprint()` (and `get_additional_blueprints()`). `routes.py` is a convention: bundled plugins expose `create_blueprint()` there and return it from `get_blueprint()`.
- Every route needs an auth decorator (`plugin_route_wrapper`, `plugin_admin_route_wrapper`, `login_required`, `permission_required`, ...). `tests/unit/test_plugins/test_plugin_route_access.py` fails for routes without one unless they are listed there on purpose.

### 3. Static Assets
- **JavaScript files**: Must be in `static/js/` directory
- **CSS files**: Must be in `static/css/` directory
- **Images**: Must be in `static/images/` directory

### 4. Templates
- **`builder.html`**: Configuration interface for form builders
- **`field.html`**: Field rendering for entry forms

## Plugin Configuration

### Form Builder Configuration
```python
def get_form_builder_config(self) -> Dict[str, Any]:
    return {
        'title': 'Field Configuration Title',
        'icon': 'fas fa-icon-name',
        'custom_template': 'plugin_name/builder.html',  # Optional: custom template
        'fields': [
            # Configuration field definitions
        ],
        'validation_rules': True,
        'condition_types': True
    }
```

### Entry Form Configuration
```python
def get_entry_form_config(self) -> Dict[str, Any]:
    return {
        'template': 'plugins/plugin_name/field.html',
        'es_module_path': '/plugins/static/plugin_name/js/field.js',
        'es_module_class': 'JavaScriptClassName',
        'css_files': ['plugin_name/static/css/style.css'],
        'data_attributes': ['data-attr1', 'data-attr2']
    }
```

## File Paths

### Static File URLs
- **JavaScript**: `/plugins/static/plugin_name/js/filename.js`
- **CSS**: `/plugins/static/plugin_name/css/filename.css`
- **Images**: `/plugins/static/plugin_name/images/filename.png`

### Template Paths
- **Builder template**: `plugin_name/builder.html`
- **Field template**: `plugins/plugin_name/field.html`

## Example Plugin

See `interactive_map/` for a complete example plugin implementation.

## Admin feature plugins (org-specific tools)

For **org-specific admin tools** (Data Explorer tabs, custom report pipelines, etc.) that should be removable without editing core app code, use a **plugin** with optional admin hooks on `BasePlugin` — same `plugin.py` entry point as form-field plugins.

- Contract: `Backoffice/app/plugins/base.py` (`BasePlugin`). Hooks consumed by core: `get_field_types()`, `get_blueprint()` / `get_additional_blueprints()`, `get_data_explorer_tabs()`, `get_seed_permissions()`, `get_seed_roles()`, `get_csp_overrides()`, `get_panel_render_context()`, `get_api_endpoints()` (Admin → API Management), `get_embed_visuals()`, `get_assignment_badges()`, `get_national_society_columns()`, `get_entry_form_assets()`, `after_entry_save()`, `get_export_hidden_item_ids()`, `get_export_blocks()`, `get_api_hidden_item_ids()`, `get_api_data_tables()`, `get_documentation_source()`, `register_validation_packs()`, `get_required_plugins()` / `get_optional_plugins()`, and the ones added for decoupling: `get_nav_items()` (sidebar links, shown only while active), `get_scheduled_jobs()` (APScheduler jobs, skipped while inactive), `get_background_job_types()` (`JobTypeSpec` rows on the shared `ai_jobs` runner; specs stay registered while the plugin is inactive so cleanup still runs, and the resume sweep does not start them), `get_ai_tools()` (`AiToolSet` for the AI assistant), `get_list_option_count()` (size of a plugin-owned lookup list, for completion rates) `materialize_document()` (fetch a missing document file), `get_mobile_handlers()` (view functions behind public `/api/mobile/v1/` routes; core keeps the route, rate limit and app-version gate and answers 404 while the plugin is inactive) and `get_matrix_detail_lines()` / `build_matrix_line_verdicts()` (labeled cells and per-cell verdicts for matrix validation). CLI commands live in `plugins/<id>/cli.py` as `register_cli(app)`; they are discovered from the file system (`app/plugins/cli_discovery.py`) so they exist even when plugins are not loaded. `get_admin_menu_items()`, `get_models()` and `get_migrations()` are informational and not consumed.
- Field types may override `normalize_value()` (what is stored; return `None` for display-only fields) and `validate_value()` (return an error message to reject a submission).
- Core must not import from `plugins.*`: `tests/unit/test_plugins/test_core_plugin_boundary.py` holds a ratchet baseline that can only shrink. Add an extension point instead of a new import.
- Discovery: `Backoffice/app/plugins/manager.py` scans `plugins/*/plugin.py`
- Example: `ifrc/` (PPP embeds + P&B Visuals under `ifrc/pb_progress/`)
- FDRS: `fdrs/` (backend-only data-api sync, documents, matrix validation, quality methodology)
- UPR: `upr/` (dashboards, Excel, GO-API documents, AI/RAG document intelligence)

Required file: `plugin.py` with a concrete `BasePlugin` subclass. Set `get_field_types()` to `[]` for admin-only tools. Optional: `routes.py`, `service.py`, `templates/`, `static/`, and tool subfolders.

First-party plugins share author metadata from `plugins/metadata.py` (`Haytham Alsoufi`, `https://github.com/haythamsoufi`). Settings pages should render that via `settings_plugin_info()` rather than hardcoding.

Admin-feature plugins (`is_admin_feature()`) register via the admin-feature blueprint path but are still activation-gated (404 while inactive). Templates are referenced as `plugins/<plugin_id>/...`.

## Lifecycle

| State | Meaning |
|---|---|
| Discovered | Folder under `plugins/` with a loadable `plugin.py`. |
| Installed | `install_plugin` ran; tracked in memory / installation history. |
| Active | Listed in `plugin_data` (`plugin_id=__plugin_lifecycle__`, `active_plugin_ids`); field types, templates and routes are served. |

- Plugins are **inactive by default**. Only IDs in the lifecycle `plugin_data` row are active.
- Every plugin blueprint is registered at application start, whatever its state. A guard returns 404 for plugins that are not active, so activating or deactivating takes effect without a restart.
- A plugin installed after start (upload or **Scan for plugins**) is loaded at once, but its blueprint and any changed view code only appear after a restart. **Reload** re-imports `plugin.py` and keeps the old version if the new one fails to load.
- State is shared between workers through the lifecycle `plugin_data` row; each request compares `updated_at` and reloads when it changed.
- On first boot, if that row is missing and `instance/plugin_states.json` exists, its `active_plugin_ids` are imported once. Each `plugins/*/plugin_config.json` is imported into that plugin’s `plugin_data` row when no row exists yet (existing DB rows are never overwritten).
- Declare plugins that must be active first with `get_required_plugins()`. Activation is refused while a requirement is missing or inactive, and a plugin that others require cannot be deactivated or uninstalled.
- Bundled plugins (`plugins/metadata.py::BUNDLED_PLUGIN_IDS`: their code ships in the repository and core imports it) cannot be uninstalled, because that would delete tracked code. They can be deactivated unless another active plugin requires them. `FIRST_PARTY_PLUGIN_IDS` only drives author metadata.
- `get_optional_plugins()` declares soft dependencies: the plugin works without them, and the management page warns while they are inactive. Required-dependency cycles are logged at load.
- Activation state is re-read from the database at most every `PLUGIN_ACTIVATION_SYNC_TTL_SECONDS` seconds per worker (default 2; `0` checks on every request). Static assets of inactive plugins answer 404 unless `PLUGIN_STATIC_REQUIRE_ACTIVE=false`.
- Optional settings: `PLUGIN_FIELD_CONFIG_ENFORCE=true` rejects invalid plugin field config on save (default: log only); `PLUGIN_SECRETS_KEY` encrypts secret-looking plugin settings (`api_key`, `token`, `password`, ...) at rest as `enc:v2:...` (see "Secrets in plugin settings"; **required in production/staging** once any plugin holds a secret); `PLUGIN_LOGGER_OWN_HANDLER_ONLY=true` stops plugin loggers propagating to root handlers.
- Plugins are never installed at runtime: there is no ZIP upload. Plugin code is added to `plugins/` in the repository and ships in the core image, so every instance runs the same reviewed code.
- Install, uninstall, activate and deactivate are recorded in the admin audit trail (`plugin_<action>`).
- `update_settings()` returns `False` by default. Override it together with `supports_settings_update()` to expose a settings form.

### Secrets in plugin settings

Pass `secret_paths` to `BasePluginRoutes` so API keys are replaced by a placeholder in responses and kept unchanged when the placeholder is posted back (`redact_secrets` / `restore_secrets` in `app/plugins/plugin_utils.py`). Keys whose name looks secret (`api_key`, `token`, `password`, ...) are masked even when not declared. Never log a request URL that carries a key; use `safe_request_error()`. Redaction and restore walk lists and nested containers, and the name rule covers `api_key`, `secret`, `token`, `password`, `credential`, `private_key`, `authorization`, `connection_string`, `access_key`, `signing_key`, `passphrase`, `*_dsn`, `*_pwd`, `*_jwt`.

**Encryption at rest (`app/plugins/secret_store.py`).** `PLUGIN_SECRETS_KEY` is a Fernet key or any passphrase (stretched with PBKDF2-HMAC-SHA256, 390k iterations). New writes are `enc:v2:<token>`. `enc:v1:` values (single unsalted SHA-256, written by earlier releases) and plaintext still decrypt/read; they are rewritten as `enc:v2` at startup (`enforce_plugin_secrets_policy`) and on the next settings save, so no secret is lost. Values under a secret-looking key are encrypted at any depth (dicts and lists included).

**Startup policy.** When `FLASK_CONFIG` is `production` or `staging` and `plugin_data` already holds secrets but `PLUGIN_SECRETS_KEY` is unset, the app refuses to start (`PluginSecretsConfigError`). Set the key; existing plaintext is encrypted on that boot. `STRICT_ENV_VALIDATION=false` is the emergency opt-out. Changing the key makes existing values unreadable: rotate by exporting settings first.

### Audit trail of configuration changes

Every plugin configuration write is recorded in the admin audit trail as `plugin_settings_update` (changed keys only, secret values masked as `***`, risk `high` when a secret changed, `medium` otherwise): the settings POST, `/api/config`, `/api/config/<section>` (via `BasePluginRoutes`) and the custom config routes of `interactive_map`, `emergency_operations` and `emergency_operations_monitoring`. Plugin reload, reload-all and scan are audited as `plugin_reload` / `plugin_reload_all` / `plugin_scan`. A plugin that persists configuration through its own route must call `audit_plugin_settings_change(plugin_id, before, after, secret_paths)` from `app/plugins/plugin_utils.py`.

### Who may activate/deactivate (decision needed)

Activating a plugin enables its routes and scheduled jobs, so activate and deactivate require **system manager** in addition to `admin.plugins.manage` (same as install/uninstall). The policy is the single line `plugin_activation_permission_required = system_manager_required` in `app/routes/admin/plugin_management.py`; replace the right-hand side with `lambda f: f` to allow every holder of `admin.plugins.manage`. This default is **pending product-owner confirmation**.

### Fault isolation

A plugin whose `get_blueprint`, `get_additional_blueprints`, `get_field_types` or `is_admin_feature` raises is logged, skipped for that hook and recorded in `PluginManager.failed_plugins` (exposed as `failed_hooks` in `get_plugin_info`); registration of other plugins continues, including during activation sync. The loader no longer prepends a plugin directory to `sys.path`, so two plugins cannot shadow each other's top-level module names: use package-relative or absolute (`plugins.<id>...`) imports (CI test `test_plugin_hook_isolation.py` scans for bare imports). Uninstall aborts, keeping the plugin registered, when its files cannot be removed.

### Route classification (login-only vs admin)

Plugin routes use `plugin_route_wrapper` (login only) or `plugin_admin_route_wrapper` (login + `admin.plugins.manage`). Login-only is acceptable for entity-scoped reads that check assignment/entity access themselves and for non-sensitive public reference data (GO appeals). Cross-entity aggregates (`/api/stats`, `/api/data-cache/status`) are admin-only. New login-only routes that return data of more than one entity must enforce entity access in the handler.

### Deploying plugins

Plugins ship with the code. Add the folder under `Backoffice/plugins/`, register the id in `plugins/metadata.py::BUNDLED_PLUGIN_IDS`, pass the contract checks, and deploy the image. There is no upload endpoint. `GET /admin/api/plugins/starter/download` only returns a copy of the starter package to unpack into `plugins/`.

## Best Practices

1. **Self-contained**: All plugin files should be within the plugin directory
2. **Naming**: Use descriptive, unique names for plugins
3. **Dependencies**: Minimize external dependencies
4. **Error handling**: Implement proper error handling and validation
5. **Documentation**: Include clear documentation for configuration options

## Security Considerations

1. **File validation**: Validate all uploaded files and user inputs
2. **Access control**: Implement proper permission checks
3. **Sanitization**: Sanitize all user-generated content
4. **Rate limiting**: Implement rate limiting for API endpoints

## Testing

1. Test plugin installation and uninstallation
2. Test field type configuration in form builder
3. Test field rendering in entry forms
4. Test data validation and submission
5. Test error handling and edge cases
