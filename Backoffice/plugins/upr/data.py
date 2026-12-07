"""Callers outside the plugin still import ``plugins.upr.data``."""
import sys

from plugins.upr.dashboards import data as _target

sys.modules[__name__] = _target
