"""Section chips belong to this plugin. The entry form shows none."""

from __future__ import annotations

import pytest

from plugins.global_award.plugin import GlobalAwardPlugin
from plugins.global_award.section_heading import badge_kind

pytestmark = pytest.mark.unit


class _Section:
    def __init__(self, kind):
        self.config = {"marc": {"kind": kind}} if kind else {}


def test_entry_form_shows_no_chips():
    plugin = GlobalAwardPlugin()
    for kind in ("objective", "outcome", "goal", "cross_cutting", "topic"):
        assert badge_kind(_Section(kind), "entry") is None
        assert plugin.get_section_heading_html(_Section(kind), surface="entry") == ""


def test_form_builder_keeps_every_level():
    for kind in ("objective", "outcome", "goal", "cross_cutting", "topic"):
        assert badge_kind(_Section(kind), "builder") == kind


def test_sections_without_a_logframe_level_have_no_chip():
    assert badge_kind(_Section(None), "entry") is None
    assert badge_kind(_Section(""), "builder") is None
    plain = _Section(None)
    plain.config = {"other": 1}
    assert badge_kind(plain, "entry") is None
