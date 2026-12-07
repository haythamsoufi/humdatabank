"""Production core still imports ``plugins.upr.flow``."""
import sys

from plugins.upr.analysis import flow as _target

sys.modules[__name__] = _target
