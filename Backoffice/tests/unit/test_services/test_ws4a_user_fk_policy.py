"""PL-4 / PL-13 / PL-15: user-deletion code must cover every NO ACTION FK to user.id (DB-free).

The set of FKs that the database refuses to cascade (NOT NULL ownership columns kept at NO
ACTION by migration c4a2b8d3e516) has to equal the set re-pointed by
``user_lifecycle.REASSIGNED_USER_COLUMNS``. A new NOT NULL user FK without handling fails here.
"""

from __future__ import annotations

import importlib
import importlib.util
import pkgutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.platform import user_lifecycle as lc

BACKOFFICE = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def metadata():
    import app.models  # noqa: F401

    for mod in pkgutil.iter_modules(app.models.__path__):
        importlib.import_module(f"app.models.{mod.name}")
    from app.extensions import db

    return db.metadata


def _ws5a_policy_module():
    path = BACKOFFICE / "tests" / "unit" / "test_ws5a_schema_policy.py"
    spec = importlib.util.spec_from_file_location("ws4a_ws5a_policy_table", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _lifecycle_columns(metadata):
    import app.models as models

    out = set()
    for _label, model_name, column in lc.REASSIGNED_USER_COLUMNS:
        model = getattr(models, model_name)
        out.add((model.__tablename__, column))
    return out


def _no_action_user_fks(metadata):
    found = set()
    for table in metadata.tables.values():
        for fk in table.foreign_keys:
            if fk.column.table.name == "user" and fk.column.name == "id" and not fk.ondelete:
                found.add((table.name, fk.parent.name))
    return found


class TestReassignListMatchesSchemaPolicy:
    def test_reassign_list_equals_models_no_action_user_fks(self, metadata):
        assert _lifecycle_columns(metadata) == _no_action_user_fks(metadata), (
            "every FK to user.id without ON DELETE must be re-pointed by "
            "user_lifecycle.REASSIGNED_USER_COLUMNS (and every entry there must be such an FK)"
        )

    def test_reassign_list_equals_ws5a_policy_table(self, metadata):
        policy = _ws5a_policy_module().USER_FK_NO_ACTION
        assert _lifecycle_columns(metadata) == set(policy)

    def test_reassigned_columns_are_not_null_ownership(self, metadata):
        for table, column in _lifecycle_columns(metadata):
            assert not metadata.tables[table].c[column].nullable, (
                f"{table}.{column} is nullable; relax the FK policy to SET NULL instead of re-pointing"
            )

    def test_guidance_documents_are_covered(self):
        assert ("guidance_documents", "GuidanceDocument", "uploaded_by_user_id") in lc.REASSIGNED_USER_COLUMNS

    def test_labels_are_unique(self):
        labels = [label for label, _m, _c in lc.REASSIGNED_USER_COLUMNS]
        assert len(labels) == len(set(labels))

    def test_every_listed_model_is_exported(self):
        import app.models as models

        for _label, model_name, column in lc.REASSIGNED_USER_COLUMNS:
            assert hasattr(getattr(models, model_name), column)

    def test_preview_reports_every_reassigned_table(self):
        """The deletion preview lists each re-pointed table so admins see what is kept."""
        import inspect

        import app.routes.admin.user_management.helpers as helpers

        source = inspect.getsource(helpers._get_user_deletion_preview)
        for label, _model, _column in lc.REASSIGNED_USER_COLUMNS:
            assert f"'{label}'" in source, label


class TestAdminActionLogSnapshotListener:
    def _fire(self, **fields):
        from app.models.system import AdminActionLog, _fill_admin_action_actor_snapshot

        row = AdminActionLog(**fields)
        conn = MagicMock()
        conn.execute.return_value.first.return_value = ("actor@example.org", "Acting Admin")
        _fill_admin_action_actor_snapshot(None, conn, row)
        return row, conn

    def test_snapshot_filled_from_user_table_outside_a_request(self):
        row, conn = self._fire(admin_user_id=5)
        assert row.actor_email_snapshot == "actor@example.org"
        assert row.actor_name_snapshot == "Acting Admin"
        conn.execute.assert_called_once()

    def test_snapshot_uses_current_user_when_it_is_the_actor(self, flask_app_ctx):
        from app.models.system import AdminActionLog, _fill_admin_action_actor_snapshot

        row = AdminActionLog(admin_user_id=5)
        conn = MagicMock()
        me = SimpleNamespace(id=5, is_authenticated=True, email="me@example.org", name="Me")
        with patch("flask_login.current_user", me):
            _fill_admin_action_actor_snapshot(None, conn, row)
        assert row.actor_email_snapshot == "me@example.org"
        conn.execute.assert_not_called()

    def test_existing_snapshot_is_never_overwritten(self):
        row, conn = self._fire(admin_user_id=5, actor_email_snapshot="keep@x.org", actor_name_snapshot="Keep")
        assert row.actor_email_snapshot == "keep@x.org"
        conn.execute.assert_not_called()

    def test_no_actor_no_snapshot(self):
        row, conn = self._fire(admin_user_id=None)
        assert row.actor_email_snapshot is None
        conn.execute.assert_not_called()

    def test_lookup_failure_never_breaks_the_insert(self):
        from app.models.system import AdminActionLog, _fill_admin_action_actor_snapshot

        row = AdminActionLog(admin_user_id=5)
        conn = MagicMock()
        conn.execute.side_effect = RuntimeError("db down")
        _fill_admin_action_actor_snapshot(None, conn, row)  # must not raise
        assert row.actor_email_snapshot is None

    def test_listener_is_registered(self):
        from sqlalchemy import event

        from app.models.system import AdminActionLog, _fill_admin_action_actor_snapshot

        assert event.contains(AdminActionLog, "before_insert", _fill_admin_action_actor_snapshot)


@pytest.fixture
def flask_app_ctx():
    from flask import Flask

    app = Flask(__name__)
    app.config["SECRET_KEY"] = "t"
    with app.test_request_context():
        yield app
