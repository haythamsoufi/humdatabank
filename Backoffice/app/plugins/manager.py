# Backoffice/app/plugins/manager.py
from app.utils.api.api_errors import ClientInputError
from app.utils.common.datetime_helpers import utcnow

import re
import sys
import importlib.util
import inspect
import logging
from pathlib import Path
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Set
from flask import Flask
from markupsafe import Markup
from .base import (
    BasePlugin,
    BaseFieldType,
    CspOverride,
    DataExplorerTabConfig,
    AiToolSet,
    NationalSocietyGridColumn,
    NavItem,
    PluginDocsSource,
)
import shutil
import json
import hashlib
import time
import threading

from jinja2 import ChoiceLoader

from .jinja_plugin_loader import PluginTemplateLoader
from .data_explorer import CORE_DATA_EXPLORER_PERMISSIONS

def _national_society_column_value(society: Any, column: NationalSocietyGridColumn) -> Any:
    """JSON-safe cell value for one plugin column. Blank cells are ``None``."""
    raw = getattr(society, column.field, None)
    if raw is None or raw == "":
        return None
    if column.kind == "date":
        return raw.isoformat() if hasattr(raw, "isoformat") else str(raw)
    if column.kind == "number":
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    text = str(raw).strip()
    return text or None


_COUNTRY_DONE_STATUSES = frozenset({"submitted", "approved"})


