"""Production core still imports template ids from ``plugins.upr.catalog``."""
import sys

from plugins.upr.dashboards import catalog as _target

sys.modules[__name__] = _target
