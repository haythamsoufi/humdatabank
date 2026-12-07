"""Production core still imports ``plugins.upr.mobile``."""
import sys

from plugins.upr.documents import mobile as _target

sys.modules[__name__] = _target
