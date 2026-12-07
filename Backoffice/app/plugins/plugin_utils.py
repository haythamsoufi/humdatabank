# Backoffice/app/plugins/plugin_utils.py

"""
Utility functions and classes for plugin development.
This module provides common functionality that plugins can use to reduce code duplication.
"""

import copy
import hashlib
import logging
import re
import threading
import traceback
import sys
import importlib.util
from pathlib import Path
from typing import Dict, Any, Optional, List, Callable
from functools import wraps
from flask import current_app, request
from markupsafe import escape
from app.utils.api.api_responses import json_ok, json_server_error
from app.utils.api.api_helpers import get_json_safe
from app.utils.http.request_utils import is_json_request
from flask_login import current_user, login_required
from app.routes.admin.shared import permission_required
import json

PLUGIN_MANAGE_PERMISSION = 'admin.plugins.manage'

# Shown instead of stored secrets (API keys). Saving this value back keeps the stored secret.
REDACTED_SECRET = '********'


from app.plugins.secret_store import SECRET_KEY_NAME_RE as _SECRET_KEY_NAME_RE, is_secret_key as _is_secret_key


def redact_secrets(config: Dict[str, Any], secret_paths) -> Dict[str, Any]:
    """Copy of ``config`` with every non-empty secret replaced by ``REDACTED_SECRET``.

    A value is a secret when its key path is listed in ``secret_paths`` (tuples of keys) or
    when a string value sits under a key whose name looks like a credential
    (``*_api_key``, ``*_token``, ``*secret*``, ``*password*``...). The name rule is a safety net
    for fields a plugin forgot to declare.
    """
    redacted = copy.deepcopy(config)
    declared = {tuple(path) for path in secret_paths}

    def walk(node: Any, path: tuple, secret_context: bool) -> Any:
        # Lists are transparent for declared paths: ("providers", "api_key") covers every
        # item of a ``providers`` list, and a list under a secret-looking key (``"tokens": [...]``)
        # has every string masked. A dict resets the name rule to its own keys, so
        # ``api_keys: {"public_id": ...}`` is only masked where declared or credential-named.
        if isinstance(node, dict):
            for key, value in list(node.items()):
                node[key] = walk(value, path + (key,), _is_secret_key(key))
            return node
        if isinstance(node, list):
            for index, value in enumerate(node):
                node[index] = walk(value, path, secret_context)
            return node
        if node and (path in declared or (secret_context and isinstance(node, str))):
            return REDACTED_SECRET
        return node

    return walk(redacted, (), False)


def restore_secrets(new_config: Dict[str, Any], current_config: Dict[str, Any], secret_paths) -> Dict[str, Any]:
    """Replace ``REDACTED_SECRET`` placeholders in ``new_config`` with the stored values.

    Dicts are matched by key and lists by index (a placeholder in a list item is restored from
    the stored item at the same position, or becomes ``''`` when there is none).
    """
    restored = copy.deepcopy(new_config)

    def walk(node: Any, stored: Any) -> Any:
        if isinstance(node, dict):
            for key, value in list(node.items()):
                stored_value = stored.get(key) if isinstance(stored, dict) else None
                node[key] = walk(value, stored_value)
            return node
        if isinstance(node, list):
            for index, value in enumerate(node):
                stored_value = stored[index] if isinstance(stored, list) and index < len(stored) else None
                node[index] = walk(value, stored_value)
            return node
        if node == REDACTED_SECRET:
            return stored if stored is not None and not isinstance(stored, (dict, list)) else ''
        return node

    return walk(restored, current_config)


_AUDIT_MAX_KEYS = 50
_AUDIT_MAX_VALUE_LEN = 200
_AUDIT_MASK = '***'


def _flatten_config(node: Any, path: tuple = ()) -> Dict[tuple, Any]:
    """Leaf values of nested dicts/lists keyed by their key path (list items use their index)."""
    if isinstance(node, dict):
        leaves: Dict[tuple, Any] = {}
        for key, value in node.items():
            leaves.update(_flatten_config(value, path + (key,)))
        return leaves
    if isinstance(node, (list, tuple)):
        leaves = {}
        for index, value in enumerate(node):
            leaves.update(_flatten_config(value, path + (index,)))
        return leaves
    return {path: node}


