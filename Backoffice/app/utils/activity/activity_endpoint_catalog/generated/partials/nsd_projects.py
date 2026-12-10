"""
NSD deadlines. The mark endpoint is a POST the catalog gap check expects.
Regenerate would overwrite this file: python scripts/dev/generate_activity_endpoint_catalog.py
"""

from __future__ import annotations

from app.utils.activity.activity_endpoint_catalog.spec import ActivityEndpointSpec


SPECS: dict[tuple[str, str], ActivityEndpointSpec] = {
    ("POST", "nsd_projects.mark_deadline"): ActivityEndpointSpec(description="Marked an NSD deadline email as sent", activity_type="admin_other"),
}
