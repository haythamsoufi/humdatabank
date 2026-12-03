"""Give a newly created user access to the NSD projects that name their email.

When a User row is inserted (Manage Users, or a first SSO sign-in), the core ``project`` registry is searched for NSD
projects that have that email as focal point or project manager (``lower(trim(email))``). The person gets access to
each of those projects (``user_entity_permissions`` with entity type ``project``), not to the whole country.
Access Group membership is not granted here: the NSD import does that, or an admin on the user form. Nothing is ever
removed. A failure here is logged and never blocks the account creation.
"""
import logging

from sqlalchemy import event, text

from app.models import User

log = logging.getLogger(__name__)

_MATCHES = text("""
    SELECT DISTINCT id
    FROM project
    WHERE portfolio = 'NSD'
      AND (
        lower(trim(coalesce(focal_email, ''))) = :email
        OR lower(trim(coalesce(manager_email, ''))) = :email
      )
""")

_GRANT_PROJECT = text("""
    INSERT INTO user_entity_permissions (user_id, entity_type, entity_id, created_at)
    SELECT :uid, 'project', :pid, now()
    WHERE NOT EXISTS (SELECT 1 FROM user_entity_permissions
                      WHERE user_id = :uid AND entity_type = 'project' AND entity_id = :pid)
""")


def _plugin_active() -> bool:
    try:
        from flask import current_app

        manager = getattr(current_app, 'plugin_manager', None)
        return bool(manager and manager.is_plugin_active('nsd_projects'))
    except RuntimeError:  # no app context
        return False


def grant_for_new_user(mapper, connection, user):
    if not _plugin_active():
        return
    email = (user.email or '').strip().lower()
    if not email:
        return
    try:
        with connection.begin_nested():  # savepoint: a problem here must not poison the user insert
            try:
                project_ids = [r.id for r in connection.execute(_MATCHES, {'email': email}).all() if r.id]
            except Exception:  # table may not exist yet during early migrate
                log.debug('NSD funds: project lookup skipped for %s', email, exc_info=True)
                project_ids = []
            for project_id in project_ids:
                connection.execute(_GRANT_PROJECT, {'uid': user.id, 'pid': project_id})
        if project_ids:
            log.info('NSD funds: new user %s got access to %s NSD project(s) that name them', email, len(project_ids))
    except Exception:  # noqa: BLE001
        log.exception('NSD funds: could not grant project access to new user %s', email)


if not event.contains(User, 'after_insert', grant_for_new_user):
    event.listen(User, 'after_insert', grant_for_new_user)