def summarize_config_changes(before: Any, after: Any, secret_paths=()) -> Dict[str, Dict[str, Any]]:
    """Changed keys between two plugin configs, secrets masked, for the admin audit trail.

    Returns ``{"old": {key: value}, "new": {key: value}}`` with dotted key paths. Only keys whose
    value differs are included. A value is masked when its path is declared in ``secret_paths`` or
    any key on the path looks like a credential name.
    """
    declared = {tuple(p) for p in secret_paths}
    flat_before = _flatten_config(before if before is not None else {})
    flat_after = _flatten_config(after if after is not None else {})
    old: Dict[str, Any] = {}
    new: Dict[str, Any] = {}

    def render(path: tuple, value: Any) -> Any:
        if value is None:
            return None
        key_path = tuple(part for part in path if not isinstance(part, int))
        if key_path in declared or any(_is_secret_key(part) for part in path):
            return _AUDIT_MASK if value not in ('', None) else ''
        text = value if isinstance(value, (bool, int, float)) else str(value)
        if isinstance(text, str) and len(text) > _AUDIT_MAX_VALUE_LEN:
            text = text[:_AUDIT_MAX_VALUE_LEN] + '...'
        return text

    for path in sorted(set(flat_before) | set(flat_after), key=lambda p: tuple(str(x) for x in p)):
        if flat_before.get(path) == flat_after.get(path):
            continue
        if len(new) >= _AUDIT_MAX_KEYS:
            new['...'] = 'more keys changed'
            break
        dotted = '.'.join(str(part) for part in path) or '(root)'
        old[dotted] = render(path, flat_before.get(path))
        new[dotted] = render(path, flat_after.get(path))
    return {'old': old, 'new': new}


def audit_plugin_settings_change(plugin_id: str, before: Any, after: Any, secret_paths=(), *, source: str = 'settings') -> None:
    """Record a plugin settings/config change in the admin audit trail (changed keys only, secrets masked).

    Never raises: auditing must not break the save. No entry is written when nothing changed.
    """
    try:
        from app.services.platform.user_analytics_service import log_admin_action

        summary = summarize_config_changes(before, after, secret_paths)
        if not summary['new']:
            return
        touched_secret = any(value == _AUDIT_MASK for value in summary['new'].values())
        log_admin_action(
            'plugin_settings_update',
            f'Plugin {plugin_id}: settings changed ({len(summary["new"])} key(s)) via {source}',
            target_type='plugin',
            target_description=plugin_id,
            old_values=summary['old'],
            new_values={'plugin_id': plugin_id, 'changed': summary['new']},
            risk_level='high' if touched_secret else 'medium',
        )
    except Exception as exc:  # pragma: no cover - defensive
        logging.getLogger(__name__).warning('Could not audit settings change of plugin %s: %s', plugin_id, exc)


_SECRET_QUERY_PARAM_RE = re.compile(
    r"([?&](?:[\w.-]*(?:key|token|secret|password|passwd|signature|sig|auth|credential)[\w.-]*))=([^&\s\"'#)]*)",
    re.IGNORECASE,
)


def scrub_secrets_in_text(text: Any) -> str:
    """Mask credential-looking query-string values (``?key=...``, ``&access_token=...``) in free text."""
    return _SECRET_QUERY_PARAM_RE.sub(r"\1=***", str(text))


def safe_request_error(exc: BaseException) -> str:
    """Log-safe description of an HTTP client error.

    ``requests`` / ``urllib3`` exceptions embed the full request URL, which
    carries API keys passed as query parameters.
    """
    return f"{type(exc).__name__}: {scrub_secrets_in_text(exc)}"


def _plugin_config_payload():
    """Read a plugin config POST, including a base64 WAF envelope."""
    from app.utils.http.request_utils import unwrap_waf_json_envelope

    return unwrap_waf_json_envelope(get_json_safe())


