"""Production core still imports ``plugins.upr.api_cache``."""
import sys

from plugins.upr.extracts import api_cache as _target

sys.modules[__name__] = _target
