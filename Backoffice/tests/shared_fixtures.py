"""
Pytest configuration and fixtures for Humanitarian Databank Backoffice tests.

This module provides shared fixtures and utilities for all tests.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# Load Backoffice/.env before app imports (override=False).
load_dotenv(Path(__file__).resolve().parent.parent / '.env', override=False)
os.environ.setdefault('FLASK_CONFIG', 'testing')

import logging
# PostgreSQL NOTICE lines (DROP IF EXISTS, CREATE EXTENSION, etc.) are logged at INFO by
# sqlalchemy.dialects.postgresql; suppress during tests to reduce noise and avoid touching
# RotatingFileHandler when a dev server already holds instance/logs/application.log open.
logging.getLogger('sqlalchemy.dialects.postgresql').setLevel(logging.WARNING)

import contextvars
import pytest
import tempfile
import shutil
from contextlib import suppress
from unittest.mock import patch, MagicMock
from flask import Flask
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app import create_app, db
from app.extensions import login
from app.models import User
from config.config import TestingConfig, _normalize_database_uri
from tests.db_safety import assert_safe_test_database


def _assert_engine_is_test_database():
    """Refuse destructive DDL unless the bound engine is a safe, local test database (OPS-1).

    Runs at fixture time (never at import) so DB-free tests keep working without
    TEST_DATABASE_URL. Checks the engine actually in use, not just the env var.
    """
    assert_safe_test_database(db.engine.url.render_as_string(hide_password=False))


_PG_NUCLEAR_DROP_SQL = text("""
DO $$
DECLARE r RECORD;
BEGIN
  FOR r IN (SELECT table_name FROM information_schema.views WHERE table_schema = current_schema()) LOOP
    EXECUTE 'DROP VIEW IF EXISTS ' || quote_ident(r.table_name) || ' CASCADE';
  END LOOP;
  FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname = current_schema()) LOOP
    EXECUTE 'DROP TABLE IF EXISTS ' || quote_ident(r.tablename) || ' CASCADE';
  END LOOP;
  FOR r IN (SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = current_schema()) LOOP
    EXECUTE 'DROP SEQUENCE IF EXISTS ' || quote_ident(r.sequence_name) || ' CASCADE';
  END LOOP;
  FOR r IN (
    SELECT t.typname
    FROM pg_type t
    JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE t.typtype = 'e' AND n.nspname = current_schema()
  ) LOOP
    EXECUTE 'DROP TYPE IF EXISTS ' || quote_ident(r.typname) || ' CASCADE';
  END LOOP;