def load_plugin_config(
    module_dir,
    plugin_id: str,
    *,
    config_filename: str = "config.py",
    config_attr: str = "plugin_config",
    log: Optional[logging.Logger] = None,
):
    """
    Load a plugin config object from its config module directory.

    Uses importlib file loading with a DbPluginConfig fallback when the module
    cannot be loaded (same pattern as interactive_map and emergency_operations).
    """
    from app.plugins.db_config import DbPluginConfig

    log = log or logging.getLogger(__name__)
    module_dir = Path(module_dir)
    config_file = module_dir / config_filename

    try:
        if not config_file.exists():
            raise ImportError(f"Config file not found: {config_file}")

        spec_name = f"{plugin_id}_config"
        spec = importlib.util.spec_from_file_location(spec_name, config_file)
        if not spec or not spec.loader:
            raise ImportError("Could not create spec for config module")

        config_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(config_module)

        if not hasattr(config_module, config_attr):
            raise ImportError(f"{config_attr} not found in config module")

        return getattr(config_module, config_attr)
    except Exception as exc:
        log.warning(
            "%s: Could not load config from %s, using DbPluginConfig fallback: %s",
            plugin_id,
            config_file,
            exc,
        )
        return DbPluginConfig(plugin_id, {})


class PluginError(Exception):
    """Base exception class for plugin-related errors."""

    def __init__(self, message: str, plugin_name: str = None, error_code: str = None):
        super().__init__(message)
        self.plugin_name = plugin_name
        self.error_code = error_code
        self.message = message


class PluginConfigError(PluginError):
    """Exception raised for plugin configuration errors."""
    pass


class PluginRouteError(PluginError):
    """Exception raised for plugin route errors."""
    pass


def plugin_error_handler(plugin_name: str):
    """Decorator for standardized plugin error handling."""
    def decorator(func: Callable):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except PluginError as e:
                current_app.logger.error(f"Plugin error in {plugin_name}.{func.__name__}: {e.message}")
                if request and is_json_request():
                    return json_server_error(
                        e.message,
                        success=False,
                        error=e.message,
                        plugin=e.plugin_name or plugin_name,
                        error_code=e.error_code or 'PLUGIN_ERROR'
                    )
                else:
                    return f"<div class='plugin-error'>Error in {escape(plugin_name)}: {escape(e.message)}</div>", 500
            except Exception as e:
                error_msg = f"Unexpected error in {plugin_name}.{func.__name__}: {str(e)}"
                current_app.logger.error(error_msg, exc_info=True)
                if request and is_json_request():
                    return json_server_error(
                        'Internal plugin error',
                        success=False,
                        error='Internal plugin error',
                        plugin=plugin_name,
                        error_code='UNEXPECTED_ERROR'
                    )
                else:
                    return f"<div class='plugin-error'>Internal error in {escape(plugin_name)}</div>", 500
        return wrapper
    return decorator


def plugin_route_wrapper(plugin_name: str):
    """Decorator for read-only plugin routes (login + error handling)."""
    def decorator(func: Callable):
        @wraps(func)
        @login_required
        @plugin_error_handler(plugin_name)
        def wrapper(*args, **kwargs):
            current_app.logger.debug(f"[{plugin_name}] Route {func.__name__} called with args={args}, kwargs={kwargs}")
            result = func(*args, **kwargs)
            current_app.logger.debug(f"[{plugin_name}] Route {func.__name__} completed successfully")
            return result
        return wrapper
    return decorator


def plugin_admin_route_wrapper(plugin_name: str, permission: str = PLUGIN_MANAGE_PERMISSION):
    """Decorator for mutating/admin plugin routes (login + RBAC + error handling)."""
    def decorator(func: Callable):
        @wraps(func)
        @login_required
        @permission_required(permission)
        @plugin_error_handler(plugin_name)
        def wrapper(*args, **kwargs):
            current_app.logger.debug(f"[{plugin_name}] Admin route {func.__name__} called with args={args}, kwargs={kwargs}")
            result = func(*args, **kwargs)
            current_app.logger.debug(f"[{plugin_name}] Admin route {func.__name__} completed successfully")
            return result
        return wrapper
    return decorator


def settings_plugin_info(plugin_id: str) -> Dict[str, Any]:
    """Installation metadata for plugin settings pages (author, homepage, version)."""
    plugin_manager = getattr(current_app, "plugin_manager", None)
    plugin = plugin_manager.get_plugin(plugin_id) if plugin_manager else None
    if plugin:
        return plugin.get_installation_info()
    return {}


