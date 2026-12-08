"""Config-gated observability wiring (OPS-5).

Everything here is opt-in via environment variables and must never prevent the app from
booting (missing packages / bad config only log a warning):

* ``LOG_FORMAT=json``                       - one JSON object per log line (adds ``request_id``).
* ``APPLICATIONINSIGHTS_CONNECTION_STRING`` - Azure Monitor OpenTelemetry (``azure-monitor-opentelemetry``).
* ``SENTRY_DSN``                            - Sentry (only if ``sentry-sdk`` is installed).

Request IDs are assigned by ``app.middleware.error_handlers`` (``X-Request-ID`` in/out).
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

_LOGGER = logging.getLogger(__name__)
_TELEMETRY_FLAG = "_hdb_telemetry_initialised"

_STANDARD_RECORD_ATTRS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
) | {"message", "asctime", "taskName"}


def _current_request_id() -> Optional[str]:
    try:
        from flask import g, has_request_context

        if has_request_context():
            return getattr(g, "request_id", None)
    except Exception:  # noqa: BLE001
        pass
    return None


class JsonLogFormatter(logging.Formatter):
    """Format records as single-line JSON (timestamp in UTC, request_id when in a request)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = _current_request_id()
        if request_id:
            payload["request_id"] = request_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key.startswith("_") or key in payload:
                continue
            payload[key] = value
        return json.dumps(payload, default=str, ensure_ascii=False)


def json_logging_requested(app=None) -> bool:
    raw = os.environ.get("LOG_FORMAT")
    if raw is None and app is not None:
        raw = app.config.get("LOG_FORMAT")
    return str(raw or "").strip().lower() == "json"


def apply_json_logging(app) -> bool:
    """Swap every handler formatter on the app + root loggers to JSON. Returns True when applied."""
    if not json_logging_requested(app):
        return False
    formatter = JsonLogFormatter()
    for logger in (app.logger, logging.getLogger()):
        for handler in logger.handlers:
            handler.setFormatter(formatter)
    return True


def _instrument_flask_app(app) -> None:
    """Trace this process's Flask app without replacing ``flask.Flask``.

    Azure Monitor's default Flask instrumentor assigns ``flask.Flask`` to a
    subclass. ``create_app`` has already constructed the app with the original
    class, so Flask CLI's ``isinstance(app, Flask)`` check fails, ``flask db``
    is missing, and the container exits before gunicorn starts.
    ``instrument_app`` wraps ``wsgi_app`` on the existing instance instead.
    """
    try:
        from opentelemetry.instrumentation.flask import FlaskInstrumentor
    except ImportError:
        _LOGGER.warning(
            "Flask request tracing was not attached: opentelemetry-instrumentation-flask is not installed"
        )
        return
    try:
        FlaskInstrumentor().instrument_app(app)
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Flask request tracing was not attached", exc_info=True)


def _init_azure_monitor(connection_string: str, app) -> bool:
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
    except ImportError:
        _LOGGER.warning(
            "APPLICATIONINSIGHTS_CONNECTION_STRING is set but azure-monitor-opentelemetry is not installed"
        )
        return False
    configure_azure_monitor(
        connection_string=connection_string,
        instrumentation_options={"flask": {"enabled": False}},
    )
    _instrument_flask_app(app)
    return True


def _init_sentry(dsn: str, app) -> bool:
    try:
        import sentry_sdk
    except ImportError:
        _LOGGER.warning("SENTRY_DSN is set but sentry-sdk is not installed")
        return False
    try:
        sample_rate = float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE") or "0")
    except ValueError:
        sample_rate = 0.0
    sentry_sdk.init(
        dsn=dsn,
        environment=app.config.get("FLASK_CONFIG") or os.environ.get("FLASK_CONFIG"),
        release=os.environ.get("GIT_SHA") or None,
        traces_sample_rate=sample_rate,
        send_default_pii=False,
    )
    return True


def init_telemetry(app) -> Dict[str, bool]:
    """Initialise Azure Monitor and/or Sentry when configured. Never raises; skipped under TESTING."""
    result = {"azure_monitor": False, "sentry": False}
    if app.config.get("TESTING") or getattr(app, _TELEMETRY_FLAG, False):
        return result
    setattr(app, _TELEMETRY_FLAG, True)

    connection_string = (os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING") or "").strip()
    if connection_string:
        try:
            result["azure_monitor"] = _init_azure_monitor(connection_string, app)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Azure Monitor initialisation failed; continuing without it", exc_info=True)

    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    if dsn:
        try:
            result["sentry"] = _init_sentry(dsn, app)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Sentry initialisation failed; continuing without it", exc_info=True)
    return result


def init_observability(app) -> None:
    """Call once from ``create_app`` after logging is configured."""
    try:
        apply_json_logging(app)
        init_telemetry(app)
    except Exception:  # noqa: BLE001 - observability must never block startup
        _LOGGER.warning("Observability initialisation failed", exc_info=True)
