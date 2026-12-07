"""Production core still imports ``plugins.upr.upr_data``."""
import sys

from plugins.upr.extracts import upr_data as _target

sys.modules[__name__] = _target
