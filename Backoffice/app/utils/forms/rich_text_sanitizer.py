"""Sanitizer for Blank/Note rich-text bodies (moved out of the form-builder route helpers so
utils/templates can use it without importing route modules; BE-7)."""

# Survives bleach as plain text; replaced with an extra <br> after block normalization.
_BLANK_PARA_GAP = '\uE000fb_para_gap\uE001'
_EMPTY_BLOCK_INNER = r'(?:\s|&nbsp;|&#160;|&#xA0;|<br\s*/?>\s*)*'


def _expand_blank_para_gaps(html: str) -> str:
    """Turn empty-block markers into <br> runs (one blank line in the editor)."""
    import re

    if _BLANK_PARA_GAP not in html:
        return html
    parts = html.split(_BLANK_PARA_GAP)
    out = parts[0]
    for part in parts[1:]:
        if re.search(r'(?:<br\s*/?>\s*)$', out, re.I):
            out += '<br>'
        else:
            out += '<br><br>'
        out += part
    return out


def _mark_leading_break_in_blocks(html: str) -> str:
    """Contenteditable often starts a new block with <br> before the next paragraph."""
    import re

    for tag in ('div', 'p'):
        html = re.sub(
            rf'(?is)<{tag}[^>]*>\s*<br\s*/?>\s*(?=.+?</{tag}\s*>)',
            rf'<{tag}>{_BLANK_PARA_GAP}',
            html,
        )
    return html


def _block_close_to_br(html: str, tag: str) -> str:
    """Convert block closings to <br> without doubling a trailing soft break inside the block."""
    import re

    html = re.sub(rf'(?i)<br\s*/?>\s*</{tag}\s*>', '<br>', html)
    html = re.sub(rf'(?i)</{tag}\s*>', '<br>', html)
    return html


def sanitize_blank_body_html(html: str) -> str:
    """
    Sanitize HTML produced by the Blank/Note rich-text body editor.
    Allows bold, italic, text colour (including colour painted onto b/i/a), and hyperlinks (http/https/mailto only).
    Normalizes Excel/contenteditable line breaks (\n, <div>, <p>) into <br>.
    """
    if not html or not isinstance(html, str):
        return html or ''

    import re

    html = html.replace('\r\n', '\n').replace('\r', '\n')

    # Plain text only (e.g. Excel) — convert newlines to <br>.
    if '<' not in html:
        return html.replace('\n', '<br>')

    # Word soft-wraps often put *only* a newline between inline tags
    # (</span>\n<span>). That must become a space, not be deleted — otherwise
    # "are</span>\n<span>included" saves as "areincluded".
    # Always keep a single space for any inter-tag whitespace.
    html = re.sub(r'>[\s\u00a0]+<', '> <', html)

    # Empty contenteditable blocks (user pressed Enter twice) must stay as a visible
    # blank line. Mark them before <div>/<p> → <br> conversion.
    for tag in ('div', 'p'):
        html = re.sub(
            rf'(?i)<{tag}[^>]*>{_EMPTY_BLOCK_INNER}</{tag}>',
            _BLANK_PARA_GAP,
            html,
        )

    html = _mark_leading_break_in_blocks(html)

    # Contenteditable wraps lines in <div>/<p>; turn those into <br>.
    html = re.sub(r'(?i)<div[^>]*>', '', html)
    html = _block_close_to_br(html, 'div')
    html = re.sub(r'(?i)<p[^>]*>', '', html)
    html = _block_close_to_br(html, 'p')

    # Any leftover newlines inside text are also word separators.
    html = html.replace('\n', ' ')
    html = re.sub(r' {2,}', ' ', html)

    html = re.sub(r'(?:<br\s*/?>)+\s*$', '', html)

    try:
        import bleach
        from bleach.css_sanitizer import CSSSanitizer
        from urllib.parse import urlparse

        SAFE_SCHEMES = {'http', 'https', 'mailto', ''}

        # execCommand('foreColor') paints the existing <b>/<i>/<a>, not a new
        # <span>. Keep style on those tags; CSSSanitizer still allows only color.
        _color_style_tags = {'span', 'b', 'strong', 'em', 'i', 'a', 'font'}

        def _allowed_attrs(tag, name, value):
            if tag == 'a':
                if name == 'href':
                    try:
                        return urlparse(value).scheme.lower() in SAFE_SCHEMES
                    except Exception:
                        return False
                if name == 'style':
                    return True
                return name in ('target', 'rel')
            if tag in _color_style_tags and name == 'style':
                return True
            if tag == 'font':
                return name == 'color'
            return False

        css_sanitizer = CSSSanitizer(allowed_css_properties=['color'])
        cleaned = bleach.clean(
            html,
            tags=['strong', 'b', 'em', 'i', 'span', 'br', 'font', 'a'],
            attributes=_allowed_attrs,
            css_sanitizer=css_sanitizer,
            strip=True,
        )

        def _force_link(m):
            tag = m.group(0)
            if 'target=' not in tag:
                tag = tag[:-1] + ' target="_blank">'
            if 'rel=' not in tag:
                tag = tag[:-1] + ' rel="noopener noreferrer">'
            return tag

        cleaned = re.sub(r'<a\b[^>]*>', _force_link, cleaned)
        if _BLANK_PARA_GAP in cleaned:
            cleaned = _expand_blank_para_gaps(cleaned)
        cleaned = re.sub(r'(?:<br\s*/?>)+\s*$', '', cleaned)
        return cleaned
    except Exception:
        from markupsafe import escape as _escape

        return str(_escape(re.sub(r'<[^<>]+>', '', html)))
