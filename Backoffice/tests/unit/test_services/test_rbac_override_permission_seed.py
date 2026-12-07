"""PL-16: the override-preferences permission is seeded, grantable and kept out of admin_full. DB-free."""
from app.services.email.campaign_broadcast import OVERRIDE_PREFERENCES_PERMISSION
from app.services.organization.rbac_seed_service import (
    _ADMIN_FULL_EXCLUDED_PERMISSION_CODES,
    _baseline_roles,
    _permission_catalog,
)

CODE = "admin.communication.override_preferences"


def _roles():
    catalog = _permission_catalog()
    return catalog, {r["code"]: r for r in _baseline_roles(catalog)}


def test_code_used_by_the_service_matches_the_seed():
    assert OVERRIDE_PREFERENCES_PERMISSION == CODE


def test_permission_is_in_the_seed_catalog_with_a_label():
    catalog, _ = _roles()
    entries = [entry for entry in catalog if entry[0] == CODE]
    assert len(entries) == 1
    _code, name, description = entries[0]
    assert name and "audited" in description


def test_system_manager_holds_it():
    _, roles = _roles()
    assert CODE in roles["system_manager"]["permission_codes"]


def test_admin_full_does_not_silently_include_it():
    _, roles = _roles()
    assert CODE in _ADMIN_FULL_EXCLUDED_PERMISSION_CODES
    assert CODE not in roles["admin_full"]["permission_codes"]


def test_regular_communication_manager_does_not_hold_it():
    _, roles = _roles()
    assert CODE not in roles["admin_communication_manager"]["permission_codes"]


def test_dedicated_role_makes_it_grantable():
    _, roles = _roles()
    perms = set(roles["admin_communication_override"]["permission_codes"])
    assert perms == {"admin.communication.manage", CODE}


def test_only_system_manager_and_the_dedicated_role_carry_it():
    _, roles = _roles()
    holders = {code for code, role in roles.items() if CODE in role["permission_codes"]}
    assert holders == {"system_manager", "admin_communication_override"}


def test_plugin_permission_text_matches_the_system_manager_only_activation_policy():
    catalog, _ = _roles()
    description = next(d for c, _n, d in catalog if c == "admin.plugins.manage")
    assert "System Manager only" in description and "Activating" in description