END $$;
""")

_CRITICAL_TEST_TABLES = (
    "user",
    "country",
    "user_entity_permissions",
    "form_template",
    "api_keys",
    "form_data",
    "dynamic_indicator_data",
    "indicator_bank",
    "rbac_role",
)


def _disengage_db_connections():
    """Roll back, remove the scoped session, and dispose pooled connections."""
    for action in (
        lambda: db.session.rollback(),
        lambda: db.session.remove(),
        lambda: db.engine.dispose(),
    ):
        with suppress(Exception):
            action()


def _is_lost_db_connection(exc: BaseException) -> bool:
    """True when the test database went away (CI flake during worker teardown)."""
    text = str(exc).lower()
    return any(
        needle in text
        for needle in (
            "server closed the connection unexpectedly",
            "connection already closed",
            "ssl connection has been closed unexpectedly",
            "terminating connection due to administrator command",
            "connection not open",
        )
    )


def _safe_pop_app_context(app, ctx) -> None:
    """Pop the session-scoped app context without failing a green suite.

    Flask-SQLAlchemy rolls back on context teardown. If Postgres already
    dropped the worker connection (shared test-DB lock, OOM, idle timeout),
    that rollback raises and pytest reports ERROR on whichever test ran last.
    """
    _disengage_db_connections()
    try:
        ctx.pop()
    except Exception as exc:
        if _is_lost_db_connection(exc):
            logging.getLogger(__name__).warning(
                "Ignoring lost test-DB connection during app fixture teardown: %s",
                exc,
            )
            return
        raise


def _terminate_stale_backends():
    """Force-close leaked ``idle in transaction`` sessions on our own database.

    Each pytest-xdist worker owns its own isolated test database (see the
    per-worker DB isolation in ``pytest_configure`` below), so a session
    sitting ``idle in transaction`` against it is never legitimate
    concurrent work — it's a previous test's connection that leaked
    without a rollback/close (e.g. an exception between a raw
    ``db.session.delete(...)``/cascade DELETE and the commit that never
    ran). Left alone, the locks it holds make the ``DROP TABLE ... CASCADE``
    in ``_nuclear_drop_postgres_schema`` below block forever: this is what
    hung a real CI ``pytest`` job for 6+ hours until GitHub's job timeout
    force-cancelled it (2026-08-31 CI incident) instead of failing fast.
    Only targets stuck transactions (``idle in transaction`` for 5+
    seconds), never active connections — e.g. the AUTOCOMMIT advisory-lock
    connection from ``_acquire_test_db_lock`` shows as plain ``idle``, not
    ``idle in transaction``, so it is left alone.
    """
    if db.engine.dialect.name != "postgresql":
        return
    with suppress(Exception):
        with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                "AND state IN ('idle in transaction', 'idle in transaction (aborted)') "
                "AND state_change < now() - interval '5 seconds'"
            ))


def _drop_legacy_test_artifacts():
    """Drop objects that sometimes survive generic schema cleanup."""
    _assert_engine_is_test_database()
    for _ in range(3):
        try:
            with db.engine.begin() as conn:
                conn.execute(text("DROP INDEX IF EXISTS ix_api_key_usage_timestamp CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS ix_api_key_usage_timestamp CASCADE"))
                conn.execute(text("DROP SEQUENCE IF EXISTS ix_api_key_usage_timestamp CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS api_key_usage CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS indicator_bank CASCADE"))
                conn.execute(text("DROP TABLE IF EXISTS indicator_bank_history CASCADE"))
        except Exception:
            pass


def _nuclear_drop_postgres_schema():
    """Drop all objects in the current PostgreSQL schema."""
    if db.engine.dialect.name != "postgresql":
        return
    _assert_engine_is_test_database()
    last_error = None
    for _ in range(2):
        _disengage_db_connections()
        _terminate_stale_backends()
        try:
            with db.engine.begin() as conn:
                # Defense in depth: even if a leaked session somehow survives
                # _terminate_stale_backends() above, fail fast instead of
                # blocking indefinitely on a lock the DROP CASCADE needs.
                conn.execute(text("SET LOCAL lock_timeout = '15s'"))
                conn.execute(text("SET LOCAL statement_timeout = '60s'"))
                conn.execute(_PG_NUCLEAR_DROP_SQL)
            return
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Failed to reset PostgreSQL test schema: {last_error}") from last_error


def _missing_critical_tables():
    with db.engine.connect() as conn:
        missing = []
        for table_name in _CRITICAL_TEST_TABLES:
            exists = conn.execute(text(
                "SELECT EXISTS (SELECT FROM information_schema.tables "
                "WHERE table_schema=current_schema() AND table_name = :t)"
            ), {"t": table_name}).scalar()
            if not exists:
                missing.append(table_name)
        return missing


def _create_all_test_tables():
    """Create all ORM tables, retrying once on duplicate-object errors."""
    try:
        db.metadata.create_all(bind=db.engine, checkfirst=True)
    except Exception as create_error:
        error_str = str(create_error).lower()
        if 'duplicate' in error_str or 'already exists' in error_str:
            try:
                with db.engine.begin() as conn:
                    conn.execute(text("DROP INDEX IF EXISTS ix_api_key_usage_timestamp CASCADE"))
            except Exception:
                pass
            db.metadata.create_all(bind=db.engine, checkfirst=True)
        else:
            raise


# Held for the whole db_session fixture (reset + test body), not just DROP/CREATE.
# A lock that only covers schema reset lets a second pytest drop tables mid-test.
_TEST_DB_LOCK_KEY = 7474242


def _acquire_test_db_lock(engine):
    """Take an exclusive advisory lock on a dedicated (non-pool) connection.

    ``db.engine.dispose()`` runs after every test and would release a pooled
    lock connection. NullPool + AUTOCOMMIT keeps the lock alive for the test
    body without holding an open transaction.
    """
    if engine.dialect.name != "postgresql":
        return None, None

    lock_engine = create_engine(engine.url, poolclass=NullPool)
    conn = lock_engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    got = conn.execute(text(f"SELECT pg_try_advisory_lock({_TEST_DB_LOCK_KEY})")).scalar()
    if not got:
        import sys
        import time as _time_mod
        print(
            "\nWARNING: waiting for exclusive test-DB lock "
            "(another pytest process is using the same TEST_DATABASE_URL).\n"
            "Do not run two pytest suites against the test database at once — "
            "the other run's DROP SCHEMA will delete tables mid-test.\n",
            file=sys.stderr,
            flush=True,
        )
        # Bounded poll instead of an unconditional, unbounded pg_advisory_lock()
        # wait: a leaked lock-holder (crashed/killed previous test run against
        # this same per-worker-isolated database) would otherwise stall this
        # worker — and eventually the whole CI job — forever (see 2026-08-31 CI
        # incident: a 6h+ pytest job hang GitHub's job timeout had to
        # force-cancel instead of it failing fast).
        deadline = _time_mod.monotonic() + 120
        while _time_mod.monotonic() < deadline:
            got = conn.execute(text(f"SELECT pg_try_advisory_lock({_TEST_DB_LOCK_KEY})")).scalar()
            if got:
                break
            _time_mod.sleep(1)
        if not got:
            # After 2 minutes, treat the holder as leaked rather than
            # legitimate concurrent work and reclaim the database instead of
            # blocking indefinitely.
            with suppress(Exception):
                conn.execute(text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                ))
            conn.execute(text(f"SELECT pg_advisory_lock({_TEST_DB_LOCK_KEY})"))
    return conn, lock_engine


def _release_test_db_lock(lock_conn, lock_engine):
    if lock_conn is None:
        return
    with suppress(Exception):
        lock_conn.execute(text(f"SELECT pg_advisory_unlock({_TEST_DB_LOCK_KEY})"))
    with suppress(Exception):
        lock_conn.close()
    if lock_engine is not None:
        with suppress(Exception):
            lock_engine.dispose()


def _reset_test_schema(app):
    """Drop and recreate the full test schema from current model metadata.

    Caller (``db_session``) must already hold ``_TEST_DB_LOCK_KEY`` on PostgreSQL
    so a concurrent pytest cannot DROP tables during the test body.
    """
    _disengage_db_connections()
    _run_test_schema_reset()


def _run_test_schema_reset():
    """Schema drop/create body (caller holds pg advisory lock when on PostgreSQL)."""
    # Clear leaked idle-in-transaction lock-holders *before* the plain
    # metadata.drop_all()/db.drop_all() below — neither sets a lock_timeout,
    # so without this they can block on the same locks a leaked transaction
    # is holding for as long as that leaked connection stays open (this is
    # what actually stalled a real CI pytest job for 6h+ until GitHub's job
    # timeout force-cancelled it — see 2026-08-31 CI incident notes).
    _assert_engine_is_test_database()
    _terminate_stale_backends()
    with suppress(Exception):
        db.metadata.drop_all(bind=db.engine, checkfirst=True)
    with suppress(Exception):
        db.drop_all()

    _nuclear_drop_postgres_schema()
    _drop_legacy_test_artifacts()

    if db.engine.dialect.name == "postgresql":
        with db.engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    _create_all_test_tables()

    missing = _missing_critical_tables()
    if missing:
        _disengage_db_connections()
        _nuclear_drop_postgres_schema()
        if db.engine.dialect.name == "postgresql":
            with db.engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        _create_all_test_tables()
        missing = _missing_critical_tables()

    if missing:
        raise RuntimeError(
            "CRITICAL: expected tables were not created: "
            + ", ".join(missing)
        )


def _register_error_trigger_routes(app):
    """Register /test-error/<code> routes for error handler unit tests."""
    from flask import Blueprint, abort
    from flask_wtf.csrf import CSRFError

    bp = Blueprint("_error_triggers", __name__, url_prefix="/test-error")

    @bp.route("/400")
    def trigger_400():
        abort(400)

    @bp.route("/401")
    def trigger_401():
        abort(401)

    @bp.route("/403")
    def trigger_403():
        abort(403)

    @bp.route("/404")
    def trigger_404():
        abort(404)

    @bp.route("/500")
    def trigger_500():
        abort(500)

    @bp.route("/502")
    def trigger_502():
        abort(502)

    @bp.route("/503")
    def trigger_503():
        abort(503)

    @bp.route("/csrf", methods=["GET", "POST"])
    def trigger_csrf():
        raise CSRFError("The CSRF session token is missing.")

    app.register_blueprint(bp)


def _check_test_database_reachable():
    """Verify the test database is reachable before running the test suite.

    Parses TEST_DATABASE_URL from the environment / .env (DATABASE_URL is never
    used for tests - OPS-1) and attempts a TCP connection to the host:port. Raises
    pytest.UsageError when it is missing/unsafe or the database is not running.
    """
    from urllib.parse import urlparse
    test_db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not test_db_url:
        raise pytest.UsageError(
            "TEST_DATABASE_URL is required to run DB-backed tests (DATABASE_URL is "
            "intentionally ignored: the fixtures DROP SCHEMA). Point it at a throw-away "
            "local database named '*_test', 'test_*' or 'test_db'."
        )
    try:
        assert_safe_test_database(test_db_url)
    except RuntimeError as exc:
        raise pytest.UsageError(str(exc)) from exc
    if test_db_url.startswith('sqlite'):
        return

    parsed = urlparse(test_db_url)
    host = parsed.hostname or 'localhost'
    port = parsed.port or 5432

    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(3)
    try:
        sock.connect((host, port))
    except OSError:
        raise pytest.UsageError(
            f"\n{'=' * 70}\n"
            f"  TEST DATABASE NOT RUNNING\n"
            f"{'=' * 70}\n"
            f"\n"
            f"  Could not connect to the test database at {host}:{port}.\n"
            f"  URL: {test_db_url}\n"
            f"\n"
            f"  Please start the test database before running tests.\n"
            f"  If you're using Docker, run:\n"
            f"\n"
            f"    docker start ifrc-test-db\n"
            f"\n"
            f"  Or start your local PostgreSQL instance on port {port}.\n"
            f"{'=' * 70}\n"
        )
    finally:
        sock.close()


@pytest.fixture(scope='session')
def app():
    """Create application for testing.

    Uses TEST_DATABASE_URL from .env (PostgreSQL). The test database must be
    running before the suite starts — see _check_test_database_reachable().
    """
    os.environ['FLASK_CONFIG'] = 'testing'

    _check_test_database_reachable()

    # TestingConfig.SQLALCHEMY_DATABASE_URI is evaluated when config.config is
    # imported — which happens at the top of this file, before pytest_configure()
    # gives each xdist worker its own database. Without re-reading the environment
    # here, every worker would share one database and the per-worker isolation
    # below would be dead code: parallel workers then collide on fixtures with
    # fixed unique values (e.g. test_admin@example.com) and fight over the schema
    # reset lock. Flask-SQLAlchemy builds engines during init_app, so this has to
    # happen before create_app().
    _worker_db_url = os.environ.get('TEST_DATABASE_URL')
    if _worker_db_url:
        TestingConfig.SQLALCHEMY_DATABASE_URI = _normalize_database_uri(_worker_db_url)

    app = create_app('testing')

    app.config['TESTING'] = True
    app.config['WTF_CSRF_ENABLED'] = False
    app.config['DEBUG'] = False
    app.config['SECRET_KEY'] = 'test-secret-key-for-pytest-suite-32b!'
    app.config['MOBILE_JWT_SECRET'] = 'test-mobile-jwt-secret-for-pytest-32b!'
    app.config['API_KEY'] = os.environ.get('API_KEY') or 'test-api-key'
    app.config['SCHEDULER_ENABLED'] = False
    _features = dict(app.config.get('FEATURES') or {})
    _features['notifications_push_enabled'] = True
    app.config['FEATURES'] = _features
    # Allow oversized multipart payloads to reach route handlers that enforce their own limits.
    app.config['MAX_CONTENT_LENGTH'] = 60 * 1024 * 1024
    # Keep logout redirects on the local login route during tests (avoid B2C end_session URLs).
    app.config['AZURE_B2C_POST_LOGOUT_REDIRECT_URI'] = 'http://127.0.0.1/login'
    # Ensure patch.object(app, "form_integration", ...) works in plugin route tests.
    app.form_integration = getattr(app, 'form_integration', None)

    # Plugin manager is initialized during create_app(); ensure field types are
    # registered even if DEBUG was True at config import time (before FLASK_CONFIG=testing).
    plugin_manager = getattr(app, 'plugin_manager', None)
    if plugin_manager is not None:
        if not plugin_manager.field_types:
            plugin_manager.load_plugins()
            plugin_manager.register_template_loader()
            plugin_manager.register_blueprints()
        # Suite expects plugin routes/templates available; production defaults
        # plugins off until listed in plugin_data.
        if plugin_manager.plugins and not plugin_manager.active_plugins:
            plugin_manager.active_plugins = set(plugin_manager.plugins.keys())
            plugin_manager._extract_field_types()
            plugin_manager._save_plugin_states()
        if not getattr(app, 'form_integration', None):
            from app.plugins.form_integration import FormIntegration
            app.form_integration = FormIntegration(plugin_manager)
        elif not getattr(app.form_integration, 'plugin_manager', None):
            app.form_integration.plugin_manager = plugin_manager

    _register_error_trigger_routes(app)

    ctx = app.app_context()
    ctx.push()
    try:
        yield app
    finally:
        _safe_pop_app_context(app, ctx)


@pytest.fixture(scope='function')
def client(app):
    """Create test client."""
    return app.test_client()


class ProductionTeardownClient:
    """Test client whose requests end the way they do under the production WSGI server.

    The ``app`` fixture and pytest-flask keep an application context pushed for the
    whole test. A ``client`` request reuses it, so Flask-SQLAlchemy never removes the
    session when the request ends. Each request here runs in an empty ``contextvars``
    context instead: it pushes and pops its own application context, Flask-SQLAlchemy
    removes its session at teardown, and only then is the body read and the response
    closed. ORM objects loaded by the view are detached by the time a streamed body
    runs. The request's session gets the production ``expire_on_commit=True``, which
    ``db_session`` turns off for test code.
    """

    def __init__(self, client):
        self._client = client

    def open(self, *args, **kwargs):
        def _request():
            response = self._client.open(*args, **kwargs)
            try:
                response.get_data()
            finally:
                response.close()
            return response

        factory = db.session.session_factory
        previous = factory.kw.get("expire_on_commit", True)
        factory.configure(expire_on_commit=True)
        try:
            return contextvars.Context().run(_request)
        finally:
            factory.configure(expire_on_commit=previous)

    def get(self, *args, **kwargs):
        return self.open(*args, method="GET", **kwargs)

    def post(self, *args, **kwargs):
        return self.open(*args, method="POST", **kwargs)

    def session_transaction(self, *args, **kwargs):
        return self._client.session_transaction(*args, **kwargs)


@pytest.fixture(scope='function')
def production_client(client):
    """``client`` with production request teardown; see ``ProductionTeardownClient``."""
    return ProductionTeardownClient(client)


@pytest.fixture(autouse=True)
def reset_flask_request_globals(app):
    """Drop request state that survives on the session-scoped app context.

    The ``app`` fixture pushes one application context for the whole run.
    Flask stores ``g`` on that context, so ending a request does not discard
    it. Flask-Login caches the loaded user on ``g._login_user`` and trusts the
    cache for the next request, which makes a later test look logged in and
    turns an anonymous page render into a redirect.
    """
    def _clear():
        try:
            from flask import g, has_app_context
            if has_app_context():
                # Flask-Login's cached user lives here and would authenticate
                # the next test.
                g._get_current_object().__dict__.clear()
        except Exception:
            pass
        # The scoped session lives on the same long-lived app context. A test
        # that calls a view directly (no after_request cleanup) can leave it in
        # a failed transaction, and the next request then dies in commit().
        _disengage_db_connections()

    _clear()
    yield
    _clear()


def _clear_maintenance_settings_rows(app):
    """Drop DB maintenance overrides so env/config flags stay in control during tests."""
    try:
        from app.extensions import db
        from app.models.system import SystemSettings

        with app.app_context():
            SystemSettings.query.filter(
                SystemSettings.setting_key.in_(
                    ("maintenance_lock", "maintenance_bypass_secret")
                )
            ).delete(synchronize_session=False)
            db.session.commit()
    except Exception:
        try:
            from app.extensions import db

            db.session.rollback()
        except Exception:
            pass


@pytest.fixture(autouse=True)
def reset_site_lock_flags(app):
    """Reset coming-soon / maintenance locks so later tests are not blocked."""
    app.config["COMING_SOON_LOCK"] = False
    app.config["MAINTENANCE_LOCK"] = False
    app.config.pop("COMING_SOON_BYPASS_SECRET", None)
    app.config.pop("MAINTENANCE_BYPASS_SECRET", None)
    _clear_maintenance_settings_rows(app)
    yield
    app.config["COMING_SOON_LOCK"] = False
    app.config["MAINTENANCE_LOCK"] = False
    app.config.pop("COMING_SOON_BYPASS_SECRET", None)
    app.config.pop("MAINTENANCE_BYPASS_SECRET", None)
    _clear_maintenance_settings_rows(app)


@pytest.fixture(autouse=True)
def reset_in_memory_rate_limits(request):
    """Clear in-memory rate limit counters between tests.

    The custom deque-based limiter in rate_limiting.py uses a module-level
    defaultdict that accumulates across tests.  Without this reset the
    limiter can trip on routes that are exercised many times during the suite
    (e.g. /auth/change-password with requests_per_minute=5).
    """
    yield
    try:
        from app.utils.security.rate_limiting import _rate_limit_storage
        _rate_limit_storage.clear()
    except Exception:
        pass
    if "app" in request.fixturenames:
        try:
            from sqlalchemy import text

            from app.extensions import db

            with request.getfixturevalue("app").app_context():
                with db.engine.begin() as conn:
                    conn.execute(text("DELETE FROM auth_state_entry WHERE namespace IN ('rl', 'login_fail')"))
        except Exception:
            pass


@pytest.fixture(autouse=True)
def reset_aes_access_light_cache():
    """Clear the (user, aes) access cache in data_retrieval_service.

    check_aes_access_light caches positive results in a module-level dict;
    without this reset a hit from one test could mask changed fixtures or
    permissions in a later test reusing the same ids.
    """
    yield
    try:
        from app.services.data_retrieval.service import clear_aes_access_light_cache
        clear_aes_access_light_cache()
    except Exception:
        pass


@pytest.fixture(scope='function')
def runner(app):
    """Create test CLI runner."""
    return app.test_cli_runner()


@pytest.fixture(scope='function')
def db_session(app):
    """Create database session and clean up after test.

    Relies on the session-scoped ``app`` fixture's already-pushed application
    context. Nesting ``with app.app_context()`` here used to break pytest_flask
    request-context teardown after ``client.get``/``client.post`` ("Popped wrong
    request context").
    """
    # Import all models from the main models package
    # This ensures all models are registered with SQLAlchemy metadata
    from app import models

    # Explicitly import key models to ensure they're registered
    from app.models import (
        User, Country, FormTemplate, FormTemplateVersion, FormSection,
        FormItem, FormData, DynamicIndicatorData, AssignedForm,
        AssignmentEntityStatus, PublicSubmission, IndicatorBank,
        SubmittedDocument, APIKey, AIReasoningTrace, AITermConcept,
    )
    from app.models.api_usage import APIUsage  # noqa: F401 — ensures api_usage table is created

    # Force metadata to be populated
    metadata = db.metadata
    _ = list(metadata.tables.keys())

    metadata_tables = list(db.metadata.tables.keys())
    if not metadata_tables:
        raise RuntimeError("No tables found in metadata! Models may not be imported correctly.")

    lock_conn, lock_engine = _acquire_test_db_lock(db.engine)
    try:
        try:
            _reset_test_schema(app)
        except RuntimeError:
            raise
        except Exception as e:
            import traceback
            app.logger.error(f"Error creating tables: {e}\n{traceback.format_exc()}")
            raise

        session_factory = db.session.session_factory
        prev_expire_on_commit = session_factory.kw.get("expire_on_commit", True)
        session_factory.configure(expire_on_commit=False)
        try:
            yield db.session
        finally:
            session_factory.configure(expire_on_commit=prev_expire_on_commit)
            _disengage_db_connections()
    finally:
        _release_test_db_lock(lock_conn, lock_engine)


@pytest.fixture(scope='function')
def without_version_integrity_indexes(db_session):
    """Drop the template-version unique indexes for a test that needs an invalid state.

    Deploy and the audit must still handle data written before the indexes existed (or by
    SQL that bypasses the app). The schema is rebuilt for every test, so nothing to restore.
    """
    for index_name in (
        'uq_form_template_version_single_draft',
        'uq_form_item_version_stable_key',
        'uq_form_section_version_stable_key',
    ):
        db_session.execute(db.text(f'DROP INDEX IF EXISTS {index_name}'))
    db_session.commit()
    yield


@pytest.fixture(scope='function')
def api_key(db_session, app):
    """Create a real API key for testing."""
    with app.app_context():
        # Ensure all models are imported (db_session should have done this, but be safe)
        import app.models

        from app.models import APIKey
        from app.services.security.api_key_permissions import full_access_document

        # Verify tables exist before trying to create API key
        # db_session fixture should have created them, but double-check
        try:
            # Try to query to verify table exists
            APIKey.query.first()
        except Exception:
            # If query fails, try to create tables again
            db.create_all()

        # Generate new API key
        full_key, key_id, key_hash, key_prefix = APIKey.generate_key()

        # Create API key record
        api_key_obj = APIKey(
            key_id=key_id,
            key_hash=key_hash,
            key_prefix=key_prefix,
            client_name='Test Client',
            client_description='API key for testing',
            rate_limit_per_minute=1000,
            is_active=True,
            is_revoked=False,
            permissions=full_access_document(),
        )
        db.session.add(api_key_obj)
        db.session.commit()

        yield (api_key_obj, full_key)


@pytest.fixture(scope='function')
def auth_headers(api_key, db_session, app):
    """Return auth headers with a real API key (database-backed APIKey model).

    NOTE: This is for `authenticate_api_request`-based endpoints (not `require_api_key`,
    which uses `current_app.config['API_KEY']`).
    """
    api_key_obj, full_key = api_key

    # Return headers with real API key
    yield {
        'Authorization': f'Bearer {full_key}',
        'X-API-Key': full_key
    }


@pytest.fixture(scope='function')
def session_auth_headers(db_session, app):
    """Create session-based authentication headers (for non-API endpoints)."""
    with app.app_context():
        # Check if user already exists and delete it first
        existing_user = User.query.filter_by(email='test_user@example.com').first()
        if existing_user:
            db.session.delete(existing_user)
            db.session.commit()

        # Create test user
        user = User(
            email='test_user@example.com',
            name='Test User',
            active=True
        )
        user.set_password('test_password')
        db.session.add(user)
        db.session.commit()

        # Return empty headers - session will be set via session_transaction
        yield {}


def _cleanup_user_dependencies(user_id):
    """Delete rows that reference a user via NOT NULL FKs to allow safe deletion."""
    from app.models.documents import SubmittedDocument
    from app.models.forms import DynamicIndicatorData, RepeatGroupInstance
    from app.models.core import UserActivityLog, UserSessionLog
    SubmittedDocument.query.filter_by(uploaded_by_user_id=user_id).delete()
    DynamicIndicatorData.query.filter_by(added_by_user_id=user_id).delete()
    RepeatGroupInstance.query.filter_by(created_by_user_id=user_id).delete()
    # Activity/session logs can be created during auth tests; delete before user delete
    UserActivityLog.query.filter_by(user_id=user_id).delete()
    UserSessionLog.query.filter_by(user_id=user_id).delete()


@pytest.fixture(scope='function')
def admin_user(db_session, app):
    """Create and return an admin user."""
    from tests.factories import create_test_admin
    # db_session / app fixtures already provide an application context; do not
    # nest another one (breaks pytest_flask request-context teardown).
    existing_user = User.query.filter_by(email='test_admin@example.com').first()
    if existing_user:
        _cleanup_user_dependencies(existing_user.id)
        db.session.delete(existing_user)
        db.session.commit()

    user = create_test_admin(
        db_session,
        email='test_admin@example.com',
        name='Test Admin',
        password='admin_password',
    )
    user_id = user.id
    db.session.expunge(user)
    user.id = user_id
    yield user


@pytest.fixture(scope='function')
def test_user(db_session, app):
    """Create and return a regular test user."""
    from tests.factories import create_test_user as _create_test_user
    existing_user = User.query.filter_by(email='test_user@example.com').first()
    if existing_user:
        _cleanup_user_dependencies(existing_user.id)
        db.session.delete(existing_user)
        db.session.commit()

    user = _create_test_user(
        db_session,
        email='test_user@example.com',
        name='Test User',
        password='user_password',
        role='user',
    )
    user_id = user.id
    db.session.expunge(user)
    user.id = user_id
    yield user

@pytest.fixture(scope='function')
def logged_in_client(client, admin_user, app):
    """Return a test client with logged-in admin user."""
    with app.app_context():
        user_id = admin_user.id
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user_id)
        sess['_fresh'] = True
    return client


@pytest.fixture(scope='function')
def logged_in_admin_client(logged_in_client):
    """Alias for logged-in admin test client."""
    return logged_in_client


@pytest.fixture(scope='function')
def focal_point_user(db_session, app):
    """Focal-point user with country entity permission and one assignment."""
    from sqlalchemy.orm import joinedload
    from app.models.assignments import AssignmentEntityStatus
    from tests.factories import create_focal_point_with_country
    with app.app_context():
        user, country, aes = create_focal_point_with_country(db_session)
        aes = (
            db_session.query(AssignmentEntityStatus)
            .options(joinedload(AssignmentEntityStatus.assigned_form))
            .filter_by(id=aes.id)
            .one()
        )
        yield {
            "user_id": user.id,
            "country_id": country.id,
            "aes_id": aes.id,
            "period_name": aes.assigned_form.period_name,
        }


@pytest.fixture(scope='function')
def system_manager_user(db_session, app):
    """System manager user for admin dashboard routes."""
    from tests.factories import create_test_user
    with app.app_context():
        user = create_test_user(
            db_session,
            email='test_sm@example.com',
            role='system_manager',
        )
        user_id = user.id
        db.session.expunge(user)
        user.id = user_id
        yield user


@pytest.fixture(scope='function')
def logged_in_sm_client(client, system_manager_user, app):
    """Test client logged in as system manager."""
    from tests.helpers import login_session
    with app.app_context():
        login_session(client, system_manager_user.id)
    return client


@pytest.fixture(scope='function')
def logged_in_focal_client(client, focal_point_user, app):
    """Test client logged in as focal_point_user."""
    from tests.helpers import login_session, set_selected_entity_session
    user_id = focal_point_user["user_id"]
    country_id = focal_point_user["country_id"]
    login_session(client, user_id)
    set_selected_entity_session(
        client,
        entity_type="country",
        entity_id=country_id,
        country_id=country_id,
    )
    return client


@pytest.fixture(scope='function')
def mock_email():
    """Mock email sending."""
    with patch('app.services.email.client.send_email') as mock:
        mock.return_value = True
        yield mock


@pytest.fixture(scope='function')
def mock_requests():
    """Mock requests library."""
    with patch('requests.post') as mock_post, \
         patch('requests.get') as mock_get:
        yield {
            'post': mock_post,
            'get': mock_get
        }


@pytest.fixture(scope='function')
def temp_upload_dir():
    """Create temporary upload directory."""
    temp_dir = tempfile.mkdtemp()
    yield temp_dir
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture(scope='function')
def transaction_test_table(db_session, app):
    """Create test table for transaction middleware tests."""
    with app.app_context():
        with db.engine.begin() as conn:
            conn.execute(
                text("""
                    CREATE TABLE IF NOT EXISTS txn_mw_test (
                        id SERIAL PRIMARY KEY,
                        marker TEXT NOT NULL UNIQUE
                    )
                """)
            )
        yield
        # Cleanup
        try:
            with db.engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS txn_mw_test"))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Per-worker database isolation for pytest-xdist
# ---------------------------------------------------------------------------

def _ensure_worker_database(base_url: str, db_name: str) -> None:
    """Create the per-worker database if it does not already exist.

    Connects to the PostgreSQL 'postgres' maintenance database using the same
    host/port/user/password as the test URL, then issues CREATE DATABASE if the
    target DB is absent.  Silently no-ops for non-PostgreSQL URLs or when the
    DB already exists.
    """
    import re
    try:
        from urllib.parse import urlparse
        import psycopg2

        # Strip SQLAlchemy driver suffix (e.g. +psycopg2) for psycopg2 connection
        clean_url = re.sub(r'\+\w+', '', base_url, count=1)
        parsed = urlparse(clean_url)
        if not parsed.scheme.startswith('postgresql') and not parsed.scheme.startswith('postgres'):
            return

        conn = psycopg2.connect(
            host=parsed.hostname or 'localhost',
            port=parsed.port or 5432,
            user=parsed.username,
            password=parsed.password or '',
            dbname='postgres',
            connect_timeout=5,
        )
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (db_name,))
        if not cur.fetchone():
            cur.execute(f'CREATE DATABASE "{db_name}"')
        cur.close()
        conn.close()
    except Exception:
        pass  # If creation fails, let the test fixture surface the real error


def pytest_configure(config):
    """Configure pytest markers and (for xdist workers) isolate test databases."""

    # ── per-worker DB isolation ──────────────────────────────────────────────
    # Each xdist worker gets its own database so parallel workers do not fight
    # over DDL locks when db_session drops/recreates the full schema.
    # PYTEST_XDIST_WORKER is set to e.g. "gw0", "gw1", … by pytest-xdist.
    worker_id = os.environ.get('PYTEST_XDIST_WORKER', '')
    if worker_id:
        from urllib.parse import urlparse, urlunparse
        import re

        base_url = os.environ.get('TEST_DATABASE_URL', '')
        if base_url and not base_url.startswith('sqlite'):
            # OPS-1: never create/derive worker databases from an unsafe base URL.
            assert_safe_test_database(base_url)
            parsed = urlparse(base_url)
            # Append worker suffix to the DB name path: /ngo_databank_test -> /ngo_databank_test_gw0
            original_db = parsed.path.lstrip('/')
            worker_db = f'{original_db}_{worker_id}'
            new_url = urlunparse(parsed._replace(path=f'/{worker_db}'))

            _ensure_worker_database(base_url, worker_db)

            os.environ['TEST_DATABASE_URL'] = new_url
            os.environ['DATABASE_URL'] = new_url

    # ── markers ─────────────────────────────────────────────────────────────
    config.addinivalue_line(
        "markers", "unit: Unit tests (fast, no database)"
    )
    config.addinivalue_line(
        "markers", "integration: Integration tests (require database)"
    )
    config.addinivalue_line(
        "markers", "api: API endpoint tests"
    )
    config.addinivalue_line(
        "markers", "slow: Slow running tests"
    )
    config.addinivalue_line(
        "markers", "critical: Critical production route smoke tests"
    )


def _patch_terminal_progress_count_and_percent(config):
    """Pytest 9 shows count OR percent; show both in terminal progress lines."""
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    if reporter._show_progress_info not in ("count", "progress"):
        return

    original_get_msg = reporter._get_progress_information_message

    def _format_progress_message() -> str:
        session = reporter._session
        if session is None:
            return ""
        collected = session.testscollected
        progress = reporter.reported_progress
        if not collected:
            return " [100%]"
        pct = progress * 100 // collected
        width = len(str(collected))
        return f" [{progress:{width}d}/{collected} {pct:3d}%]"

    def _get_progress_information_message_both():
        if reporter._show_progress_info == "times":
            return original_get_msg()
        return _format_progress_message()

    def _write_progress_information_if_past_edge_both():
        w = reporter._width_of_current_line
        if reporter._show_progress_info in ("count", "progress"):
            session = reporter._session
            num_tests = session.testscollected if session else 0
            progress_length = len(f" [{num_tests}/{num_tests} 100%]")
        elif reporter._show_progress_info == "times":
            progress_length = len(" 99h 59m")
        else:
            progress_length = len(" [100%]")
        past_edge = w + progress_length + 1 >= reporter._screen_width
        if past_edge:
            main_color, _ = reporter._get_main_color()
            msg = _format_progress_message()
            reporter._tw.write(msg + "\n", **{main_color: True})

    reporter._get_progress_information_message = _get_progress_information_message_both
    reporter._write_progress_information_if_past_edge = _write_progress_information_if_past_edge_both


def pytest_collection_modifyitems(config, items):
    """Automatically mark tests based on their location."""
    for item in items:
        norm = str(item.fspath).replace('\\', '/')
        if '/tests/unit/' in norm:
            item.add_marker(pytest.mark.unit)
        elif '/tests/integration/' in norm:
            item.add_marker(pytest.mark.integration)
            item.add_marker(pytest.mark.slow)
        elif '/tests/api/' in norm:
            item.add_marker(pytest.mark.api)
            item.add_marker(pytest.mark.slow)


# ---------------------------------------------------------------------------
# Write full test results (mirrors terminal output) to test_results.log
# so the file can be shared for debugging.
# ---------------------------------------------------------------------------
import sys as _sys
import time as _time
import platform as _platform

_results_log_path = os.path.join(os.path.dirname(__file__), '..', 'test_results.log')
_test_outcomes = []          # list of (outcome, nodeid, longreprtext_or_None, duration_seconds)
_total_collected = 0         # set in pytest_report_collectionfinish
_session_start_time = None   # set in pytest_sessionstart


def _format_progress_label(idx: int, total: int) -> str:
    """Human-readable progress for test_results.log (matches terminal: n/total + %)."""
    total = total or 1
    pct = int(100 * idx / total)
    width = len(str(total))
    return f"[{idx:{width}d}/{total} {pct:3d}%]"


def pytest_sessionstart(session):
    global _session_start_time
    _session_start_time = _time.time()
    _patch_terminal_progress_count_and_percent(session.config)
    # Live progress file (updated per test on the controller process).
    with open(_results_log_path, 'w', encoding='utf-8') as f:
        f.write("=" * 120 + " test session starts " + "=" * 10 + "\n")
        f.write(f"platform {_sys.platform} -- Python {_platform.python_version()}, "
                f"pytest-{pytest.__version__}\n")
        f.write("collected ... (waiting for collection to finish)\n\n")


def pytest_report_collectionfinish(config, start_path, items):
    """Record number of collected items for progress percentages."""
    global _total_collected
    _total_collected = len(items)
    with open(_results_log_path, 'a', encoding='utf-8') as f:
        f.write(f"collected {_total_collected} items\n\n")


def _append_live_progress(outcome, nodeid, duration):
    """Append one completed test line so tail -f shows real progress."""
    total = _total_collected or 1
    idx = len(_test_outcomes)
    with open(_results_log_path, 'a', encoding='utf-8') as f:
        f.write(f"{nodeid} {outcome} {_format_progress_label(idx, total)} ({duration:.2f}s)\n")


def pytest_runtest_logreport(report):
    """Capture every test phase result (call for pass/fail, setup/teardown for errors)."""
    if report.when == 'call':
        outcome = report.outcome.upper()          # PASSED / FAILED / SKIPPED
        longrepr = report.longreprtext if report.failed else None
        _test_outcomes.append((outcome, report.nodeid, longrepr, report.duration))
        _append_live_progress(outcome, report.nodeid, report.duration)
    elif report.when in ('setup', 'teardown') and report.failed:
        longrepr = report.longreprtext or None
        entry = (f"ERROR ({report.when})", report.nodeid, longrepr, report.duration)
        _test_outcomes.append(entry)
        _append_live_progress(entry[0], report.nodeid, report.duration)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Write comprehensive results (like terminal output) to test_results.log."""
    from datetime import datetime as _dt

    stats = terminalreporter.stats
    passed  = len(stats.get('passed', []))
    failed  = len(stats.get('failed', []))
    errors  = len(stats.get('error', []))
    skipped = len(stats.get('skipped', []))
    warnings_list = stats.get('warnings', [])
    warnings_count = len(warnings_list)

    elapsed = _time.time() - (_session_start_time or _time.time())
    total = _total_collected or 1

    with open(_results_log_path, 'w', encoding='utf-8') as f:
        # ── session header ──────────────────────────────────────────────
        f.write("=" * 120 + " test session starts " + "=" * 10 + "\n")
        f.write(f"platform {_sys.platform} -- Python {_platform.python_version()}, "
                f"pytest-{pytest.__version__}\n")
        f.write(f"rootdir: {config.rootdir}\n")
        if config.inipath:
            f.write(f"configfile: {config.inipath.name}\n")
        f.write(f"collected {_total_collected} items\n\n")

        # ── per-test lines (mirrors -v output) ─────────────────────────
        for idx, (outcome, nodeid, _longrepr, _dur) in enumerate(_test_outcomes, 1):
            f.write(f"{nodeid} {outcome} {_format_progress_label(idx, total)}\n")

        f.write("\n")

        # ── failures / errors section with full tracebacks ─────────────
        failure_entries = [
            (o, n, r) for o, n, r, _d in _test_outcomes
            if 'FAIL' in o or 'ERROR' in o
        ]
        if failure_entries:
            f.write("=" * 120 + " FAILURES / ERRORS " + "=" * 10 + "\n\n")
            for outcome, nodeid, longrepr in failure_entries:
                f.write("_" * 120 + "\n")
                f.write(f"{outcome}: {nodeid}\n\n")
                if longrepr:
                    f.write(longrepr + "\n")
                f.write("\n")

        # ── warnings summary ───────────────────────────────────────────
        if warnings_count:
            f.write("=" * 120 + " warnings summary " + "=" * 10 + "\n\n")
            for wreport in warnings_list[:50]:      # cap to keep log readable
                f.write(f"  {wreport.nodeid}\n")
                f.write(f"    {wreport.message}\n\n")
            if warnings_count > 50:
                f.write(f"  ... and {warnings_count - 50} more warnings\n\n")

        # ── coverage summary (if pytest-cov produced one) ──────────────
        try:
            cov_plugin = config.pluginmanager.getplugin('_cov')
            if cov_plugin and hasattr(cov_plugin, 'cov_report'):
                # cov_report is a dict of {report_type: path}
                cov_report = getattr(cov_plugin, 'cov_report', {})
                if cov_report:
                    f.write("=" * 120 + " coverage " + "=" * 10 + "\n")
                    for rtype, rpath in cov_report.items():
                        f.write(f"  {rtype}: {rpath}\n")
                    f.write("\n")
        except Exception:
            pass    # coverage details not critical

        # ── final summary line ─────────────────────────────────────────
        f.write("=" * 130 + "\n")
        parts = []
        if passed:   parts.append(f"\033[32m{passed} passed\033[0m")
        if failed:   parts.append(f"\033[31m{failed} failed\033[0m")
        if errors:   parts.append(f"\033[31m{errors} errors\033[0m")
        if skipped:  parts.append(f"\033[33m{skipped} skipped\033[0m")
        if warnings_count: parts.append(f"\033[33m{warnings_count} warnings\033[0m")
        f.write(f"{', '.join(parts)} in {elapsed:.2f}s ({elapsed/60:.0f}m {elapsed%60:.0f}s)\n")
        f.write(f"exit code: {exitstatus}\n")
        f.write(f"generated: {_dt.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
