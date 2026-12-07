"""Production core still imports ``plugins.upr.capacity_comparison``."""
import sys

from plugins.upr.dashboards import capacity_comparison as _target

sys.modules[__name__] = _target