def _as_calendar_date(value: Any) -> Optional[date]:
    """Turn a plugin due value into a calendar date."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _assignment_status_token(assignment_entity_status: Any) -> str:
    status = getattr(assignment_entity_status, "status", None)
    return str(getattr(status, "value", status) or "").strip().casefold()


def _annotate_workflow_calendar(calendar: Any, assignment_entity_status: Any) -> Optional[dict]:
    """Keep a plugin calendar only when it has labelled steps with due dates."""
    if not isinstance(calendar, dict):
        return None
    raw_steps = calendar.get("steps") or []
    if not isinstance(raw_steps, (list, tuple)):
        return None
    today = utcnow().date()
    country_done = _assignment_status_token(assignment_entity_status) in _COUNTRY_DONE_STATUSES
    steps = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            continue
        due = _as_calendar_date(raw.get("due"))
        label = str(raw.get("label") or "").strip()
        key = str(raw.get("key") or "").strip()
        if not due or not label or not key:
            continue
        steps.append(
            {
                "key": key,
                "label": label,
                "due": due,
                "description": str(raw.get("description") or "").strip(),
                "state": "upcoming",
            }
        )
    if not steps:
        return None

    current_index = None
    for index, step in enumerate(steps):
        if step["key"] == "country" and country_done:
            step["state"] = "complete"
            continue
        if step["due"] < today:
            if step["key"] == "country" and not country_done:
                step["state"] = "current"
                if current_index is None:
                    current_index = index
            else:
                step["state"] = "passed"
            continue
        if current_index is None:
            step["state"] = "current"
            current_index = index
        else:
            step["state"] = "upcoming"
    if current_index is None:
        steps[-1]["state"] = "complete"
        current_index = len(steps) - 1

    title = str(calendar.get("title") or "").strip()
    return {"title": title, "steps": steps, "current_index": current_index}


_PLUGIN_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_]{0,63}$')
_NS_COLUMN_FIELD_RE = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_NS_COLUMN_KINDS = frozenset({"text", "number", "date", "url", "set"})
# Core grid fields. A plugin column with one of these names would overwrite the row.
_RESERVED_NS_FIELDS = frozenset({
    "id",
    "name",
    "country_name",
    "logo_url",
    "status",
    "is_active",
    "display_order",
    "part_of",
    "category_text",
    "edit_url",
    "delete_url",
    "delete_confirm",
    "actions",
})


def lint_csp_policy(policy: str) -> List[str]:
    """Reasons a plugin-supplied CSP policy is looser than the app's own policy would allow.

    Plugins may relax CSP for embeds and viewers; they may not introduce script
    evaluation or a blanket script/default source.
    """
    problems: List[str] = []
    directives = {}
    for part in (policy or "").split(";"):
        tokens = part.split()
        if tokens:
            directives[tokens[0].lower()] = [t.lower() for t in tokens[1:]]
    for name in ("script-src", "script-src-elem", "default-src"):
        sources = directives.get(name, [])
        if "'unsafe-eval'" in sources:
            problems.append(f"{name} allows 'unsafe-eval'")
        if "*" in sources and name != "default-src":
            problems.append(f"{name} allows any origin")
    if "object-src" not in directives and "default-src" not in directives:
        problems.append("neither object-src nor default-src is set")
    return problems


class PluginLifecycleError(ClientInputError):
    """A plugin lifecycle action was refused; the message is safe to show to admins."""


class PluginManager:
    """Manages plugin discovery, loading, and lifecycle."""

    def __init__(self, app: Flask):
        self.app = app
        self.logger = logging.getLogger(__name__)
        # Disable verbose plugin logs by setting level to WARNING
        self.logger.setLevel(logging.WARNING)
        # Canonical identity is plugin_id
        self.plugins: Dict[str, BasePlugin] = {}
        self.active_plugins: Set[str] = set()  # set of plugin_id
        self.field_types: Dict[str, BaseFieldType] = {}
        self.field_type_to_plugin_id: Dict[str, str] = {}
        self.plugin_installations: Dict[str, Dict[str, Any]] = {}
        self.plugin_dirs: Dict[str, Path] = {}
        self.template_dirs: Dict[str, Path] = {}
        self.static_dirs: Dict[str, Path] = {}
        # Blueprint name -> owning plugin_id, used to gate routes of inactive plugins.
        self.blueprint_plugin_ids: Dict[str, str] = {}
        # plugin_id -> {hook name: error text} for hooks that raised. A failing plugin is
        # skipped for that hook (never aborts app creation / activation sync).
        self.failed_plugins: Dict[str, Dict[str, str]] = {}

        # Plugin directories to scan. ``app/plugins`` is the framework package
        # itself and normally holds no plugins; Backoffice/plugins is where
        # bundled and uploaded plugins live.
        self.plugin_directories = [
            Path(app.root_path) / 'plugins',
            Path(app.root_path).parent / 'plugins',
        ]

        # Legacy activation file (one-shot migrate into plugin_data only)
        self.state_file_path = Path(app.instance_path) / 'plugin_states.json'

        # Caching and optimization
        self._discovery_cache = {}
        self._discovery_cache_file = Path(app.instance_path) / 'plugin_discovery_cache.json'
        self._state_update_lock = threading.RLock()
        self._state_updated_at = None
        self._last_sync_check = 0.0
        self._csp_index: Optional[Dict[str, List[CspOverride]]] = None
        self._data_explorer_tabs_cache: Optional[List[DataExplorerTabConfig]] = None
        self._nav_items_cache: Optional[List[NavItem]] = None
        self._loaded_plugin_modules = {}  # Cache for loaded modules

        # Load plugin states on initialization (DB; default inactive)
        self._load_plugin_states()
        self._load_discovery_cache()

        backoffice_root = Path(app.root_path).parent
        root_str = str(backoffice_root)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)

    def _with_app_context(self, fn):
        """Run ``fn`` inside an app context when the caller is outside one.

        ``create_app`` builds the plugin manager before any request context
        exists; lifecycle reads/writes still need ``current_app`` / the DB.
        """
        from flask import has_app_context

        if has_app_context():
            return fn()
        with self.app.app_context():
            return fn()

    def _load_plugin_states(self):
        """Load plugin activation tokens from ``plugin_data`` (default: none active)."""
        from app.plugins.lifecycle_store import get_updated_at, load_active_plugin_ids

        try:
            def _read():
                return list(load_active_plugin_ids()), get_updated_at()

            tokens, updated_at = self._with_app_context(_read)
            self._raw_active_tokens = tokens
            self.active_plugins = set()  # resolved after plugins are loaded
            self._state_updated_at = updated_at
            self.logger.info(
                "Loaded plugin states from DB: %s token(s)",
                len(self._raw_active_tokens),
            )
        except Exception as e:
            self.logger.error(f"Error loading plugin states: {e}")
            self.active_plugins = set()
            self._raw_active_tokens = []
            self._state_updated_at = None

    def _load_discovery_cache(self):
        """Load plugin discovery cache from persistent storage."""
        try:
            if self._discovery_cache_file.exists():
                with open(self._discovery_cache_file, 'r') as f:
                    cache_data = json.load(f)
                    self._discovery_cache = cache_data.get('cache', {})
                    self.logger.info(f"Loaded discovery cache with {len(self._discovery_cache)} entries")
            else:
                self._discovery_cache = {}
        except Exception as e:
            self.logger.warning(f"Error loading discovery cache: {e}")
            self._discovery_cache = {}

    def _save_discovery_cache(self):
        """Save plugin discovery cache to persistent storage."""
        try:
            from app.utils.files.file_lock import atomic_json_write

            cache_data = {
                'cache': self._discovery_cache,
                'last_updated': utcnow().isoformat()
            }
            atomic_json_write(self._discovery_cache_file, cache_data)
        except Exception as e:
            self.logger.warning(f"Error saving discovery cache: {e}")

    def _get_directory_hash(self, directory: Path) -> str:
        """Generate a hash based on directory contents and modification times."""
        try:
            if not directory.exists():
                return ""

            hash_data = []
            for item in sorted(directory.iterdir()):
                if item.is_dir() and not item.name.startswith('.'):
                    stat = item.stat()
                    hash_data.append(f"{item.name}:{stat.st_mtime}:{stat.st_size}")

                    # Also include main plugin file modification time
                    plugin_py = item / "plugin.py"
                    plugin_json = item / "plugin.json"
                    if plugin_py.exists():
                        plugin_stat = plugin_py.stat()
                        hash_data.append(f"plugin.py:{plugin_stat.st_mtime}")
                    elif plugin_json.exists():
                        plugin_stat = plugin_json.stat()
                        hash_data.append(f"plugin.json:{plugin_stat.st_mtime}")

            return hashlib.md5('|'.join(hash_data).encode()).hexdigest()
        except Exception as e:
            self.logger.warning(f"Error generating directory hash for {directory}: {e}")
            return str(time.time())  # Fallback to timestamp

    def _save_plugin_states(self):
        """Persist plugin activation states to ``plugin_data``."""
        with self._state_update_lock:
            from app.plugins.lifecycle_store import get_updated_at, save_active_plugin_ids

            try:
                def _write():
                    if not save_active_plugin_ids(self.active_plugins):
                        return None
                    return get_updated_at()

                updated_at = self._with_app_context(_write)
                if updated_at is not None:
                    self._state_updated_at = updated_at
                    self.logger.info(
                        "Saved plugin states: %s active plugins",
                        len(self.active_plugins),
                    )
            except Exception as e:
                self.logger.error(f"Error saving plugin states: {e}", exc_info=True)

    def _apply_activation_side_effects(self, previous: Set[str]) -> None:
        """Refresh field types, form caches, and validation packs after the active set changes."""
        removed = previous - self.active_plugins
        for plugin_id in sorted(removed):
            plugin = self.plugins.get(plugin_id)
            for hook_name in ("unregister_validation_packs", "unregister_section_binding"):
                unregister = getattr(plugin, hook_name, None)
                if not callable(unregister):
                    continue
                try:
                    unregister()
                except Exception as exc:
                    self.logger.error(
                        "Plugin %s failed in %s: %s",
                        plugin_id,
                        hook_name,
                        exc,
                    )
        self._extract_field_types()
        self._invalidate_form_integration_cache()
        self._sync_validation_packs()
        self._register_section_binding_providers()

    def sync_activation_state(self) -> bool:
        """Adopt activation changes written by another worker process.

        Activation state lives in ``plugin_data``; each worker keeps an in-memory
        copy. Compares the lifecycle row ``updated_at`` and reloads when it
        changed. Returns True when the active set was refreshed.
        """
        from app.plugins.lifecycle_store import get_updated_at

        current = self._with_app_context(get_updated_at)
        if current is None or current == self._state_updated_at:
            return False
        with self._state_update_lock:
            if current == self._state_updated_at:
                return False
            previous = set(self.active_plugins)
            self._load_plugin_states()
            self._resolve_active_plugins()
            if self.active_plugins != previous:
                self._apply_activation_side_effects(previous)
                return True
        return False

    def sync_activation_state_throttled(self) -> bool:
        """:meth:`sync_activation_state`, but hits the database at most once per TTL window.

        Used on the request path, where checking the lifecycle row on every
        request (and every ``is_plugin_active`` template call) is wasted work.
        Another worker's change is adopted within ``PLUGIN_ACTIVATION_SYNC_TTL_SECONDS``
        (default 2). A TTL of 0 checks on every call.
        """
        try:
            ttl = float(self.app.config.get('PLUGIN_ACTIVATION_SYNC_TTL_SECONDS', 2.0))
        except (TypeError, ValueError):
            ttl = 2.0
        now = time.monotonic()
        if ttl > 0 and (now - self._last_sync_check) < ttl:
            return False
        self._last_sync_check = now
        return self.sync_activation_state()

    def sync_state_from_disk(self) -> bool:
        """Backward-compatible alias for :meth:`sync_activation_state`."""
        return self.sync_activation_state()

    def _invalidate_form_integration_cache(self) -> None:
        form_integration = getattr(self.app, 'form_integration', None)
        clear = getattr(form_integration, 'clear_caches', None)
        if callable(clear):
            clear()

    def register_template_loader(self) -> None:
        """
        Register deterministic plugin template loader so templates can be referenced as:
            plugins/<plugin_id>/<template>.html
        """
        if getattr(self.app, "_plugin_template_loader_registered", False):
            return
        try:
            existing_loader = self.app.jinja_loader
            plugin_loader = PluginTemplateLoader(lambda pid: self.template_dirs.get(pid))

            if existing_loader:
                self.app.jinja_loader = ChoiceLoader([existing_loader, plugin_loader])
            else:
                self.app.jinja_loader = plugin_loader

            # Ensure env uses the updated loader
            if hasattr(self.app, "jinja_env") and self.app.jinja_env is not None:
                self.app.jinja_env.loader = self.app.jinja_loader
            self.app._plugin_template_loader_registered = True
        except Exception as e:
            self.logger.error(f"Failed to register plugin template loader: {e}", exc_info=True)

    def discover_plugins(self) -> List[str]:
        """Discover available plugins in configured directories with caching."""
        discovered_plugins = []
        cache_updated = False

        for directory in self.plugin_directories:
            if not directory.exists():
                continue

            # Check cache first
            dir_hash = self._get_directory_hash(directory)
            cache_key = str(directory)

            if cache_key in self._discovery_cache and self._discovery_cache[cache_key]['hash'] == dir_hash:
                # Use cached results
                cached_plugins = self._discovery_cache[cache_key]['plugins']
                discovered_plugins.extend(cached_plugins)
                self.logger.info(f"Used cached discovery for {directory}: {len(cached_plugins)} plugins")
            else:
                # Scan directory and update cache
                directory_plugins = self._scan_plugin_directory(directory)
                discovered_plugins.extend(directory_plugins)

                # Update cache
                self._discovery_cache[cache_key] = {
                    'hash': dir_hash,
                    'plugins': directory_plugins,
                    'last_scan': utcnow().isoformat()
                }
                cache_updated = True
                self.logger.info(f"Scanned and cached {directory}: {len(directory_plugins)} plugins")

        if cache_updated:
            self._save_discovery_cache()

        self.logger.info(f"Discovered {len(discovered_plugins)} plugin directories")
        return discovered_plugins

    def _scan_plugin_directory(self, directory: Path) -> List[str]:
        """Scan a directory for plugins."""
        plugins = []

        for item in directory.iterdir():
            if item.is_dir() and not item.name.startswith(('.', '_')):
                # Check if it's a plugin directory
                if self._is_plugin_directory(item):
                    plugins.append(str(item))
                # Check if it contains plugins
                elif self._contains_plugins(item):
                    for subdir in item.iterdir():
                        if subdir.is_dir() and self._is_plugin_directory(subdir):
                            plugins.append(str(subdir))

        return plugins

    def _is_plugin_directory(self, directory: Path) -> bool:
        """Check if a directory contains a valid plugin."""
        # Must have __init__.py
        if not (directory / "__init__.py").exists():
            return False

        # Must have plugin.py or plugin.json
        has_plugin_file = (directory / "plugin.py").exists() or (directory / "plugin.json").exists()

        return has_plugin_file

    def _contains_plugins(self, directory: Path) -> bool:
        """Check if a directory contains plugin subdirectories."""
        return any(
            subdir.is_dir() and self._is_plugin_directory(subdir)
            for subdir in directory.iterdir()
        )

    def load_plugins(self) -> Dict[str, BasePlugin]:
        """Load all discovered plugins."""
        discovered_plugins = self.discover_plugins()
        loaded_plugins: List[str] = []

        for plugin_path in discovered_plugins:
            plugin_id = self._load_and_register(plugin_path)
            if plugin_id:
                loaded_plugins.append(plugin_id)

        self._migrate_legacy_activation_state()
        self._import_legacy_plugin_configs()

        # Resolve which plugins are active using stored plugin ids
        self._resolve_active_plugins()

        # Extract field types from all plugins
        self._extract_field_types()

        self._check_plugin_dependencies()
        self._sync_validation_packs()
        self._register_section_binding_providers()
        self._register_background_job_types()

        # Do not rewrite plugin_data on every boot: that bumps updated_at and
        # makes every other worker re-sync. Legacy migrate already persists.

        if loaded_plugins:
            self.logger.info(f"Plugin system: Loaded {len(loaded_plugins)} plugins [{', '.join(loaded_plugins)}]")

        return self.plugins

    def _migrate_legacy_activation_state(self) -> None:
        """Import instance/plugin_states.json into plugin_data when lifecycle row is absent."""
        from app.plugins.lifecycle_store import get_updated_at, migrate_from_legacy_state_file

        def _migrate():
            return migrate_from_legacy_state_file(self.state_file_path), get_updated_at()

        migrated, updated_at = self._with_app_context(_migrate)
        if migrated is None:
            return
        self._raw_active_tokens = list(migrated)
        self._state_updated_at = updated_at

    def _import_legacy_plugin_configs(self) -> None:
        """Copy plugins/*/plugin_config.json into plugin_data when no row exists yet."""
        from app.plugins.legacy_config_import import import_missing_plugin_configs

        id_by_dir = {path: plugin_id for plugin_id, path in self.plugin_dirs.items()}

        def _import():
            return import_missing_plugin_configs(
                self.plugin_dirs.values(), plugin_id_by_dir=id_by_dir
            )

        imported = self._with_app_context(_import)
        if imported:
            self.logger.info("Imported legacy plugin configs for: %s", ", ".join(imported))

    def _load_and_register(self, plugin_path: str) -> Optional[str]:
        """Load one plugin directory and add it to the registry. Returns its id when newly registered."""
        try:
            plugin = self._load_plugin(plugin_path)
            if not plugin:
                return None
            plugin_id = plugin.plugin_id

            if plugin_id in self.plugins:
                return None

            plugin_dir = Path(plugin_path)
            self.plugin_dirs[plugin_id] = plugin_dir
            self.template_dirs[plugin_id] = plugin_dir / 'templates'
            self.static_dirs[plugin_id] = plugin_dir / 'static'

            if plugin_dir.name != plugin_id:
                self.logger.error(
                    f"Plugin folder mismatch: folder='{plugin_dir.name}' plugin_id='{plugin_id}'. "
                    f"Please rename folder to match plugin_id."
                )

            self.plugins[plugin_id] = plugin
            self._track_plugin_installation(plugin, 'installed', detailed=False)
            return plugin_id
        except Exception as e:
            self.logger.error(f"Failed to load plugin from {plugin_path}: {e}", exc_info=True)
            return None

    def scan_for_new_plugins(self) -> List[str]:
        """Discover and register plugins that appeared on disk since startup.

        New plugins are registered but not activated. Their blueprints cannot be
        added to a running Flask app, so routes appear after the next restart.
        """
        self._discovery_cache.clear()
        new_ids: List[str] = []
        for plugin_path in self.discover_plugins():
            plugin_id = self._load_and_register(plugin_path)
            if plugin_id:
                new_ids.append(plugin_id)
        if new_ids:
            self._check_plugin_dependencies()
            self._register_background_job_types()
        return new_ids

    def _register_background_job_types(self) -> None:
        """Register each plugin's ``get_background_job_types`` specs.

        Specs stay registered while the plugin is inactive. A reload replaces
        the previous specs for that plugin.
        """
        from dataclasses import replace

        from app.services.platform.background_jobs.registry import (
            JobTypeSpec,
            register_job_type,
            unregister_plugin_job_types,
        )

        for plugin_id, plugin in self.plugins.items():
            unregister_plugin_job_types(plugin_id)
            try:
                specs = plugin.get_background_job_types() or []
            except Exception as exc:
                self.logger.warning(
                    "Plugin %s background job types unavailable: %s", plugin_id, exc
                )
                continue
            for spec in specs:
                if not isinstance(spec, JobTypeSpec):
                    self.logger.warning(
                        "Plugin %s returned a background job type that is not a JobTypeSpec",
                        plugin_id,
                    )
                    continue
                if spec.plugin_id != plugin_id:
                    spec = replace(spec, plugin_id=plugin_id)
                try:
                    register_job_type(spec, replace=True)
                except Exception as exc:
                    self.logger.warning(
                        "Could not register background job %s for plugin %s: %s",
                        getattr(spec, "job_type", "?"),
                        plugin_id,
                        exc,
                    )

    def get_required_plugins(self, plugin_id: str) -> List[str]:
        plugin = self.plugins.get(plugin_id)
        if plugin is None:
            return []
        try:
            return [str(pid) for pid in (plugin.get_required_plugins() or [])]
        except Exception as exc:
            self.logger.warning("get_required_plugins failed for plugin %s: %s", plugin_id, exc)
            return []

    def get_optional_plugins(self, plugin_id: str) -> List[str]:
        plugin = self.plugins.get(plugin_id)
        if plugin is None:
            return []
        try:
            return [str(pid) for pid in (plugin.get_optional_plugins() or [])]
        except Exception as exc:
            self.logger.warning("get_optional_plugins failed for plugin %s: %s", plugin_id, exc)
            return []

    def get_inactive_optional_plugins(self, plugin_id: str) -> List[str]:
        """Optional plugins of ``plugin_id`` that are missing or inactive."""
        return [pid for pid in self.get_optional_plugins(plugin_id) if pid not in self.active_plugins]

    def find_dependency_cycles(self) -> List[List[str]]:
        """Cycles among *required* plugin edges (optional edges may be mutual)."""
        graph = {pid: [d for d in self.get_required_plugins(pid) if d in self.plugins] for pid in self.plugins}
        cycles: List[List[str]] = []
        state: Dict[str, int] = {}

        def visit(node: str, stack: List[str]) -> None:
            state[node] = 1
            stack.append(node)
            for nxt in graph.get(node, []):
                if state.get(nxt) == 1:
                    cycles.append(stack[stack.index(nxt):] + [nxt])
                elif state.get(nxt) is None:
                    visit(nxt, stack)
            stack.pop()
            state[node] = 2

        for pid in sorted(graph):
            if state.get(pid) is None:
                visit(pid, [])
        return cycles

    def get_missing_dependencies(self, plugin_id: str) -> List[str]:
        return [pid for pid in self.get_required_plugins(plugin_id) if pid not in self.plugins]

    def get_dependents(self, plugin_id: str) -> List[str]:
        """Loaded plugins that declare ``plugin_id`` as a requirement."""
        return sorted(
            other for other in self.plugins
            if other != plugin_id and plugin_id in self.get_required_plugins(other)
        )

    def _check_plugin_dependencies(self) -> None:
        for cycle in self.find_dependency_cycles():
            self.logger.error("Plugin dependency cycle: %s", " -> ".join(cycle))
        for plugin_id in self.plugins:
            missing = self.get_missing_dependencies(plugin_id)
            if missing:
                self.logger.error(
                    "Plugin %s requires plugin(s) that are not installed: %s",
                    plugin_id,
                    ", ".join(missing),
                )

    def _sync_validation_packs(self) -> None:
        """Register the core pack and packs from plugins that integrate with core.

        ``load_plugins`` runs this during ``create_app``, before any app context
        exists. Plugin hooks may still read or write the database (for example
        Emergency Operations creates its access group here).
        """

        def _sync() -> None:
            from app.services.validation.core_checks import register_core_validation_pack
            from app.services.validation.pack_registry import mark_synced_from_plugins

            try:
                register_core_validation_pack()
            except Exception as exc:
                self.logger.error("Failed to register core validation checks: %s", exc)

            for plugin in self._integrating_plugins().values():
                register = getattr(plugin, "register_validation_packs", None)
                if not callable(register):
                    continue
                try:
                    register()
                except Exception as exc:
                    self.logger.error(
                        "Plugin %s failed to register validation packs: %s",
                        getattr(plugin, "plugin_id", plugin),
                        exc,
                    )
            mark_synced_from_plugins()

        self._with_app_context(_sync)

    def _register_section_binding_providers(self) -> None:
        """Let active plugins own dynamic-section variables and save bindings."""
        for plugin in self.get_active_plugins().values():
            register = getattr(plugin, 'register_section_binding', None)
            if not callable(register):
                continue
            try:
                register()
            except Exception as exc:
                self.logger.error(
                    'Plugin %s failed to register section bindings: %s',
                    getattr(plugin, 'plugin_id', plugin),
                    exc,
                )

    def _resolve_active_plugins(self):
        """Activate plugins whose id is in the persisted id list. Empty means all inactive."""
        tokens = {str(t).strip() for t in (self._raw_active_tokens or []) if str(t).strip()}
        self.active_plugins = {plugin_id for plugin_id in self.plugins if plugin_id in tokens}

    def is_always_on(self, plugin_id: str) -> bool:
        """Activation is always DB-gated; retained for API compatibility (always False)."""
        return False

    def is_bundled(self, plugin_id: str) -> bool:
        """True for plugins shipped in the application image (never uninstallable)."""
        from plugins.metadata import BUNDLED_PLUGIN_IDS

        return plugin_id in BUNDLED_PLUGIN_IDS

    def is_first_party(self, plugin_id: str) -> bool:
        """Backward-compatible alias of :meth:`is_bundled` (the uninstall guard's notion of first party)."""
        return self.is_bundled(plugin_id)

    def _load_plugin(self, plugin_path: str) -> Optional[BasePlugin]:
        """Load a single plugin from a directory."""
        plugin_dir = Path(plugin_path)

        # Try to load from plugin.py first
        plugin_file = plugin_dir / "plugin.py"
        if plugin_file.exists():
            return self._load_python_plugin(plugin_file)

        # Try to load from plugin.json
        plugin_json = plugin_dir / "plugin.json"
        if plugin_json.exists():
            return self._load_json_plugin(plugin_json)

        return None

    def _load_python_plugin(self, plugin_file: Path) -> Optional[BasePlugin]:
        """Load a plugin from a Python file with proper import isolation."""
        try:
            plugin_dir = plugin_file.parent
            plugin_name = plugin_dir.name

            # Check if we've already loaded this module
            module_key = f"{plugin_name}_{plugin_file.stat().st_mtime}"
            if module_key in self._loaded_plugin_modules:
                cached_module = self._loaded_plugin_modules[module_key]
                return self._extract_plugin_class(cached_module)

            # Create unique module name to avoid conflicts
            module_name = f"plugin_{plugin_name}_{id(self)}"

            # Load module with isolated namespace
            spec = importlib.util.spec_from_file_location(module_name, plugin_file)
            if not spec or not spec.loader:
                self.logger.error(f"Could not create module spec for {plugin_file}")
                return None

            plugin_module = importlib.util.module_from_spec(spec)

            # No sys.path tweak: putting the plugin directory on sys.path made bare local
            # imports (``import routes``) share one process-wide ``sys.modules`` slot across
            # plugins (PL-20). Plugins import their own code as ``plugins.<id>.<module>``;
            # tests/unit/test_plugins/test_plugin_loader_isolation.py guards that rule.
            spec.loader.exec_module(plugin_module)

            # Cache the loaded module
            self._loaded_plugin_modules[module_key] = plugin_module

            return self._extract_plugin_class(plugin_module)

        except Exception as e:
            self.logger.error(f"Error loading Python plugin {plugin_file}: {e}", exc_info=True)
            return None

    def _extract_plugin_class(self, plugin_module) -> Optional[BasePlugin]:
        """Instantiate the concrete ``BasePlugin`` subclass a plugin module defines.

        Classes defined in the module itself win over ones it merely imported
        (for example another plugin's class or an abstract base).
        """
        try:
            candidates = []
            for attr_name in sorted(dir(plugin_module)):
                attr = getattr(plugin_module, attr_name)
                if (
                    isinstance(attr, type)
                    and issubclass(attr, BasePlugin)
                    and attr is not BasePlugin
                    and not inspect.isabstract(attr)
                ):
                    candidates.append(attr)

            own = [c for c in candidates if c.__module__ == getattr(plugin_module, '__name__', None)]
            chosen = own or candidates
            if chosen:
                return chosen[0]()

            self.logger.warning(f"No plugin class found in module {plugin_module}")
            return None
        except Exception as e:
            self.logger.error(f"Error extracting plugin class: {e}", exc_info=True)
            return None

    def _load_json_plugin(self, plugin_json: Path) -> Optional[BasePlugin]:
        """Load a plugin from a JSON file."""
        try:
            with open(plugin_json, 'r') as f:
                config = json.load(f)

            # Create a dynamic plugin class from JSON config
            plugin_class = self._create_plugin_class_from_json(config)
            return plugin_class()

        except Exception as e:
            self.logger.error(f"Error loading JSON plugin {plugin_json}: {e}", exc_info=True)
            return None

    def _create_plugin_class_from_json(self, config: Dict[str, Any]) -> type:
        """Create a plugin class dynamically from JSON configuration."""
        # This is a simplified implementation
        # In a real system, you'd want more sophisticated JSON plugin support

        class DynamicPlugin(BasePlugin):
            @property
            def plugin_id(self) -> str:
                # Canonical identity
                return config.get('plugin_id') or config.get('id') or config.get('slug') or 'unknown_plugin'

            @property
            def display_name(self) -> str:
                return config.get('display_name') or config.get('name', 'Unknown Plugin')

            @property
            def version(self) -> str:
                return config.get('version', '1.0.0')

            @property
            def description(self) -> str:
                return config.get('description', '')

            @property
            def author(self) -> str:
                return config.get('author', 'Unknown')

            @property
            def homepage(self) -> str:
                return config.get('homepage', '')

            @property
            def license(self) -> str:
                return config.get('license', 'MIT')

            def get_field_types(self) -> List[BaseFieldType]:
                # Create dynamic field types from JSON config
                field_types = []
                for field_config in config.get('field_types', []):
                    field_type = self._create_field_type_from_json(field_config)
                    if field_type:
                        field_types.append(field_type)
                return field_types

            def _create_field_type_from_json(self, field_config: Dict[str, Any]) -> Optional[BaseFieldType]:
                # Create a dynamic field type class
                # This is a simplified implementation
                return None

        return DynamicPlugin

    def _track_plugin_installation(self, plugin: BasePlugin, action: str, *, detailed: bool = True):
        """Track plugin installation and status changes.

        ``detailed=False`` skips the cleanup/resource probes (disk walks and DB
        counts for some plugins). Boot uses it so every worker start stays cheap;
        :meth:`get_plugin_info` computes both live for the admin page anyway.
        """
        try:
            installation_info = {
                'plugin_id': plugin.plugin_id,
                'display_name': plugin.display_name,
                'version': plugin.version,
                'action': action,
                'timestamp': utcnow().isoformat(),
                'status': 'active' if action == 'installed' else action
            }

            if not detailed:
                installation_info['cleanup_info'] = {}
                installation_info['resource_usage'] = {}
                self.plugin_installations[plugin.plugin_id] = installation_info
                return

            # Try to get plugin info within a valid Flask application context
            # Some plugin methods may rely on current_app
            try:
                with self.app.app_context():
                    if hasattr(plugin, 'get_cleanup_info'):
                        installation_info['cleanup_info'] = plugin.get_cleanup_info()
                    else:
                        installation_info['cleanup_info'] = {}

                    if hasattr(plugin, 'get_resource_usage'):
                        installation_info['resource_usage'] = plugin.get_resource_usage()
                    else:
                        installation_info['resource_usage'] = {}
            except Exception as inner_e:
                self.logger.info(f"Could not get additional plugin info for {plugin.name}: {inner_e}")
                installation_info['cleanup_info'] = {}
                installation_info['resource_usage'] = {}

            self.plugin_installations[plugin.plugin_id] = installation_info

        except Exception as e:
            self.logger.warning(f"Could not track plugin installation for {getattr(plugin, 'plugin_id', 'unknown')}: {e}")

    def _call_plugin_hook(self, plugin_id: str, hook_name: str, default: Any = None) -> Any:
        """Call a plugin hook; log, record the plugin as failed and return ``default`` when it raises."""
        plugin = self.plugins.get(plugin_id)
        hook = getattr(plugin, hook_name, None)
        if not callable(hook):
            return default
        try:
            return hook()
        except Exception as exc:
            self.logger.error(
                "Plugin %s failed in %s(); skipping it for this hook: %s",
                plugin_id, hook_name, exc, exc_info=True,
            )
            self.failed_plugins.setdefault(plugin_id, {})[hook_name] = f"{type(exc).__name__}: {exc}"
            return default

    def _extract_field_types(self):
        """Extract field types from all active plugins (deterministic order, first plugin wins).

        The registries are built aside and swapped in by reference so concurrent
        requests never see a half-filled (or empty) field type map. The same
        moment invalidates the per-hook caches, since every activation change
        and reload funnels through here.
        """
        field_types: Dict[str, BaseFieldType] = {}
        field_type_to_plugin_id: Dict[str, str] = {}

        for plugin_id in sorted(self.active_plugins):
            plugin = self.plugins.get(plugin_id)
            if plugin is None:
                continue
            for field_type in self._call_plugin_hook(plugin_id, 'get_field_types', []) or []:
                existing = field_type_to_plugin_id.get(field_type.type_name)
                if existing is not None:
                    self.logger.error(
                        "Field type '%s' from plugin %s ignored: already provided by plugin %s",
                        field_type.type_name,
                        plugin_id,
                        existing,
                    )
                    continue
                field_types[field_type.type_name] = field_type
                field_type_to_plugin_id[field_type.type_name] = plugin_id

        self.field_types = field_types
        self.field_type_to_plugin_id = field_type_to_plugin_id
        self._invalidate_hook_caches()

    def _invalidate_hook_caches(self) -> None:
        """Drop aggregated plugin hook results; they are rebuilt on next use."""
        self._csp_index = None
        self._data_explorer_tabs_cache = None
        self._nav_items_cache = None

    def register_blueprints(self):
        """Register blueprints of form-field plugins (not admin-feature plugins).

        Every loaded plugin's blueprint is registered, active or not, because Flask
        cannot add routes to a running app. Requests to the blueprint of an inactive
        plugin are rejected by :meth:`register_activation_guard`, so activating or
        deactivating takes effect without a restart.
        """
        registered_blueprints = []
        skipped_blueprints = []

        for plugin_id, plugin in list(self.plugins.items()):
            try:
                if plugin.is_admin_feature():
                    continue
            except Exception as exc:
                self.logger.error("Plugin %s failed in is_admin_feature(); skipping: %s", plugin_id, exc)
                self.failed_plugins.setdefault(plugin_id, {})['is_admin_feature'] = f"{type(exc).__name__}: {exc}"
                continue
            blueprint = self._call_plugin_hook(plugin_id, 'get_blueprint')
            if not blueprint:
                continue

            self.blueprint_plugin_ids[blueprint.name] = plugin_id
            if blueprint.name in self.app.blueprints:
                skipped_blueprints.append(plugin_id)
                continue

            try:
                self.app.register_blueprint(blueprint)
                registered_blueprints.append(plugin_id)
            except Exception as e:
                if "has already been registered" in str(e):
                    skipped_blueprints.append(plugin_id)
                else:
                    self.logger.error(f"Failed to register blueprint for plugin {plugin_id}: {e}", exc_info=True)

        if registered_blueprints:
            self.logger.info(f"Plugin routes: Registered {len(registered_blueprints)} blueprints [{', '.join(registered_blueprints)}]")
        if skipped_blueprints:
            self.logger.info(f"Skipped {len(skipped_blueprints)} already registered blueprints")

    def register_activation_guard(self) -> None:
        """Return 404 for routes owned by inactive, activation-gated plugins.

        Also picks up activation changes made by other worker processes.
        """
        if getattr(self.app, "_plugin_activation_guard_registered", False):
            return

        @self.app.before_request
        def _reject_inactive_plugin_routes():
            from flask import abort, request

            blueprint = request.blueprint
            if not blueprint or blueprint not in self.blueprint_plugin_ids:
                if request.endpoint not in ('static', 'plugin_static.serve_plugin_static'):
                    self.sync_activation_state_throttled()
                return None
            self.sync_activation_state_throttled()
            if self.blueprint_plugin_ids[blueprint] not in self.active_plugins:
                abort(404)
            return None

        self.app._plugin_activation_guard_registered = True

    def get_plugin(self, plugin_name: str) -> Optional[BasePlugin]:
        """Get plugin instance by plugin_id."""
        return self.plugins.get(plugin_name)

    def _integrating_plugins(self) -> Dict[str, BasePlugin]:
        """Active plugins that plug into core behavior (validation packs, assets, badges, tabs, CSP, API catalog)."""
        return {
            plugin_id: plugin
            for plugin_id, plugin in self.plugins.items()
            if plugin_id in self.active_plugins
        }

    def get_active_plugins(self) -> Dict[str, BasePlugin]:
        """Get all active plugin instances."""
        active_plugin_instances = {}
        for plugin_id in self.active_plugins:
            if plugin_id in self.plugins:
                active_plugin_instances[plugin_id] = self.plugins[plugin_id]
        return active_plugin_instances

    def _has_settings_page(self, plugin_name: str) -> bool:
        """True when ``/admin/plugins/<id>/settings`` resolves to a registered GET route."""
        try:
            from flask import current_app
            adapter = current_app.url_map.bind('localhost')
            adapter.match(f'/admin/plugins/{plugin_name}/settings', method='GET')
            return True
        except Exception:
            return False

    def get_plugin_info(self, plugin_name: str) -> Optional[Dict[str, Any]]:
        """Get information about a specific plugin."""
        if plugin_name not in self.plugins:
            return None

        plugin = self.plugins[plugin_name]

        # Get basic plugin info
        info = plugin.get_installation_info()

        # Add status information
        info['is_active'] = plugin_name in self.active_plugins
        info['status'] = self.get_plugin_status(plugin_name)
        info['always_on'] = self.is_always_on(plugin_name)
        info['first_party'] = self.is_bundled(plugin_name)
        info['bundled'] = info['first_party']
        info['has_settings'] = self._has_settings_page(plugin_name)
        info['requires'] = self.get_required_plugins(plugin_name)
        info['missing_dependencies'] = self.get_missing_dependencies(plugin_name)
        info['dependents'] = self.get_dependents(plugin_name)
        info['optional_plugins'] = self.get_optional_plugins(plugin_name)
        info['inactive_optional_plugins'] = self.get_inactive_optional_plugins(plugin_name)

        # Add field type information
        field_types = []
        for field_type in self._call_plugin_hook(plugin_name, 'get_field_types', []) or []:
            field_types.append({
                'type': field_type.type_name,
                'display_name': field_type.display_name,
                'category': field_type.category,
                'description': field_type.description,
                'icon': field_type.icon,
                'version': field_type.version
            })
        info['field_types'] = field_types
        info['failed_hooks'] = dict(self.failed_plugins.get(plugin_name, {}))

        # Add resource usage information
        if hasattr(plugin, 'get_resource_usage'):
            info['resource_usage'] = plugin.get_resource_usage()

        # Add cleanup information
        if hasattr(plugin, 'get_cleanup_info'):
            info['cleanup_info'] = plugin.get_cleanup_info()

        # Add installation tracking
        if plugin_name in self.plugin_installations:
            info['installation_info'] = self.plugin_installations[plugin_name]

        return info

    def get_all_plugin_info(self) -> List[Dict[str, Any]]:
        """Get information about all plugins."""
        return [
            self.get_plugin_info(plugin_name)
            for plugin_name in self.plugins.keys()
        ]

    def list_field_types(self) -> List[str]:
        """Backward-compatible alias for get_field_types()."""
        return self.get_field_types()

    def install_plugin(self, plugin_name: str) -> bool:
        """Run a loaded plugin's install hook."""
        if plugin_name not in self.plugins:
            self.logger.error(f"Plugin {plugin_name} not found")
            return False

        try:
            plugin = self.plugins[plugin_name]
            success = plugin.install()
            if success:
                self.logger.info(f"Plugin {plugin_name} installed successfully")
                self._track_plugin_installation(plugin, 'installed')
            else:
                self.logger.error(f"Plugin {plugin_name} installation failed")
            return success
        except Exception as e:
            self.logger.error(f"Error installing plugin {plugin_name}: {e}", exc_info=True)
            return False

    def lifecycle_block_reason(self, action: str, plugin_name: str) -> Optional[str]:
        """Why ``action`` (activate, deactivate or uninstall) is refused for a plugin, or None if allowed."""
        if plugin_name not in self.plugins:
            return None

        if action == 'deactivate':
            active_dependents = [d for d in self.get_dependents(plugin_name) if d in self.active_plugins]
            if active_dependents:
                return f"{plugin_name} is required by active plugin(s): {', '.join(active_dependents)}."
        elif action == 'activate':
            missing = self.get_missing_dependencies(plugin_name)
            if missing:
                return f"{plugin_name} requires plugin(s) that are not installed: {', '.join(missing)}."
            inactive = [pid for pid in self.get_required_plugins(plugin_name) if pid not in self.active_plugins]
            if inactive:
                return f"{plugin_name} requires plugin(s) that are not active: {', '.join(inactive)}."
        elif action == 'uninstall':
            if self.is_bundled(plugin_name):
                return (
                    f"{plugin_name} is bundled with the application and cannot be uninstalled; "
                    "deactivate it instead."
                )
            dependents = self.get_dependents(plugin_name)
            if dependents:
                return f"{plugin_name} is required by plugin(s): {', '.join(dependents)}."
        return None

    def deactivate_plugin(self, plugin_name: str) -> bool:
        """Deactivate a specific plugin (safe, reversible).

        Raises PluginLifecycleError for plugins that other active plugins depend on.
        """
        if plugin_name not in self.plugins:
            self.logger.error(f"Plugin {plugin_name} not found")
            return False

        reason = self.lifecycle_block_reason('deactivate', plugin_name)
        if reason:
            raise PluginLifecycleError(reason)

        try:
            plugin = self.plugins[plugin_name]

            if hasattr(plugin, 'deactivate') and callable(getattr(plugin, 'deactivate')):
                success = plugin.deactivate()
                if not success:
                    self.logger.error(f"Plugin {plugin_name} deactivation failed")
                    return False

            self.active_plugins.discard(plugin_name)
            self._extract_field_types()
            self._invalidate_form_integration_cache()
            # activate()/deactivate() already (un)register this plugin's packs;
            # re-sync so core + remaining active plugins stay consistent.
            self._sync_validation_packs()
            self._register_section_binding_providers()
            self._track_plugin_installation(plugin, 'deactivated')
            self._save_plugin_states()

            self.logger.info(f"Plugin {plugin_name} deactivated successfully")
            return True

        except Exception as e:
            self.logger.error(f"Error deactivating plugin {plugin_name}: {e}", exc_info=True)
            return False

    def activate_plugin(self, plugin_name: str) -> bool:
        """Activate a specific plugin.

        Raises PluginLifecycleError when a required plugin is not installed or not active.
        """
        if plugin_name not in self.plugins:
            self.logger.error(f"Plugin {plugin_name} not found")
            return False

        reason = self.lifecycle_block_reason('activate', plugin_name)
        if reason:
            raise PluginLifecycleError(reason)

        try:
            plugin = self.plugins[plugin_name]

            if hasattr(plugin, 'activate') and callable(getattr(plugin, 'activate')):
                success = plugin.activate()
                if not success:
                    self.logger.error(f"Plugin {plugin_name} activation failed")
                    return False

            self.active_plugins.add(plugin_name)
            self._extract_field_types()
            self._invalidate_form_integration_cache()
            self._sync_validation_packs()
            self._register_section_binding_providers()
            self._track_plugin_installation(plugin, 'activated')
            self._save_plugin_states()

            self.logger.info(f"Plugin {plugin_name} activated successfully")
            return True

        except Exception as e:
            self.logger.error(f"Error activating plugin {plugin_name}: {e}", exc_info=True)
            return False

    def uninstall_plugin(self, plugin_name: str) -> bool:
        """Uninstall a specific plugin (complete removal, including its files).

        Raises PluginLifecycleError for bundled plugins (their source ships with the app) and
        for plugins other loaded plugins depend on.
        """
        if plugin_name not in self.plugins:
            self.logger.error(f"Plugin {plugin_name} not found")
            return False

        reason = self.lifecycle_block_reason('uninstall', plugin_name)
        if reason:
            raise PluginLifecycleError(reason)

        try:
            plugin = self.plugins[plugin_name]

            if hasattr(plugin, 'cleanup') and callable(getattr(plugin, 'cleanup')):
                success = plugin.cleanup()
                if not success:
                    self.logger.error(f"Plugin {plugin_name} cleanup failed")
                    return False

            # Keep the registry entry (and activation state) when the files cannot be removed,
            # so the admin can see the plugin is still there and retry.
            if not self._remove_plugin_files(plugin_name):
                raise PluginLifecycleError(
                    f"Could not remove the files of plugin {plugin_name}; it was not uninstalled. "
                    "Check file permissions and retry."
                )

            self.active_plugins.discard(plugin_name)
            del self.plugins[plugin_name]
            for registry in (self.plugin_dirs, self.template_dirs, self.static_dirs):
                registry.pop(plugin_name, None)
            self._discovery_cache.clear()
            self._extract_field_types()
            self._invalidate_form_integration_cache()
            self._track_plugin_installation(plugin, 'uninstalled')
            self._save_plugin_states()

            self.logger.info(f"Plugin {plugin_name} uninstalled successfully")
            return True

        except PluginLifecycleError:
            raise
        except Exception as e:
            self.logger.error(f"Error uninstalling plugin {plugin_name}: {e}", exc_info=True)
            return False

    def _remove_plugin_files(self, plugin_name: str) -> bool:
        """Remove a plugin's directory from disk (only directories the manager registered).

        Returns False when the directory exists but could not be fully removed (or lies outside
        the plugin directories); True when it is gone or never existed.
        """
        try:
            plugin_dir = self.plugin_dirs.get(plugin_name)
            if plugin_dir is None:
                plugin_path = self._find_plugin_path(plugin_name)
                plugin_dir = Path(plugin_path) if plugin_path else None

            if not plugin_dir or not plugin_dir.exists():
                self.logger.warning(f"Could not find plugin directory for {plugin_name}")
                return True

            resolved = plugin_dir.resolve()
            roots = [Path(d).resolve() for d in self.plugin_directories]
            if not any(root in resolved.parents for root in roots):
                self.logger.error("Refusing to remove %s: not inside a plugin directory", resolved)
                return False

            shutil.rmtree(plugin_dir)
            if plugin_dir.exists():
                self.logger.error("Plugin directory still exists after removal: %s", plugin_dir)
                return False
            self.logger.info(f"Removed plugin directory: {plugin_dir}")
            return True

        except Exception as e:
            self.logger.error(f"Error removing plugin files for {plugin_name}: {e}", exc_info=True)
            return False

    def reload_plugin(self, plugin_name: str) -> bool:
        """Reload a plugin's code from disk.

        The new version is loaded first; if that fails the running plugin is left untouched.
        Already-registered blueprints keep their old view functions until the next restart.
        """
        if plugin_name not in self.plugins:
            self.logger.error(f"Plugin {plugin_name} not found")
            return False

        try:
            plugin_path = self._find_plugin_path(plugin_name)
            if not plugin_path:
                self.logger.error(f"Failed to reload plugin {plugin_name}: directory not found")
                return False

            for key in [k for k in self._loaded_plugin_modules if k.startswith(f"{plugin_name}_")]:
                del self._loaded_plugin_modules[key]

            new_plugin = self._load_plugin(plugin_path)
            if not new_plugin:
                self.logger.error(f"Failed to reload plugin {plugin_name}")
                return False

            if new_plugin.plugin_id != plugin_name:
                self.logger.error(
                    f"Reloaded plugin_id mismatch: expected '{plugin_name}', got '{new_plugin.plugin_id}'. "
                    "Refusing to overwrite plugin registry entry."
                )
                return False

            self.plugins[plugin_name] = new_plugin
            self._extract_field_types()
            self._invalidate_form_integration_cache()
            self._track_plugin_installation(new_plugin, 'reloaded')
            self.logger.info(f"Plugin {plugin_name} reloaded successfully")
            return True

        except Exception as e:
            self.logger.error(f"Error reloading plugin {plugin_name}: {e}", exc_info=True)
            return False

    def _find_plugin_path(self, plugin_name: str) -> Optional[str]:
        """Find the path to a plugin directory."""
        registered = self.plugin_dirs.get(plugin_name)
        if registered is not None and registered.exists():
            return str(registered)
        for base_dir in self.plugin_directories:
            potential_dir = base_dir / plugin_name
            if potential_dir.exists():
                return str(potential_dir)
        return None

    def reload_plugins(self) -> bool:
        """Reload every plugin from disk, keeping the current activation state.

        Activation state, directories and field types stay readable while the
        plugins are re-imported; only the plugin map is rebuilt. When the reload
        fails the previous registry is restored.
        """
        previous_plugins = self.plugins
        try:
            current_active = set(self.active_plugins)

            self.plugins = {}
            self._loaded_plugin_modules.clear()
            self._discovery_cache.clear()
            self._raw_active_tokens = sorted(current_active)

            self.load_plugins()
            self._invalidate_form_integration_cache()

            self.logger.info("All plugins reloaded successfully")
            return True

        except Exception as e:
            self.plugins = previous_plugins
            self.active_plugins = set(current_active) if 'current_active' in locals() else self.active_plugins
            self._extract_field_types()
            self.logger.error(f"Error reloading plugins: {e}", exc_info=True)
            return False

    def is_plugin_active(self, plugin_name: str) -> bool:
        """Check if a plugin is currently active."""
        return plugin_name in self.active_plugins

    def get_plugin_status(self, plugin_name: str) -> str:
        """Get the current status of a plugin."""
        if plugin_name not in self.plugins:
            return "not_installed"
        elif plugin_name in self.active_plugins:
            return "active"
        else:
            return "inactive"

    def get_field_types(self) -> List[str]:
        """Get list of all available field type names."""
        return list(self.field_types.keys())

    def list_active_field_types(self) -> List[str]:
        """Get list of field types from active plugins."""
        return list(self.field_types.keys())

    def get_field_type(self, field_type_name: str) -> Optional[BaseFieldType]:
        """Get a specific field type by name."""
        return self.field_types.get(field_type_name)

    def get_field_type_any(self, field_type_name: str) -> Optional[BaseFieldType]:
        """Field type by name from any loaded plugin, active or not (first plugin wins)."""
        active = self.field_types.get(field_type_name)
        if active is not None:
            return active
        for plugin_id in sorted(self.plugins):
            plugin = self.plugins[plugin_id]
            try:
                candidates = plugin.get_field_types()
            except Exception as exc:
                self.logger.warning("get_field_types failed for plugin %s: %s", plugin_id, exc)
                continue
            for field_type in candidates:
                if field_type.type_name == field_type_name:
                    return field_type
        return None

    def get_field_type_config(self, field_type_name: str) -> Optional[Dict[str, Any]]:
        """Get configuration for a specific field type."""
        field_type = self.get_field_type(field_type_name)
        if not field_type:
            return None

        return {
            'type_name': field_type.type_name,
            'display_name': field_type.display_name,
            'category': field_type.category,
            'description': field_type.description,
            'icon': field_type.icon,
            'version': field_type.version,
            'form_builder_config': field_type.get_form_builder_config(),
            'entry_form_config': field_type.get_entry_form_config(),
            'validation_rules': field_type.get_validation_rules(),
            'condition_types': field_type.get_condition_types(),
            'data_storage_config': field_type.get_data_storage_config(),
            'translation_config': field_type.get_translation_config(),
            'js_dependencies': field_type.get_js_dependencies(),
            'css_dependencies': field_type.get_css_dependencies(),
            'external_dependencies': field_type.get_external_dependencies()
        }

    def get_all_field_type_configs(self) -> List[Dict[str, Any]]:
        """Get configurations for all field types."""
        configs = []
        for field_type_name in self.field_types:
            config = self.get_field_type_config(field_type_name)
            if config:
                configs.append(config)
        return configs

    def get_plugin_cleanup_info(self, plugin_name: str) -> Optional[Dict[str, Any]]:
        """Get cleanup information for a specific plugin."""
        if plugin_name not in self.plugins:
            return None

        plugin = self.plugins[plugin_name]
        if hasattr(plugin, 'get_cleanup_info'):
            return plugin.get_cleanup_info()
        return None

    def get_plugin_resource_usage(self, plugin_name: str) -> Optional[Dict[str, Any]]:
        """Get resource usage information for a specific plugin."""
        if plugin_name not in self.plugins:
            return None

        plugin = self.plugins[plugin_name]
        if hasattr(plugin, 'get_resource_usage'):
            return plugin.get_resource_usage()
        return None

    def get_plugin_installation_history(self, plugin_name: str) -> Optional[Dict[str, Any]]:
        """Get installation history for a specific plugin."""
        return self.plugin_installations.get(plugin_name)

    def get_all_plugin_installations(self) -> Dict[str, Dict[str, Any]]:
        """Get installation history for all plugins."""
        return self.plugin_installations.copy()

    def register_admin_feature_blueprints(self) -> None:
        """Register blueprints for admin-feature plugins (activation-gated like form plugins).

        Each plugin may contribute a primary blueprint (``get_blueprint()``) plus any
        number of additional blueprints (``get_additional_blueprints()``) — e.g. a
        plugin that owns a dedicated import-wizard blueprint or a legacy-redirect
        blueprint alongside its main one. Inactive plugins still register routes so
        activation takes effect without a restart; the activation guard returns 404.
        """
        registered: list[str] = []
        for plugin_id, plugin in list(self.plugins.items()):
            try:
                if not plugin.is_admin_feature():
                    continue
            except Exception as exc:
                self.logger.error("Plugin %s failed in is_admin_feature(); skipping: %s", plugin_id, exc)
                self.failed_plugins.setdefault(plugin_id, {})['is_admin_feature'] = f"{type(exc).__name__}: {exc}"
                continue

            blueprints = []
            primary = self._call_plugin_hook(plugin_id, 'get_blueprint')
            if primary is not None:
                blueprints.append(primary)
            blueprints.extend(self._call_plugin_hook(plugin_id, 'get_additional_blueprints', []) or [])
            if not blueprints:
                continue

            plugin_registered = False
            for blueprint in blueprints:
                if blueprint is None:
                    continue
                self.blueprint_plugin_ids[blueprint.name] = plugin_id
                if blueprint.name in self.app.blueprints:
                    continue
                try:
                    self.app.register_blueprint(blueprint)
                    plugin_registered = True
                except Exception as exc:
                    if "has already been registered" not in str(exc):
                        self.logger.error(
                            "Failed to register admin-feature blueprint for %s: %s",
                            plugin_id,
                            exc,
                        )
            if plugin_registered:
                registered.append(plugin_id)

        if registered:
            self.logger.info(
                "Admin-feature routes: Registered %s blueprints [%s]",
                len(registered),
                ", ".join(registered),
            )

    def prepare_entry_values(self, assignment_entity_status, existing_data) -> None:
        """Let active plugins replace values shown on an assignment form. A failing plugin is skipped."""
        if not isinstance(existing_data, dict):
            return
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                plugin.prepare_entry_values(assignment_entity_status, existing_data)
            except Exception as exc:
                self.logger.warning("prepare_entry_values failed for plugin %s: %s", plugin_id, exc)

    def save_entry_extras(self, assignment_entity_status, form) -> Optional[str]:
        """Let active plugins store their own posted fields. The first error message stops the save."""
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                error = plugin.save_entry_extras(assignment_entity_status, form)
            except Exception:
                self.logger.exception("save_entry_extras failed for plugin %s", plugin_id)
                raise
            if isinstance(error, str) and error:
                return error
        return None

    def after_entry_save(self, assignment_entity_status, form) -> None:
        """Tell active plugins a form was saved. A failing plugin fails the save."""
        for plugin_id, plugin in self._integrating_plugins().items():
            hook = getattr(plugin, "after_entry_save", None)
            if not callable(hook):
                continue
            try:
                hook(assignment_entity_status, form)
            except Exception:
                self.logger.exception("after_entry_save failed for plugin %s", plugin_id)
                raise

    def export_hidden_item_ids(self, assignment_entity_status) -> set:
        """Form item ids active plugins keep out of an assignment's exports."""
        hidden: set = set()
        for plugin_id, plugin in self._integrating_plugins().items():
            hook = getattr(plugin, "get_export_hidden_item_ids", None)
            if not callable(hook):
                continue
            try:
                for item_id in hook(assignment_entity_status) or []:
                    hidden.add(int(item_id))
            except Exception as exc:
                self.logger.warning("get_export_hidden_item_ids failed for plugin %s: %s", plugin_id, exc)
        return hidden

    def api_hidden_item_ids(self) -> set:
        """Form item ids active plugins keep out of the data API."""
        hidden: set = set()
        for plugin_id, plugin in self._integrating_plugins().items():
            hook = getattr(plugin, "get_api_hidden_item_ids", None)
            if not callable(hook):
                continue
            try:
                hidden.update(int(item_id) for item_id in hook() or [])
            except Exception as exc:
                self.logger.warning("get_api_hidden_item_ids failed for plugin %s: %s", plugin_id, exc)
        return hidden

    def api_data_tables(self, scope: dict) -> dict:
        """Tables active plugins add to the data API, keyed by table name."""
        tables: dict = {}
        for plugin_id, plugin in self._integrating_plugins().items():
            hook = getattr(plugin, "get_api_data_tables", None)
            if not callable(hook):
                continue
            try:
                contributed = hook(scope) or {}
            except Exception as exc:
                self.logger.warning("get_api_data_tables failed for plugin %s: %s", plugin_id, exc)
                continue
            if not isinstance(contributed, dict):
                continue
            for name, rows in contributed.items():
                if isinstance(name, str) and name and isinstance(rows, list):
                    tables[name] = [row for row in rows if isinstance(row, dict)]
        return tables

    def export_blocks(self, assignment_entity_status) -> list:
        """Well-formed export tables active plugins add to an assignment's exports."""
        blocks: list = []
        for plugin_id, plugin in self._integrating_plugins().items():
            hook = getattr(plugin, "get_export_blocks", None)
            if not callable(hook):
                continue
            try:
                contributed = hook(assignment_entity_status) or []
            except Exception as exc:
                self.logger.warning("get_export_blocks failed for plugin %s: %s", plugin_id, exc)
                continue
            for block in contributed:
                if not isinstance(block, dict) or not isinstance(block.get("rows"), list):
                    continue
                columns = [str(column) for column in (block.get("columns") or [])]
                rows = [
                    ["" if cell is None else str(cell) for cell in row]
                    for row in block["rows"]
                    if isinstance(row, (list, tuple))
                ]
                blocks.append({"title": str(block.get("title") or ""), "columns": columns, "rows": rows})
        return blocks

    def entry_form_header_html(self, assignment_entity_status) -> Markup:
        """Header buttons active plugins add to an assignment form. A failing plugin is skipped."""
        parts: list = []
        for plugin_id, plugin in self._integrating_plugins().items():
            contribute = getattr(plugin, "get_entry_form_header_html", None)
            if not callable(contribute):
                continue
            try:
                html = contribute(assignment_entity_status)
            except Exception as exc:
                self.logger.warning("get_entry_form_header_html failed for plugin %s: %s", plugin_id, exc)
                continue
            if isinstance(html, str) and html.strip():
                parts.append(html)
        return Markup("".join(parts))

    def section_heading_html(self, section, surface: str) -> Markup:
        """Chips active plugins place beside a section title. A failing plugin is skipped."""
        parts: list = []
        for plugin_id, plugin in self._integrating_plugins().items():
            contribute = getattr(plugin, "get_section_heading_html", None)
            if not callable(contribute):
                continue
            try:
                html = contribute(section, surface=surface)
            except Exception as exc:
                self.logger.warning(
                    "get_section_heading_html failed for plugin %s: %s", plugin_id, exc
                )
                continue
            if isinstance(html, str) and html.strip():
                parts.append(html)
        return Markup("".join(parts))

    def entry_form_assets(self, template_id=None) -> list:
        """Stylesheets and scripts active plugins contribute to an assignment form."""
        try:
            template_id = int(template_id) if template_id is not None else None
        except (TypeError, ValueError):
            template_id = None
        assets: list = []
        for plugin in self._integrating_plugins().values():
            contribute = getattr(plugin, "get_entry_form_assets", None)
            if not callable(contribute):
                continue
            try:
                contributed = contribute(template_id) or []
            except Exception as exc:
                self.logger.warning(
                    "get_entry_form_assets failed for plugin %s: %s",
                    getattr(plugin, "plugin_id", plugin),
                    exc,
                )
                continue
            for asset in contributed:
                if not isinstance(asset, dict):
                    continue
                kind = asset.get("kind")
                url = asset.get("url")
                if kind in ("stylesheet", "script") and isinstance(url, str) and url:
                    assets.append({"kind": kind, "url": url})
        return assets

    def calculated_list_adapter_specs(self) -> list:
        """Lookup adapters entry forms should load before calculated lists initialise."""
        specs = []
        form_integration = getattr(self.app, 'form_integration', None)
        if form_integration is None:
            return specs
        try:
            lookup_lists = form_integration.get_plugin_lookup_lists() or []
        except Exception as exc:
            self.logger.warning('calculated list adapters unavailable: %s', exc)
            return specs
        for item in lookup_lists:
            if not isinstance(item, dict):
                continue
            module = item.get('calculated_list_adapter')
            list_id = item.get('id')
            if module and list_id:
                specs.append({'id': list_id, 'module': module})
        return specs

    def register_context_processors(self) -> None:
        @self.app.context_processor
        def inject_plugin_admin_context():
            return {
                "data_explorer_extension_tabs": self.get_data_explorer_tabs(),
            }

        @self.app.template_global('calculated_list_adapters')
        def calculated_list_adapters():
            return self.calculated_list_adapter_specs()

        @self.app.template_global('plugin_entry_form_assets')
        def plugin_entry_form_assets(template_id=None):
            return self.entry_form_assets(template_id)

        @self.app.template_global('plugin_entry_form_header')
        def plugin_entry_form_header(assignment_entity_status=None):
            if assignment_entity_status is None:
                return Markup("")
            return self.entry_form_header_html(assignment_entity_status)

        @self.app.template_global('plugin_section_heading')
        def plugin_section_heading(section=None, surface="entry"):
            if section is None:
                return Markup("")
            return self.section_heading_html(section, surface)

        @self.app.template_global('plugin_nav_items')
        def plugin_nav_items(section: str):
            self.sync_activation_state_throttled()
            return self.get_nav_items(section)

        @self.app.template_global('is_plugin_active')
        def is_plugin_active(plugin_id: str) -> bool:
            self.sync_activation_state_throttled()
            return self.is_plugin_active(plugin_id)

    def list_embed_visuals(self) -> list[dict[str, str]]:
        """Visuals plugins offer when an admin creates embed content.

        Each item includes the external URL for ``EmbedVisual.endpoint``.
        """
        from flask import url_for

        offered: list[dict[str, str]] = []
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                visuals = plugin.get_embed_visuals() or []
            except Exception as exc:
                self.logger.warning("get_embed_visuals failed for plugin %s: %s", plugin_id, exc)
                continue
            for visual in visuals:
                try:
                    url = url_for(visual.endpoint, _external=True)
                except Exception as exc:
                    self.logger.warning(
                        "Embed visual %s has no URL (%s): %s",
                        getattr(visual, "visual_id", visual),
                        getattr(visual, "endpoint", ""),
                        exc,
                    )
                    continue
                offered.append(
                    {
                        "id": visual.visual_id,
                        "title": visual.title,
                        "description": visual.description,
                        "category": visual.category,
                        "aspect_ratio": visual.aspect_ratio,
                        "endpoint": visual.endpoint,
                        "url": url,
                    }
                )
        return offered

    def get_data_explorer_tabs(self) -> List[DataExplorerTabConfig]:
        cached = self._data_explorer_tabs_cache
        if cached is None:
            tabs: List[DataExplorerTabConfig] = []
            for plugin in self._integrating_plugins().values():
                try:
                    contributed = plugin.get_data_explorer_tabs() or []
                except Exception as exc:
                    self.logger.warning(
                        "get_data_explorer_tabs failed for plugin %s: %s",
                        getattr(plugin, "plugin_id", plugin),
                        exc,
                    )
                    continue
                tabs.extend(contributed)
            cached = sorted(tabs, key=lambda tab: tab.priority)
            self._data_explorer_tabs_cache = cached
        return list(cached)

    def get_list_option_count(self, list_id: str, form_item: Any, aes: Any) -> Optional[int]:
        """First definite option count a loaded plugin gives for one of its lookup lists."""
        for plugin_id, plugin in self.plugins.items():
            try:
                count = plugin.get_list_option_count(list_id, form_item, aes)
            except Exception as exc:
                self.logger.warning("get_list_option_count failed for plugin %s: %s", plugin_id, exc)
                continue
            if count is not None:
                return count
        return None

    def materialize_document(self, document: Any) -> tuple[bool, Optional[str]]:
        """Let loaded plugins fetch a missing document file; the first one that claims it wins."""
        for plugin_id, plugin in self.plugins.items():
            try:
                outcome = plugin.materialize_document(document)
            except Exception as exc:
                self.logger.warning("materialize_document failed for plugin %s: %s", plugin_id, exc)
                continue
            if outcome and (outcome[0] or outcome[1]):
                return outcome
        return False, None

    def get_ai_tool_sets(self) -> List[AiToolSet]:
        """AI tool sets of every loaded plugin. Availability per request is up to each set."""
        sets: List[AiToolSet] = []
        for plugin_id, plugin in self.plugins.items():
            try:
                tool_set = plugin.get_ai_tools()
            except Exception as exc:
                self.logger.warning("get_ai_tools failed for plugin %s: %s", plugin_id, exc)
                continue
            if tool_set is not None:
                sets.append(tool_set)
        return sets

    def get_matrix_detail_lines(self, **context: Any) -> List[Dict[str, Any]]:
        """Matrix cells described by the first active plugin that recognises the matrix."""
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                lines = plugin.get_matrix_detail_lines(**context)
            except Exception as exc:
                self.logger.debug("get_matrix_detail_lines failed for plugin %s: %s", plugin_id, exc)
                continue
            if lines:
                return lines
        return []

    def build_matrix_line_verdicts(self, lines: Any, **context: Any) -> List[Dict[str, Any]]:
        """Per-cell verdicts from the first active plugin that recognises the lines."""
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                verdicts = plugin.build_matrix_line_verdicts(lines, **context)
            except Exception as exc:
                self.logger.debug("build_matrix_line_verdicts failed for plugin %s: %s", plugin_id, exc)
                continue
            if verdicts:
                return verdicts
        return []

    def get_mobile_handler(self, name: str) -> Optional[Callable[..., Any]]:
        """Mobile API handler ``name`` from an active plugin, or None when no active plugin offers it."""
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                handlers = plugin.get_mobile_handlers()
            except Exception as exc:
                self.logger.warning("get_mobile_handlers failed for plugin %s: %s", plugin_id, exc)
                continue
            handler = handlers.get(name) if handlers else None
            if handler is not None:
                return handler
        return None

    def get_nav_items(self, section: Optional[str] = None) -> List[NavItem]:
        """Sidebar links contributed by active plugins, ordered by priority then label."""
        cached = self._nav_items_cache
        if cached is None:
            items: List[NavItem] = []
            for plugin_id, plugin in self._integrating_plugins().items():
                try:
                    items.extend(plugin.get_nav_items() or [])
                except Exception as exc:
                    self.logger.warning("get_nav_items failed for plugin %s: %s", plugin_id, exc)
            cached = sorted(items, key=lambda item: (item.priority, str(item.label)))
            self._nav_items_cache = cached
        return [item for item in cached if section is None or item.section == section]

    def get_documentation_sources(self) -> List[PluginDocsSource]:
        """Documentation pages for plugins that are currently active."""
        sources: List[PluginDocsSource] = []
        seen: Set[str] = set()
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                source = plugin.get_documentation_source()
            except Exception as exc:
                self.logger.warning("get_documentation_source failed for plugin %s: %s", plugin_id, exc)
                continue
            if source is None:
                continue
            category = (source.category or "").strip().lower()
            if not category or category in seen:
                continue
            seen.add(category)
            sources.append(source)
        return sources

    def get_data_explorer_permission_codes(self) -> List[str]:
        codes = list(CORE_DATA_EXPLORER_PERMISSIONS)
        for tab in self.get_data_explorer_tabs():
            if tab.permission not in codes:
                codes.append(tab.permission)
        return codes

    def get_all_seed_permissions(self) -> List[tuple[str, str, str]]:
        catalog: List[tuple[str, str, str]] = []
        seen: Set[str] = set()
        for plugin_id, plugin in self.plugins.items():
            try:
                perms = plugin.get_seed_permissions() or []
            except Exception as exc:
                self.logger.warning("get_seed_permissions failed for plugin %s: %s", plugin_id, exc)
                continue
            for perm in perms:
                if perm.code in seen:
                    continue
                seen.add(perm.code)
                catalog.append((perm.code, perm.name, perm.description))
        return catalog

    def national_society_columns(self, societies) -> tuple[list[dict], dict[int, dict]]:
        """Column definitions and per-society values plugins add to the NSs table.

        Returns ``(columns, values_by_id)``. A failing plugin contributes nothing.
        Column headers are the strings the plugin returned (already translated).
        """
        specs: List[NationalSocietyGridColumn] = []
        seen: Set[str] = set()
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                contributed = plugin.get_national_society_columns() or []
            except Exception as exc:
                self.logger.warning(
                    "get_national_society_columns failed for plugin %s: %s",
                    plugin_id,
                    exc,
                )
                continue
            for column in contributed:
                field = getattr(column, "field", "") or ""
                if (
                    not isinstance(column, NationalSocietyGridColumn)
                    or field in seen
                    or field in _RESERVED_NS_FIELDS
                    or field.startswith(("name_", "part_of_"))
                    or not _NS_COLUMN_FIELD_RE.match(field)
                ):
                    continue
                seen.add(field)
                specs.append(column)

        columns = [
            {
                "field": column.field,
                "header": str(column.header),
                "hide": bool(column.hide),
                "width": int(column.width),
                "min_width": int(column.min_width),
                "max_width": int(column.max_width),
                "kind": column.kind if column.kind in _NS_COLUMN_KINDS else "text",
            }
            for column in specs
        ]
        values: Dict[int, dict] = {}
        for society in societies or []:
            society_id = getattr(society, "id", None)
            if society_id is None:
                continue
            values[int(society_id)] = {
                column.field: _national_society_column_value(society, column) for column in specs
            }
        return columns, values

    def get_assignment_badges(self, assignment_entity_statuses) -> Dict[int, list]:
        """Badges plugins add to dashboard cards, keyed by AssignmentEntityStatus id. A failing plugin adds none."""
        merged: Dict[int, list] = {}
        if not assignment_entity_statuses:
            return merged
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                result = plugin.get_assignment_badges(assignment_entity_statuses) or {}
            except Exception as exc:
                self.logger.warning("get_assignment_badges failed for plugin %s: %s", plugin_id, exc)
                continue
            for aes_id, badges in result.items():
                merged.setdefault(int(aes_id), []).extend(badges)
        return merged

    def get_project_report_answers(self, reports) -> Dict[int, dict]:
        """Answers plugins supply for project reports (see BasePlugin hook), keyed by AES id. A failing plugin adds none."""
        merged: Dict[int, dict] = {}
        if not reports:
            return merged
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                result = plugin.get_project_report_answers(reports) or {}
            except Exception as exc:
                self.logger.warning("get_project_report_answers failed for plugin %s: %s", plugin_id, exc)
                continue
            for aes_id, answers in result.items():
                merged.setdefault(int(aes_id), {}).update(answers)
        return merged

    def project_report_types(self, project) -> list:
        """Report slots active plugins offer for this project. The first plugin to claim a slot wins."""
        merged = []
        seen = set()
        if project is None:
            return merged
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                items = plugin.get_project_report_types(project) or []
            except Exception as exc:
                self.logger.warning("get_project_report_types failed for plugin %s: %s", plugin_id, exc)
                continue
            for item in items:
                slot = str((item or {}).get("slot") or "").strip()
                if not slot or slot in seen:
                    continue
                seen.add(slot)
                merged.append(item)
        return merged

    def assignment_workflow_calendar(self, assignment_entity_status) -> Optional[dict]:
        """Deadline steps the first claiming plugin adds to Workflow progress. A failing plugin is skipped."""
        if assignment_entity_status is None:
            return None
        for plugin_id, plugin in self._integrating_plugins().items():
            contribute = getattr(plugin, "get_assignment_workflow_calendar", None)
            if not callable(contribute):
                continue
            try:
                calendar = contribute(assignment_entity_status)
            except Exception as exc:
                self.logger.warning(
                    "get_assignment_workflow_calendar failed for plugin %s: %s", plugin_id, exc
                )
                continue
            annotated = _annotate_workflow_calendar(calendar, assignment_entity_status)
            if annotated:
                return annotated
        return None

    def project_report_audience_ids(self, project, slot: str) -> list:
        """Access Group ids plugins require for this project report, in plugin order, without duplicates."""
        found = []
        seen = set()
        if project is None:
            return found
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                role_ids = plugin.project_report_audience(project, slot) or []
            except Exception as exc:
                self.logger.warning("project_report_audience failed for plugin %s: %s", plugin_id, exc)
                continue
            for role_id in role_ids:
                try:
                    role_id = int(role_id)
                except (TypeError, ValueError):
                    continue
                if role_id in seen:
                    continue
                seen.add(role_id)
                found.append(role_id)
        return found

    def get_all_seed_roles(self) -> List[Dict[str, Any]]:
        roles: List[Dict[str, Any]] = []
        for plugin_id, plugin in self.plugins.items():
            try:
                plugin_roles = plugin.get_seed_roles() or []
            except Exception as exc:
                self.logger.warning("get_seed_roles failed for plugin %s: %s", plugin_id, exc)
                continue
            for role in plugin_roles:
                roles.append(
                    {
                        "code": role.code,
                        "name": role.name,
                        "description": role.description,
                        "permission_codes": list(role.permission_codes),
                    }
                )
        return roles

    def _build_csp_index(self) -> Dict[str, List[CspOverride]]:
        index: Dict[str, List[CspOverride]] = {}
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                overrides = plugin.get_csp_overrides() or []
            except Exception as exc:
                self.logger.warning("get_csp_overrides failed for plugin %s: %s", plugin_id, exc)
                continue
            for override in overrides:
                for problem in lint_csp_policy(override.policy):
                    self.logger.warning(
                        "CSP override for %s from plugin %s: %s", override.endpoint, plugin_id, problem
                    )
                index.setdefault(override.endpoint, []).append(override)
        return index

    def get_csp_override(self, endpoint: Optional[str], path: str) -> Optional[CspOverride]:
        if not endpoint:
            return None
        index = self._csp_index
        if index is None:
            index = self._csp_index = self._build_csp_index()
        for override in index.get(endpoint, ()):
            if override.path_predicate(path):
                return override
        return None

    def get_panel_render_context(
        self, plugin_id: str, flags: dict[str, bool], first_tab: str
    ) -> Dict[str, Any]:
        plugin = self._integrating_plugins().get(plugin_id)
        if plugin is None:
            return {}
        return plugin.get_panel_render_context(flags, first_tab)

    def get_api_endpoints(self) -> List[Dict[str, Any]]:
        """Collect API Management registry rows from every active plugin."""
        catalog: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for plugin_id, plugin in self._integrating_plugins().items():
            try:
                endpoints = plugin.get_api_endpoints() or []
            except Exception as exc:
                self.logger.warning("get_api_endpoints failed for plugin %s: %s", plugin_id, exc)
                continue
            for ep in endpoints:
                if not isinstance(ep, dict):
                    continue
                path = (ep.get("path") or "").strip()
                if not path or path in seen:
                    continue
                seen.add(path)
                row = dict(ep)
                row.setdefault("plugin_id", plugin_id)
                catalog.append(row)
        return catalog
