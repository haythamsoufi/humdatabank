"""
NSD master import. Hand-written so upload, check and cancel stay in the catalog
after they were removed from the activity skip list.
Regenerate would overwrite this file: python scripts/dev/generate_activity_endpoint_catalog.py
"""

from __future__ import annotations

from app.utils.activity.activity_endpoint_catalog.spec import ActivityEndpointSpec


SPECS: dict[tuple[str, str], ActivityEndpointSpec] = {
    ("POST", "nsd_import.cancel"): ActivityEndpointSpec(description="Cancelled an NSD master import", activity_type="admin_other"),
    ("POST", "nsd_import.check_stored"): ActivityEndpointSpec(description="Checked a stored NSD master workbook", activity_type="admin_other"),
    ("POST", "nsd_import.run_import"): ActivityEndpointSpec(description="Ran an NSD master import", activity_type="admin_other"),
    ("POST", "nsd_import.upload"): ActivityEndpointSpec(description="Uploaded an NSD master workbook", activity_type="admin_other"),
}
