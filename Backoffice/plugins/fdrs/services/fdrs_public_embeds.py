"""Legacy ``GET /api/embeddedcontent`` from Admin → Embed Content.

The data.ifrc.org client injects ``EmbedCode`` as HTML. That string is the same
iframe the admin Copy button builds. One title and one description are copied
into every language field, because Embed Content is not translated.

The FDRS frontend asks for five types (:data:`FRONTEND_EMBEDS`). For each one,
FDRS Tools → Embeds chooses where the page comes from (``fdrs_endpoint_source``):

* **Databank**: the active Embed Content rows whose page slot matches, in sort
  order. Category is ignored. A type switched to Databank with no active row
  falls back to the original API, so a page never goes blank by accident.
* **Original API**: the request is forwarded to the original data API.

``default_source`` is what a type uses until someone chooses. The three older
types default to Databank. ``OCAC`` and ``BOCA`` default to the original API,
so creating an embed does not change the website until it is switched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from typing import Any
from urllib.parse import urljoin

from flask import has_request_context, request

from app.models import EmbedContent

EMBED_SOURCE_DATABANK = "databank"
EMBED_SOURCE_ORIGINAL = "original"


@dataclass(frozen=True)
class FrontendEmbed:
    """One ``type`` value the FDRS frontend sends to ``/api/embeddedcontent``."""

    embed_type: str
    page_slot: str
    label: str
    summary: str
    category: str
    default_source: str = EMBED_SOURCE_DATABANK
    # The original API answers these with one JSON object, not a list.
    single: bool = False


FRONTEND_EMBEDS: tuple[FrontendEmbed, ...] = (
    FrontendEmbed(
        "UNIFIED-PLANNING",
        "unified_planning",
        "Unified Planning",
        "Dashboards on the Unified Planning page.",
        "analysis",
    ),
    FrontendEmbed(
        "OVERVIEW-INTERNATIONAL",
        "overview_international",
        "International Overview",
        "Dashboards on the international overview page.",
        "other",
    ),
    FrontendEmbed(
        "GLOBAL-INITIATIVES",
        "global_initiatives",
        "Global Initiatives",
        "Dashboards on the Global Initiatives page.",
        "global_initiative",
    ),
    FrontendEmbed(
        "OCAC",
        "ocac",
        "OCAC",
        "Organisational Capacity Assessment and Certification dashboard.",
        "other",
        EMBED_SOURCE_ORIGINAL,
        single=True,
    ),
    FrontendEmbed(
        "BOCA",
        "boca",
        "BOCA",
        "Branch Organisational Capacity Assessment dashboard.",
        "other",
        EMBED_SOURCE_ORIGINAL,
        single=True,
    ),
)

# Legacy ``type`` values the FDRS dashboard pages send.
EMBED_TYPE_TO_PAGE_SLOT = {item.embed_type: item.page_slot for item in FRONTEND_EMBEDS}
_BY_TYPE = {item.embed_type: item for item in FRONTEND_EMBEDS}

_TABLEAU_EMBEDDED = re.compile(r"[:?&]embed\s*=\s*y", re.IGNORECASE)


def frontend_embed(embed_type: str) -> FrontendEmbed | None:
    return _BY_TYPE.get((embed_type or "").strip().upper())


def serves_embed_type(embed_type: str) -> bool:
    key = (embed_type or "").strip().upper()
    return key in EMBED_TYPE_TO_PAGE_SLOT


def legacy_payload(embed_type: str) -> list[dict[str, Any]] | dict[str, Any] | None:
    """What ``/api/embeddedcontent`` answers for one page, in the original API's shape.

    A list for the dashboard pages, one object (the first active row) for OCAC
    and BOCA. ``None`` when the page has no active row.
    """
    rows = legacy_embeds(embed_type)
    if not rows:
        return None
    spec = frontend_embed(embed_type)
    if spec is not None and spec.single:
        return {**rows[0], "Type": spec.embed_type}
    return rows


def legacy_embeds(embed_type: str) -> list[dict[str, Any]]:
    """Rows for one FDRS page, in the shape ``embeddedcontent`` already parses."""
    key = (embed_type or "").strip().upper()
    rows = (
        EmbedContent.query.filter_by(is_active=True, page_slot=EMBED_TYPE_TO_PAGE_SLOT[key])
        .order_by(EmbedContent.sort_order, EmbedContent.id)
        .all()
    )
    return [_legacy_row(row) for row in rows]


def _legacy_row(row: EmbedContent) -> dict[str, Any]:
    title = row.title or ""
    text = row.description or ""
    return {
        "Id": row.id,
        "TitleEn": title,
        "TitleEs": title,
        "TitleFr": title,
        "TitleAr": title,
        "TextEn": text,
        "TextEs": text,
        "TextFr": text,
        "TextAr": text,
        "Order": row.sort_order or 0,
        "EmbedCode": iframe_tag(_absolute_url(row.embed_url), title, row.embed_type),
    }


def iframe_tag(url: str, title: str, embed_type: str | None) -> str:
    """The admin Copy iframe tag: full width, 640px tall, no border."""
    src = _tableau_src(url) if (embed_type or "").strip().lower() == "tableau" else (url or "").strip()
    label = escape(title or "Embed", quote=True)
    return (
        f'<iframe title="{label}" src="{escape(src, quote=True)}" '
        'style="width:100%;height:640px;border:0;"></iframe>'
    )


def _tableau_src(url: str) -> str:
    src = (url or "").strip()
    if not src or _TABLEAU_EMBEDDED.search(src):
        return src
    joiner = "&" if "?" in src else "?"
    return f"{src}{joiner}:embed=y&:showVizHome=no"


def _absolute_url(url: str | None) -> str:
    raw = (url or "").strip()
    if raw.startswith("/") and has_request_context():
        return urljoin(request.host_url, raw.lstrip("/"))
    return raw
