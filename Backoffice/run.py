import os
import logging

# IMPORTANT: gevent monkey-patching must happen BEFORE importing the app (and any
# libraries that import `ssl` / networking modules like `urllib3` / `jwt`).
# Otherwise gevent will warn and can misbehave in edge cases.
#
# In this repo, gevent is kept as an *opt-in* server for debugging WebSockets on
# Windows (the Flask dev server and Waitress are not suitable for HTTP Upgrade).
# Production deployments should use Gunicorn (see entrypoint/Docker/Azure config).
def _should_use_gevent() -> bool:
    """Return True if this process should run using gevent."""
    # Explicit opt-in (env: true/false only)
    if str(os.environ.get("USE_GEVENT_DEV", "false")).strip().lower() == "true":
        return True
    if str(os.environ.get("USE_GEVENT", "false")).strip().lower() == "true":
        return True

    # Default: do NOT auto-enable gevent. Flask dev server should be the normal
    # development experience; gevent is only for explicit WS debugging sessions.
    return False


def _running_from_flask_cli() -> bool:
    """
    True when the process is started via `flask run` / Flask CLI.

    Why this matters:
    - Flask-Sock (via simple-websocket) uses a background *thread* for socket recv().
    - If we gevent-monkeypatch sockets in this process, that thread can crash with:
      `greenlet.error: Cannot switch to a different thread`.
    - Therefore, only apply gevent monkey-patching when we are actually going to run
      the gevent server (e.g., `python run.py`), not when Werkzeug will own the server.
    """
    return str(os.environ.get("FLASK_RUN_FROM_CLI", "")).strip().lower() == "true"


if _should_use_gevent() and not _running_from_flask_cli():
    try:
        from gevent import monkey

        # IMPORTANT:
        # Flask-Sock uses `simple-websocket`, which performs socket recv in a background
        # *thread* on some servers. If we monkey-patch stdlib sockets here, that thread
        # may call into gevent's hub and crash with:
        #   greenlet.error: Cannot switch to a different thread
        #
        # In this project we primarily use gevent as a WS-capable dev server on Windows.
        # The gevent server itself does not require stdlib socket monkey-patching to run.
        # So we intentionally do NOT patch socket/ssl/thread.
        monkey.patch_all(socket=False, ssl=False, thread=False)
    except Exception as e:
        logging.getLogger(__name__).debug("gevent monkey-patch failed: %s", e)
        # If gevent isn't available (or patching fails), continue unpatched.
        # The server-startup logic will fall back to non-gevent servers.
        pass
elif _should_use_gevent() and _running_from_flask_cli():
    # Avoid crashing WebSocket threads under Werkzeug/simple-websocket.
    logging.getLogger(__name__).warning(
        "USE_GEVENT* is enabled but you're running via Flask CLI (Werkzeug). "
        "Skipping gevent monkey-patching to avoid `greenlet.error: Cannot switch to a different thread`. "
        "If you need WebSockets on Windows, start the dev server with `python run.py` "
        "(and ensure `gevent-websocket` is installed)."
    )

def _parse_bool_env(value: str | None, default: bool = False) -> bool:
    """Parse env as boolean. Only 'true' and 'false' accepted (case-insensitive)."""
    if value is None or str(value).strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    return default


def _resolve_debug() -> bool:
    """Whether `python run.py` runs in Flask debug mode (needs .env already loaded)."""
    debug_env = os.environ.get("FLASK_DEBUG")
    if debug_env is not None:
        return _parse_bool_env(debug_env, default=False)
    # Only enable debug when FLASK_CONFIG is *explicitly* set to a development
    # value. An absent or empty FLASK_CONFIG must NOT silently enable the
    # Werkzeug interactive debugger (which allows arbitrary code execution).
    return os.environ.get("FLASK_CONFIG", "").lower() in ("development",)


def _use_dev_reloader(enabled_debug: bool) -> bool:
    """Whether to enable Werkzeug's stat reloader in the Flask dev server."""
    if not enabled_debug:
        return False
    env = os.environ.get("FLASK_USE_RELOADER")
    if env is not None:
        return _parse_bool_env(env, default=True)
    return True


def _is_reloader_supervisor() -> bool:
    """True in the Werkzeug reloader *parent* of ``python run.py``.

    That process only binds the socket and respawns the child on file changes; the
    child (WERKZEUG_RUN_MAIN=true) builds the app and serves every request. Building
    the full app in the parent as well doubled startup time for no benefit, so the
    parent skips ``create_app``.
    """
    if __name__ != "__main__":
        return False
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or _should_use_gevent():
        return False
    import config.config  # noqa: F401  (loads .env so FLASK_DEBUG / FLASK_CONFIG are visible)

    return _use_dev_reloader(_resolve_debug())


