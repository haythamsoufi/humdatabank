"""DB-free tests for /health/live, /health/ready and the observability wiring (OPS-5)."""
import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.runtime import observability
from app.services.monitoring import health

pytestmark = pytest.mark.unit


def _app(**config):
    app = Flask(__name__)
    app.config.update(config)
    return app


class _FakeRedis:
    def __init__(self, ok=True):
        self.ok = ok
        self.closed = False

    def ping(self):
        if not self.ok:
            raise ConnectionError("boom: redis://user:secret@host")
        return True

    def close(self):
        self.closed = True


# ── health service ──────────────────────────────────────────────────────────

def test_liveness_has_no_io_and_reports_sha(monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc123")
    assert health.liveness_payload(_app()) == {
        "status": "alive", "service": "backoffice-databank", "git_sha": "abc123",
    }


def test_check_database_ok_and_rolls_back():
    session = MagicMock()
    assert health.check_database(session)["ok"] is True
    session.rollback.assert_called()


def test_check_database_failure_reports_class_name_only():
    session = MagicMock()
    session.execute.side_effect = RuntimeError("password=hunter2")
    result = health.check_database(session)
    assert result == {"ok": False, "error": "RuntimeError"}


def test_readiness_without_redis_only_checks_db(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("RATELIMIT_STORAGE_URI", raising=False)
    report = health.readiness_report(_app(), MagicMock())
    assert report["ok"] is True and report["status"] == "ready"
    assert list(report["checks"]) == ["database"]


def test_readiness_ignores_memory_ratelimit_uri(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    report = health.readiness_report(_app(RATELIMIT_STORAGE_URI="memory://"), MagicMock())
    assert "redis" not in report["checks"]


def test_readiness_fails_when_redis_down():
    app = _app(REDIS_URL="redis://localhost:6379/0")
    fake = _FakeRedis(ok=False)
    report = health.readiness_report(app, MagicMock(), redis_client_factory=lambda *a, **k: fake)
    assert report["ok"] is False and report["status"] == "not_ready"
    assert report["checks"]["redis"] == {"ok": False, "error": "ConnectionError"}
    assert "secret" not in json.dumps(report)
    assert fake.closed


def test_readiness_ok_with_redis_up():
    app = _app(REDIS_URL="rediss://cache:6380/0")
    report = health.readiness_report(app, MagicMock(), redis_client_factory=lambda *a, **k: _FakeRedis())
    assert report["ok"] is True and report["checks"]["redis"]["ok"] is True


# ── routes (minimal Flask app, DB session mocked) ───────────────────────────

@pytest.fixture()
def probe_client(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("RATELIMIT_STORAGE_URI", raising=False)
    from app.routes import public

    app = _app()
    app.register_blueprint(public.bp)
    return app.test_client(), public


def test_live_route_returns_200(probe_client):
    client, _ = probe_client
    resp = client.get("/health/live")
    assert resp.status_code == 200 and resp.get_json()["status"] == "alive"


def test_ready_route_200_when_db_ok(probe_client):
    client, public = probe_client
    with patch.object(public, "db") as mock_db:
        mock_db.session = MagicMock()
        resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ready"


def test_ready_route_503_when_db_down(probe_client):
    client, public = probe_client
    with patch.object(public, "db") as mock_db:
        mock_db.session.execute.side_effect = RuntimeError("down")
        resp = client.get("/health/ready")
    assert resp.status_code == 503
    body = resp.get_json()
    assert body["status"] == "not_ready" and body["checks"]["database"]["ok"] is False


def test_legacy_health_stays_200_on_db_error_by_default(probe_client, monkeypatch):
    client, public = probe_client
    monkeypatch.setenv("HEALTH_CHECK_DB", "true")
    monkeypatch.delenv("HEALTH_FAIL_ON_DB_ERROR", raising=False)
    with patch.object(public, "db") as mock_db:
        mock_db.session.execute.side_effect = RuntimeError("down")
        resp = client.get("/health")
    assert resp.status_code == 200 and resp.get_json()["status"] == "degraded"


def test_legacy_health_503_when_fail_flag_set(probe_client, monkeypatch):
    client, public = probe_client
    monkeypatch.setenv("HEALTH_CHECK_DB", "true")
    monkeypatch.setenv("HEALTH_FAIL_ON_DB_ERROR", "true")
    with patch.object(public, "db") as mock_db:
        mock_db.session.execute.side_effect = RuntimeError("down")
        resp = client.get("/health")
    assert resp.status_code == 503


# ── observability ───────────────────────────────────────────────────────────

def test_json_formatter_emits_parseable_line_with_request_id():
    app = _app()
    record = logging.LogRecord("x", logging.WARNING, __file__, 1, "hello %s", ("w",), None)
    record.custom_field = 7
    with app.test_request_context("/"):
        from flask import g

        g.request_id = "req-12345678"
        line = observability.JsonLogFormatter().format(record)
    data = json.loads(line)
    assert data["message"] == "hello w" and data["level"] == "WARNING"
    assert data["request_id"] == "req-12345678" and data["custom_field"] == 7


def test_apply_json_logging_only_when_requested(monkeypatch):
    app = _app()
    handler = logging.StreamHandler()
    app.logger.addHandler(handler)
    try:
        monkeypatch.delenv("LOG_FORMAT", raising=False)
        assert observability.apply_json_logging(app) is False
        monkeypatch.setenv("LOG_FORMAT", "json")
        assert observability.apply_json_logging(app) is True
        assert isinstance(handler.formatter, observability.JsonLogFormatter)
    finally:
        app.logger.removeHandler(handler)


def test_telemetry_noop_without_env(monkeypatch):
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert observability.init_telemetry(_app()) == {"azure_monitor": False, "sentry": False}


def test_telemetry_skipped_under_testing(monkeypatch):
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=x")
    with patch.object(observability, "_init_azure_monitor") as init:
        observability.init_telemetry(_app(TESTING=True))
    init.assert_not_called()


def test_azure_monitor_does_not_replace_flask_class(monkeypatch):
    connection_string = "InstrumentationKey=abc;IngestionEndpoint=https://example"
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", connection_string)
    app = _app()
    configure = MagicMock()
    instrument_app = MagicMock()
    azure_mod = MagicMock()
    azure_mod.configure_azure_monitor = configure
    flask_mod = MagicMock()
    flask_mod.FlaskInstrumentor.return_value.instrument_app = instrument_app

    with patch.dict(
        "sys.modules",
        {
            "azure": MagicMock(),
            "azure.monitor": MagicMock(),
            "azure.monitor.opentelemetry": azure_mod,
            "opentelemetry": MagicMock(),
            "opentelemetry.instrumentation": MagicMock(),
            "opentelemetry.instrumentation.flask": flask_mod,
        },
    ):
        assert observability._init_azure_monitor(connection_string, app) is True

    configure.assert_called_once_with(
        connection_string=connection_string,
        instrumentation_options={"flask": {"enabled": False}},
    )
    instrument_app.assert_called_once_with(app)


def test_telemetry_failure_never_raises(monkeypatch):
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=x")
    monkeypatch.setenv("SENTRY_DSN", "https://x@example.invalid/1")
    with patch.object(observability, "_init_azure_monitor", side_effect=RuntimeError("bad")), \
         patch.object(observability, "_init_sentry", side_effect=RuntimeError("bad")):
        result = observability.init_telemetry(_app())
    assert result == {"azure_monitor": False, "sentry": False}


def test_init_observability_swallows_errors():
    with patch.object(observability, "apply_json_logging", side_effect=RuntimeError("x")):
        observability.init_observability(_app())
