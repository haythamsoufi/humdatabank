"""The form builder and entry form show section titles without logframe chips."""

from __future__ import annotations

import pytest

from plugins.global_award.plugin import GlobalAwardPlugin

pytestmark = pytest.mark.unit


class _Section:
    def __init__(self, kind):
        self.config = {"marc": {"kind": kind}} if kind else {}


def test_section_titles_have_no_logframe_chips():
    plugin = GlobalAwardPlugin()
    for kind in ("objective", "outcome", "goal", "cross_cutting", "topic"):
        section = _Section(kind)
        assert plugin.get_section_heading_html(section, surface="entry") == ""
        assert plugin.get_section_heading_html(section, surface="builder") == ""


def test_plain_sections_have_no_heading_markup():
    plugin = GlobalAwardPlugin()
    plain = _Section(None)
    plain.config = {"other": 1}
    assert plugin.get_section_heading_html(plain, surface="builder") == ""
