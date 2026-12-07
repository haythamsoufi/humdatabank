"""
Central permission-change signal for the AI tool cache (AI-21).

Role / permission assignments, entity-access grants and AI-document ACLs are written from many
places (admin RBAC and user-management handlers, mobile admin, seeding, translation review, the
AI document routes, ...). Instead of sprinkling a call after every one of those commits, this
module listens on the SQLAlchemy ``Session`` and calls
:func:`app.services.ai.tools._cache.notify_permissions_changed` **after the commit** that
persisted a change to any permission-bearing table, so cached tool results computed under the old
permissions can never be served afterwards.

Tracked changes (ORM add / modify / delete and bulk ``Query.update`` / ``Query.delete``):

* RBAC: ``rbac_role``, ``rbac_permission``, ``rbac_role_permission``, ``rbac_user_role``,
  ``rbac_access_grant``
* Entity access: ``user_entity_permissions``
* AI document ACL: ``ai_documents`` rows whose ``is_public`` / ``allowed_roles`` / ``searchable`` /
  ownership / country-scope columns changed (status / statistics updates are ignored), and any
  delete of such a row

Failures are logged and swallowed (best effort): a cache-invalidation problem must not turn a
successful permission change into an error. Rolled-back transactions do not bump.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Set

from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Tables whose every change affects who may see what.
PERMISSION_TABLES = frozenset(
    {
        "rbac_role",
        "rbac_permission",
        "rbac_role_permission",
        "rbac_user_role",
        "rbac_access_grant",
        "user_entity_permissions",
    }
)

AI_DOCUMENT_TABLE = "ai_documents"
#: ``AIDocument`` attributes that decide document visibility.
AI_DOCUMENT_ACL_ATTRS = frozenset(
    {"is_public", "allowed_roles", "searchable", "user_id", "country_id", "countries", "geographic_scope"}
)

_SESSION_FLAG = "ai_permission_epoch_reasons"
_registered = False


def _table_name(obj: Any) -> str:
    return str(getattr(obj, "__tablename__", "") or "")


def _ai_document_acl_changed(obj: Any) -> bool:
    try:
        state = sa_inspect(obj)
        return any(state.attrs[name].history.has_changes() for name in AI_DOCUMENT_ACL_ATTRS if name in state.attrs)
    except Exception:
        return True  # cannot tell: invalidate rather than risk a stale ACL


def _reasons_for(session: Session) -> Set[str]:
    reasons: Set[str] = set()
    for group, label in ((session.new, "add"), (session.deleted, "delete"), (session.dirty, "update")):
        for obj in group:
            table = _table_name(obj)
            if table in PERMISSION_TABLES:
                reasons.add(f"{table}:{label}")
            elif table == AI_DOCUMENT_TABLE:
                if label in ("add", "delete"):
                    # A new / removed document changes what is visible; ``add`` only matters if it
                    # carries ACL data, but new documents are rare and invalidation is cheap.
                    reasons.add(f"{table}:{label}")
                elif _ai_document_acl_changed(obj):
                    reasons.add(f"{table}:acl")
    return reasons


def _mark(session: Session, reasons: Iterable[str]) -> None:
    reasons = set(reasons)
    if not reasons:
        return
    session.info.setdefault(_SESSION_FLAG, set()).update(reasons)


def _after_flush(session: Session, flush_context: Any) -> None:
    try:
        _mark(session, _reasons_for(session))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("AI permission epoch: flush inspection failed: %s", exc)
        _mark(session, {"unknown:flush-inspection-failed"})


def _bulk_values_touch_acl(context: Any) -> bool:
    try:
        values = getattr(context, "values", None)
        if not values:
            return True
        names = {str(getattr(k, "key", k)) for k in (values.keys() if hasattr(values, "keys") else values)}
        return bool(names & AI_DOCUMENT_ACL_ATTRS)
    except Exception:
        return True


def _after_bulk(context: Any, *, kind: str) -> None:
    try:
        table = str(getattr(getattr(context, "mapper", None), "local_table", None).name)  # type: ignore[union-attr]
    except Exception:
        table = ""
    if table in PERMISSION_TABLES:
        _mark(context.session, {f"{table}:bulk-{kind}"})
    elif table == AI_DOCUMENT_TABLE and (kind == "delete" or _bulk_values_touch_acl(context)):
        _mark(context.session, {f"{table}:bulk-{kind}"})


def _after_bulk_update(update_context: Any) -> None:
    _after_bulk(update_context, kind="update")


def _after_bulk_delete(delete_context: Any) -> None:
    _after_bulk(delete_context, kind="delete")


def _after_commit(session: Session) -> None:
    reasons = session.info.pop(_SESSION_FLAG, None)
    if not reasons:
        return
    from app.services.ai.tools._cache import notify_permissions_changed

    notify_permissions_changed(", ".join(sorted(reasons)))


def _after_rollback(session: Session) -> None:
    session.info.pop(_SESSION_FLAG, None)


_LISTENERS = (
    ("after_flush", _after_flush),
    ("after_bulk_update", _after_bulk_update),
    ("after_bulk_delete", _after_bulk_delete),
    ("after_commit", _after_commit),
    ("after_rollback", _after_rollback),
)


def register_permission_epoch_listeners() -> bool:
    """Attach the listeners to ``sqlalchemy.orm.Session`` (idempotent). True when newly registered."""
    global _registered
    newly = False
    for name, fn in _LISTENERS:
        if not event.contains(Session, name, fn):
            event.listen(Session, name, fn)
            newly = True
    _registered = True
    return newly


def unregister_permission_epoch_listeners() -> None:
    """Detach the listeners (tests)."""
    global _registered
    for name, fn in _LISTENERS:
        if event.contains(Session, name, fn):
            event.remove(Session, name, fn)
    _registered = False


def listeners_registered() -> bool:
    return all(event.contains(Session, name, fn) for name, fn in _LISTENERS)