class BasePluginRoutes:
    """Base class for plugin routes with common functionality."""

    def __init__(self, plugin_id: str, display_name: str = None, plugin_config=None, secret_paths=()):
        self.plugin_id = plugin_id
        self.display_name = display_name or plugin_id
        self.plugin_config = plugin_config
        self.secret_paths = tuple(tuple(p) for p in secret_paths)
        self.logger = logging.getLogger(f"plugin.{self.plugin_id}")

    def create_standard_routes(self, blueprint, template_renderer=None):
        """Create standard routes that most plugins need."""

        @blueprint.route('/api/config', methods=['GET'])
        @plugin_admin_route_wrapper(self.display_name)
        def get_config():
            """Get plugin configuration."""
            if not self.plugin_config:
                raise PluginConfigError("Plugin configuration not available", self.display_name)

            return json_ok(config=redact_secrets(self.plugin_config.get_all_config(), self.secret_paths))

        @blueprint.route('/api/config', methods=['POST'])
        @plugin_admin_route_wrapper(self.display_name)
        def update_full_config():
            """Update full plugin configuration."""
            if not self.plugin_config:
                raise PluginConfigError("Plugin configuration not available", self.display_name)

            payload = restore_secrets(
                _plugin_config_payload(), self.plugin_config.get_all_config(), self.secret_paths
            )
            before = self.plugin_config.get_all_config()
            success = self.plugin_config.update_config(payload)

            if not success:
                raise PluginConfigError("Failed to save configuration", self.display_name)

            audit_plugin_settings_change(
                self.plugin_id, before, self.plugin_config.get_all_config(), self.secret_paths, source='/api/config'
            )
            return json_ok()

        @blueprint.route('/api/config/<section>', methods=['POST'])
        @plugin_admin_route_wrapper(self.display_name)
        def update_config_section(section):
            """Update specific configuration section."""
            if not self.plugin_config:
                raise PluginConfigError("Plugin configuration not available", self.display_name)

            section_secrets = tuple(p[1:] for p in self.secret_paths if p and p[0] == section)
            payload = restore_secrets(
                _plugin_config_payload(), self.plugin_config.get_section(section), section_secrets
            )
            before = {section: self.plugin_config.get_section(section)}
            success = self.plugin_config.update_section(section, payload)

            if not success:
                raise PluginConfigError(f"Failed to save configuration section: {section}", self.display_name)

            audit_plugin_settings_change(
                self.plugin_id,
                before,
                {section: self.plugin_config.get_section(section)},
                self.secret_paths,
                source=f'/api/config/{section}',
            )
            return json_ok()

        if template_renderer:
            @blueprint.route('/settings')
            @plugin_admin_route_wrapper(self.display_name)
            def settings_page():
                """Plugin settings page."""
                return template_renderer(
                    self.plugin_id,
                    'settings.html',
                    plugin_info=settings_plugin_info(self.plugin_id),
                )


def safe_json_loads(json_string: str, default: Any = None) -> Any:
    """Safely parse JSON string with fallback."""
    try:
        if not json_string or json_string.strip() == '':
            return default
        return json.loads(json_string)
    except (json.JSONDecodeError, TypeError, ValueError) as e:
        current_app.logger.warning(f"Failed to parse JSON: {json_string[:100]}... Error: {e}")
        return default


def get_plugin_logger(plugin_name: str) -> logging.Logger:
    """Get a logger instance for a plugin."""
    logger_name = f"plugin.{plugin_name.lower().replace(' ', '_').replace('plugin', '').strip('_')}"
    logger = logging.getLogger(logger_name)

    # Set up plugin-specific logging if not already configured
    if not logger.handlers:
        # Use the app logger's configuration but with plugin-specific formatting
        # Use stdout to ensure Azure App Service correctly categorizes logs
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(f'[%(asctime)s] [{plugin_name}] %(levelname)s: %(message)s')
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        # Logger level will be controlled by __init__.py
        # Records otherwise reach stdout twice (own handler + root). Off by default because root
        # handlers may carry redaction filters; enable once the root handler set is known.
        try:
            if current_app.config.get('PLUGIN_LOGGER_OWN_HANDLER_ONLY', False):
                logger.propagate = False
        except RuntimeError:
            pass

    return logger


