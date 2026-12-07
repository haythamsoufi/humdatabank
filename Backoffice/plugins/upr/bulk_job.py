"""Callers outside the plugin still import ``plugins.upr.bulk_job``."""
import sys

from plugins.upr.dashboards import bulk_job as _target

sys.modules[__name__] = _target
