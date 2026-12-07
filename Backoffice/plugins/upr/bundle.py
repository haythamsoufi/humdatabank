"""Callers outside the plugin still import ``plugins.upr.bundle``."""
import sys

from plugins.upr.dashboards import bundle as _target

sys.modules[__name__] = _target