def measure_performance(plugin_name: str, operation_name: str):
    """Decorator to measure plugin operation performance."""
    def decorator(func: Callable):
        @wraps(func)
        def wrapper(*args, **kwargs):
            import time
            start_time = time.time()
            logger = get_plugin_logger(plugin_name)

            try:
                result = func(*args, **kwargs)
                end_time = time.time()
                duration = end_time - start_time
                logger.debug(f"Operation '{operation_name}' completed in {duration:.3f}s")
                return result
            except Exception as e:
                end_time = time.time()
                duration = end_time - start_time
                logger.error(f"Operation '{operation_name}' failed after {duration:.3f}s: {e}")
                raise
        return wrapper
    return decorator


# Global plugin cache storage: cache_key -> (result, stored_at)
_plugin_cache: Dict[str, Any] = {}
_plugin_cache_lock = threading.Lock()
_PLUGIN_CACHE_MAX_ENTRIES = 100


def clear_plugin_cache(plugin_name: str = None, function_name: str = None):
    """Clear plugin cache entries."""
    with _plugin_cache_lock:
        if plugin_name is None and function_name is None:
            _plugin_cache.clear()
            return True

        keys_to_remove = []
        for cache_key in _plugin_cache:
            # Cache key format: "plugin_name:function_name:digest"
            parts = cache_key.split(':', 2)
            if len(parts) < 2:
                continue
            if plugin_name and parts[0] != plugin_name:
                continue
            if function_name and parts[1] != function_name:
                continue
            keys_to_remove.append(cache_key)

        for key in keys_to_remove:
            del _plugin_cache[key]

    return len(keys_to_remove)


def _cache_viewer_scope() -> str:
    """Identify who the cached response was built for (cached routes may be user-specific)."""
    try:
        if current_user and current_user.is_authenticated:
            return f"user:{current_user.get_id()}"
    except Exception as e:
        logging.getLogger(__name__).debug("Could not resolve cache viewer scope: %s", e)
    return "anonymous"


def cache_plugin_result(ttl_seconds: int = 300, plugin_name: str = None):
    """Cache a plugin function's result per viewer and, inside a request, per method/path/query."""
    def decorator(func: Callable):

        @wraps(func)
        def wrapper(*args, **kwargs):
            import time
            try:
                from flask import has_request_context, request
                has_req = has_request_context()
            except Exception as e:
                logging.getLogger(__name__).debug("Request context check failed: %s", e)
                has_req = False

            actual_plugin_name = plugin_name or getattr(func, '__module__', '').split('.')[-1]

            req_str = ''
            if has_req:
                try:
                    args_dict = {k: request.args.getlist(k) for k in sorted(request.args.keys())}
                    req_str = json.dumps({
                        'method': request.method,
                        'path': request.path,
                        'args': args_dict,
                        'viewer': _cache_viewer_scope(),
                    }, sort_keys=True, default=str)
                except Exception as e:
                    logging.getLogger(__name__).debug("Could not serialize request for cache key: %s", e)
                    req_str = ''
            kwargs_str = json.dumps(kwargs, sort_keys=True, default=str) if kwargs else ''
            digest = hashlib.sha256(f"{args!r}|{kwargs_str}|{req_str}".encode('utf-8')).hexdigest()
            cache_key = f"{actual_plugin_name}:{func.__name__}:{digest}"
            current_time = time.time()

            with _plugin_cache_lock:
                cached = _plugin_cache.get(cache_key)
                if cached is not None:
                    cached_result, cached_time = cached
                    if current_time - cached_time < ttl_seconds:
                        return cached_result
                    del _plugin_cache[cache_key]

            result = func(*args, **kwargs)

            with _plugin_cache_lock:
                _plugin_cache[cache_key] = (result, current_time)
                while len(_plugin_cache) > _PLUGIN_CACHE_MAX_ENTRIES:
                    oldest_key = min(_plugin_cache, key=lambda k: _plugin_cache[k][1])
                    del _plugin_cache[oldest_key]

            return result
        return wrapper
    return decorator
