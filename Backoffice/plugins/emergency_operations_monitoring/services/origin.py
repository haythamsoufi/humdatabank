"""Emergency Appeals that began as a DREF.

GO keeps the appeal code when a DREF is followed by an Emergency Appeal, so the operation already
holds the DREF stages (application, operational updates, final report) beside the ``Appeal-`` stage.
That DREF history, and the monitoring plan built from it, can seed the appeal's own plan.

GO's ``dref3`` feed also tags a DREF allocated as a loan against an appeal as ``EA``, and the
two look the same in the stored stages. This module only reports what is stored.
"""

from __future__ import annotations

from collections import defaultdict

from plugins.emergency_operations_monitoring.constants import APPEAL_STAGE_PREFIX
from plugins.emergency_operations_monitoring.models import DrefBaseline
from plugins.emergency_operations_monitoring.services.go_parse import is_emergency_appeal


def dref_origins(operations) -> dict[int, list[str]]:
    """Operation id -> the DREF stages stored for it, for each Emergency Appeal that also has some.

    The stages are in the order GO stored them, with repeats kept (two applications show twice).
    An operation that is not an Emergency Appeal, or has no DREF stage, is not in the result.
    """
    appeals = {
        operation.id: operation
        for operation in operations
        if is_emergency_appeal(operation.appeal_type or "")
    }
    if not appeals:
        return {}
    stages: dict[int, list[str]] = defaultdict(list)
    has_appeal_stage: set[int] = set()
    rows = (
        DrefBaseline.query.filter(DrefBaseline.operation_id.in_(list(appeals)))
        .order_by(DrefBaseline.operation_id, DrefBaseline.id)
        .all()
    )
    for baseline in rows:
        if str(baseline.go_stage_id or "").startswith(APPEAL_STAGE_PREFIX):
            has_appeal_stage.add(baseline.operation_id)
        else:
            stages[baseline.operation_id].append(baseline.stage or "")
    return {op_id: names for op_id, names in stages.items() if op_id in has_appeal_stage and names}
