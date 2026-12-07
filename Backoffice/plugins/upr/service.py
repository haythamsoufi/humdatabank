"""Callers outside the plugin still import ``plugins.upr.service``."""
import sys

from plugins.upr.dashboards import service as _target

sys.modules[__name__] = _target
