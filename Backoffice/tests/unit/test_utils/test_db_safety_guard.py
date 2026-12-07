"""Pure unit tests for the destructive-test-DB guard (OPS-1). No database needed."""
import pytest

from tests.db_safety import (
    ALLOW_NONLOCAL_ENV,
    UnsafeTestDatabaseError,
    assert_safe_test_database,
    is_local_host,
    is_test_database_name,
    unsafe_reason,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "name",
    ["test_db", "hum_databank_test", "test_hum", "hum_databank_test_gw0", "test_db_gw12", "TEST_DB"],
)
def test_test_database_names_accepted(name):
    assert is_test_database_name(name)


@pytest.mark.parametrize(
    "name", ["", None, "hum_databank", "postgres", "production", "testing_data", "contest", "app_test_prod"]
)
def test_non_test_database_names_rejected(name):
    assert not is_test_database_name(name)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "", None, "LOCALHOST"])
def test_local_hosts(host):
    assert is_local_host(host)


@pytest.mark.parametrize("host", ["db.example.com", "10.0.0.5", "myserver.postgres.database.azure.com"])
def test_remote_hosts(host):
    assert not is_local_host(host)


def test_missing_url_is_unsafe_and_mentions_test_database_url():
    assert "TEST_DATABASE_URL" in unsafe_reason(None, env={})
    assert "TEST_DATABASE_URL" in unsafe_reason("", env={})


def test_safe_local_test_db_passes():
    url = "postgresql+psycopg2://postgres:postgres@localhost:5432/test_db"
    assert unsafe_reason(url, env={}) is None
    assert_safe_test_database(url, env={})


def test_non_test_name_is_refused_even_on_localhost():
    url = "postgresql://app:secret@localhost:5432/hum_databank"
    assert "does not look like a test database" in unsafe_reason(url, env={})
    with pytest.raises(UnsafeTestDatabaseError):
        assert_safe_test_database(url, env={})


def test_remote_host_refused_without_override():
    url = "postgresql://app:secret@prod-db.example.com:5432/hum_databank_test"
    assert "not local" in unsafe_reason(url, env={})


def test_remote_host_allowed_with_explicit_override():
    url = "postgresql://app:secret@postgres-service:5432/hum_databank_test"
    assert unsafe_reason(url, env={ALLOW_NONLOCAL_ENV: "1"}) is None


def test_override_does_not_bypass_name_check():
    url = "postgresql://app:secret@postgres-service:5432/hum_databank"
    assert unsafe_reason(url, env={ALLOW_NONLOCAL_ENV: "1"}) is not None


def test_error_message_never_leaks_password():
    url = "postgresql://app:SuperSecret123@prod-db.example.com:5432/hum_databank"
    with pytest.raises(UnsafeTestDatabaseError) as exc:
        assert_safe_test_database(url, env={})
    assert "SuperSecret123" not in str(exc.value)


def test_sqlite_is_not_blocked():
    assert unsafe_reason("sqlite:///:memory:", env={}) is None
