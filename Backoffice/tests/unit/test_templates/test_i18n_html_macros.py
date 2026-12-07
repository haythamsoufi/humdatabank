"""``macros/i18n_html.html``: translated sentences with HTML placeholders without ``|safe``.

Flask-Babel installs Jinja's *newstyle* gettext callables, so with autoescape on ``_()`` returns
``Markup`` and ``Markup % kwargs`` keeps ``Markup`` arguments untouched but escapes every other
argument. The macros return ``Markup`` (constant tags, autoescaped text), which is why no
``|safe`` is needed and why dynamic values stay escaped.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES = Path(__file__).resolve().parents[3] / "app" / "templates"

CATALOG = {
    "Go to %(data)s": "Aller à %(data)s",
    "Data": "Données",
}


def _env() -> Environment:
    """Jinja environment configured like Flask-Babel's (extension + newstyle callables, autoescape on)."""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html"]),
        extensions=["jinja2.ext.i18n"],
    )
    env.install_gettext_callables(
        gettext=lambda s: CATALOG.get(s, s),
        ngettext=lambda s, p, n: s if n == 1 else p,
        newstyle=True,
    )
    return env


def _render(source: str, **ctx) -> str:
    env = _env()
    return env.from_string(
        "{% from 'macros/i18n_html.html' import strong, span, code %}" + source
    ).render(**ctx)


def test_markup_placeholder_is_not_double_escaped():
    out = _render("{{ _('Go to %(data)s', data=strong(_('Data'))) }}")
    assert out == "Aller à <strong>Données</strong>"
    assert "&lt;strong&gt;" not in out


def test_attributes_and_ids_render_for_js_hooks():
    out = _render(
        "{{ _('Total: %(count)s', count=span(n, 'total-words-count')) }}", n=3
    )
    assert out == 'Total: <span id="total-words-count">3</span>'
    assert _render("{{ code('_validation_status') }}") == (
        '<code class="bg-gray-100 px-1 rounded">_validation_status</code>'
    )


def test_dynamic_argument_is_escaped_inside_macro():
    payload = "<script>alert(1)</script>"
    out = _render("{{ _('Go to %(data)s', data=strong(name)) }}", name=payload)
    assert "<script>" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert out.startswith("Aller à <strong>") and out.endswith("</strong>")


def test_quotes_in_id_argument_cannot_break_the_attribute():
    out = _render("{{ span('x', ident) }}", ident='a" onclick="evil()')
    assert 'onclick="evil()"' not in out
    assert "&#34;" in out


def test_plain_string_argument_is_escaped_not_rendered_as_markup():
    """Documents why a bare '<strong>' string argument needed |safe (and why we use the macros)."""
    out = _render("{{ _('Go to %(data)s', data='<strong>Data</strong>') }}")
    assert "&lt;strong&gt;Data&lt;/strong&gt;" in out


@pytest.mark.parametrize(
    "name",
    [
        "auth/account_settings.html",
        "admin/common_words/manage_common_words.html",
        "admin/lists/manage_lists.html",
        "admin/templates/kobo_data_import.html",
    ],
)
def test_converted_templates_compile_and_use_macro_import(name):
    env = _env()
    source, _, _ = env.loader.get_source(env, name)
    env.parse(source)
    assert "macros/i18n_html.html" in source
    assert "|safe" not in source.replace("|tojson|safe", "").replace("| tojson | safe", "")