def _supervisor_wsgi(environ, start_response):
    """Placeholder WSGI app for the reloader parent; it never receives traffic."""
    start_response("503 Service Unavailable", [("Content-Type", "text/plain")])
    return [b"Reloader supervisor process does not serve requests."]


# Create the Flask app instance
# Use FLASK_CONFIG from environment (loaded via config) to select config;
# falls back to 'default' (DevelopmentConfig) inside create_app when unset
#
# Gettext catalogs: configure_babel() runs inside create_app *before* babel.init_app and
# points Babel at Backoffice/translations (absolute path). Docker/Azure may symlink
# /app/translations to a persistent share via entrypoint.sh; override locally with
# BACKOFFICE_TRANSLATIONS_DIR if needed.
if _is_reloader_supervisor():
    app = None
else:
    from app import create_app

    app = create_app(os.getenv('FLASK_CONFIG'))

# Logging configuration is now handled centrally in app/__init__.py
# Custom Flask CLI commands are registered in app/cli_commands/cli.py via create_app.


if __name__ == '__main__':
    # In the reloader supervisor there is no app (and no app logger) yet.
    _log = app.logger if app is not None else logging.getLogger("run")

    # Prefer Flask CLI for development:
    #   python -m flask --app run --debug run
    # This __main__ block remains as a convenient fallback (`python run.py`).
    host = os.environ.get("FLASK_RUN_HOST") or "127.0.0.1"
    port_env = os.environ.get("PORT") or os.environ.get("FLASK_RUN_PORT")
    default_port = 5000
    port = int(port_env) if port_env else int(default_port)

    from app.utils.common.dev_server_port import (
        find_available_port,
        occupied_server_message,
        port_has_listener,
        should_guard_existing_server,
    )

    # Windows SO_REUSEADDR lets a second `python run.py` bind :5000 while the
    # first is still serving. Guard in the original process only — the Werkzeug
    # reloader child must re-bind after a restart.
    if should_guard_existing_server() and port_has_listener(host, port):
        msg = occupied_server_message(host, port)
        _log.error(msg)
        raise SystemExit(msg)

    if not port_env and should_guard_existing_server():
        # Skip Hyper-V / ICS excluded ports (WinError 10013). Do not hop just
        # because another Flask is listening — that case already exited above.
        port = find_available_port(host, port)

    debug = _resolve_debug()

    threaded = _parse_bool_env(os.environ.get("FLASK_THREADED"), default=True)

    use_reloader = _use_dev_reloader(debug)

    def _install_windows_reloader_socket_error_filter() -> None:
        """Silence a benign, Windows-only Werkzeug reloader shutdown race.

        Since Werkzeug 2.2.3 (pallets/werkzeug#2517), `run_simple()` closes the
        listening socket in a `finally` block the instant the reloader thread
        exits (e.g. right after detecting a file change and calling
        `sys.exit(3)`). On Windows, closing a socket while another thread is
        blocked inside `select()` on that same socket raises
        `OSError: [WinError 10038] An operation was attempted on something
        that is not a socket` inside the background thread that runs
        `BaseWSGIServer.serve_forever()` (spawned by
        `werkzeug._reloader.run_with_reloader`). Python prints this as
        "Exception in thread Thread-N (serve_forever): ..." on every reload.

        This is purely cosmetic: that thread is a daemon thread already being
        torn down because the process is restarting, and the reloader child
        binds a fresh socket and serves normally right afterwards. Upstream
        treats this as an unavoidable Windows/timing quirk, not a bug to fix
        (see pallets/werkzeug#2627, closed as by-design).

        We only swallow this *exact* signature (WinError 10038 raised out of
        werkzeug/serving.py) so any unrelated socket error still surfaces.
        """
        import threading as _threading

        previous_excepthook = _threading.excepthook

        def _excepthook(args) -> None:
            exc = args.exc_value
            tb = args.exc_traceback
            if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 10038 and tb is not None:
                frames = []
                while tb is not None:
                    frames.append(tb.tb_frame.f_code.co_filename)
                    tb = tb.tb_next
                if any(os.path.join("werkzeug", "serving.py") in f for f in frames):
                    return  # known reloader shutdown race; harmless (see docstring above)
            previous_excepthook(args)

        _threading.excepthook = _excepthook

    if os.name == "nt" and use_reloader:
        _install_windows_reloader_socket_error_filter()

    if os.environ.get("FLASK_CONFIG", "").lower() == "production":
        _log.warning("FLASK_CONFIG=production but running via `python run.py`.")
        _log.warning("For production/Azure, prefer Gunicorn (see `config/gunicorn.conf.py` and `entrypoint.sh`).")

    # Explicit opt-in for gevent (useful for WebSocket debugging on Windows).
    if _should_use_gevent():
        try:
            from gevent import pywsgi
            try:
                # Provides WebSocket upgrade support for Flask-Sock under gevent.
                # Without this handler, Flask-Sock may fall back to simple-websocket threads.
                from geventwebsocket.handler import WebSocketHandler  # type: ignore
            except Exception as e:
                logging.getLogger(__name__).debug("gevent-websocket WebSocketHandler import failed: %s", e)
                WebSocketHandler = None  # type: ignore

            app.logger.info(f"Starting gevent WSGI server on {host}:{port}")
            app.logger.info("Note: gevent mode does not enable Flask auto-reload.")
            if WebSocketHandler is None:
                app.logger.warning(
                    "gevent-websocket is not installed; WebSocket upgrades may not work correctly under gevent. "
                    "Install with: pip install gevent-websocket"
                )
                server = pywsgi.WSGIServer((host, port), app, log=app.logger)
            else:
                server = pywsgi.WSGIServer(
                    (host, port),
                    app,
                    handler_class=WebSocketHandler,
                    log=app.logger,
                )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                app.logger.info("Received Ctrl+C, shutting down gevent server...")
                try:
                    server.stop(timeout=1)
                except Exception as stop_e:
                    logging.getLogger(__name__).debug("gevent server stop failed: %s", stop_e)
        except Exception as e:
            app.logger.error(f"Failed to start gevent server: {e}")
            app.logger.warning("Falling back to Flask development server.")

    # Default: Flask development server (development ergonomics + reloader).
    #
    # On Windows the stat reloader can trigger false-positive reloads because:
    #   1. Python writes __pycache__/*.pyc files on first import after a reload.
    #      On some Windows FS configurations this can bump the mtime of the
    #      parent directory, which in turn looks like a watched .py file changed.
    #   2. The instance/logs/ directory lives inside the project tree; any log
    #      write during startup can appear as a file-system change.
    #
    # We pass exclude_patterns to the reloader to skip these noisy paths.
    use_stat_reloader = os.name == "nt"
    if debug and not use_reloader:
        _log.info(
            "Flask auto-reloader disabled (FLASK_USE_RELOADER=false). "
            "Useful on Windows while running P&B report builds."
        )
    _log.debug(
        f"Starting Flask dev server on {host}:{port} "
        f"(debug={debug}, threaded={threaded}, use_reloader={use_reloader})"
    )

    # Paths to exclude from the stat/watchdog reloader so they don't trigger
    # spurious restarts (relative glob patterns understood by Werkzeug reloader).
    _exclude_patterns = [
        "**/__pycache__/**",
        "**/*.pyc",
        "**/instance/**",
        "**/.pytest_cache/**",
        "**/.coverage",
        "**/*.log",
        # P&B report build writes heavily here; exclude to avoid dev-server reload mid-build.
        "**/plugins/ifrc/pb_progress/visuals/report/**",
        "**/plugins/ifrc/pb_progress/visuals/Figures/**",
        "**/plugins/ifrc/pb_progress/visuals/**",
    ]

    # Werkzeug's _stat_ignore_scan only covers sys.prefix / sys.base_prefix.
    # On Windows with a system Python install, user site-packages lives under
    # %APPDATA%\Python\... which is a *different* path prefix and therefore IS
    # scanned and watched.  Packages like playwright write .pyc files on first
    # import; on Windows NTFS that updates the parent directory mtime, which
    # causes the reloader to detect a change and restart Flask mid-build.
    # Add it explicitly so the pattern-based exclusion covers it even when the
    # reloader is enabled (set FLASK_USE_RELOADER=false to disable).
    try:
        import site as _site
        _user_site = _site.getusersitepackages()
        if _user_site and os.path.isdir(_user_site):
            # forward-slash form matches on all platforms via fnmatch
            _exclude_patterns.append(_user_site.replace("\\", "/") + "/**")
    except Exception:
        pass

    if app is None:
        # Reloader supervisor: bind the socket, print the banner and spawn the child
        # (which re-runs this file with WERKZEUG_RUN_MAIN=true and builds the real app).
        from flask import cli as _flask_cli
        from werkzeug.serving import run_simple

        _flask_cli.show_server_banner(debug, "app")
        run_simple(
            host,
            port,
            _supervisor_wsgi,
            use_reloader=True,
            use_debugger=debug,
            threaded=threaded,
            reloader_type="stat" if use_stat_reloader else "auto",
            exclude_patterns=_exclude_patterns,
        )
    elif use_stat_reloader:
        app.run(
            debug=debug,
            host=host,
            port=port,
            use_reloader=use_reloader,
            reloader_type="stat",
            threaded=threaded,
            exclude_patterns=_exclude_patterns,
        )
    else:
        app.run(
            debug=debug,
            host=host,
            port=port,
            use_reloader=use_reloader,
            threaded=threaded,
            exclude_patterns=_exclude_patterns,
        )
