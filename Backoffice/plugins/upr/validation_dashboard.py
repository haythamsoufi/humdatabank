"""Production core still imports ``plugins.upr.validation_dashboard``."""
import sys

from plugins.upr.validation import validation_dashboard as _target

sys.modules[__name__] = _target
