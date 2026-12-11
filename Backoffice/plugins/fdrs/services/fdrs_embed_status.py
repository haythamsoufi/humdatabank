"""FDRS Tools → Embeds: which dashboards the FDRS frontend can show, and how to set them.

The frontend asks ``/api/embeddedcontent`` for the types in
:data:`plugins.fdrs.services.fdrs_public_embeds.FRONTEND_EMBEDS`. Each one is
answered from the Embed Content rows whose ``page_slot`` matches. This module
reports, per type, whether a slot has an active row, and changes the slots:

* :func:`assign_existing` puts an existing Embed Content row in a slot.
* :func:`remove_from_slot` takes a row out of a slot (the row is kept).
* :func:`place_embed` takes an address and either reuses the row that already holds
  it or creates one. Running it twice never makes a duplicate.
* :func:`import_from_original` reads the original data API and does that for every
  embed it returns.

Nothing here commits. The route commits once after a batch, or rolls back.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

import requests
from flask import current_app, has_request_context, request

from app.extensions import db
from app.models import EmbedContent
from app.models.embed_content import validate_embed_url
from plugins.fdrs.services.fdrs_endpoint_source import (
    embed_type_source,
    save_embed_type_source,
    uses_original_api,
)
from plugins.fdrs.services.fdrs_public_embeds import (
    EMBED_SOURCE_DATABANK,
    EMBED_SOURCE_ORIGINAL,
    FRONTEND_EMBEDS,
    FrontendEmbed,
    frontend_embed,
)

OUTCOME_CREATED = "created"
OUTCOME_ASSIGNED = "assigned"
OUTCOME_ALREADY = "already"
OUTCOME_SKIPPED = "skipped"
OUTCOME_FAILED = "failed"

# Types an admin can choose for an address typed in the Embeds tab.
EMBED_KINDS = ("powerbi", "tableau", "iframe", "databank")
# Types tried, in order, for an address found in an original-API ``EmbedCode``.
_IMPORT_KINDS = ("powerbi", "tableau")

ORIGINAL_API_TIMEOUT_SECONDS = 25

_IFRAME_SRC = re.compile(r"<iframe\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE | re.DOTALL)
_PARAM = re.compile(
    r"<param\s+name\s*=\s*['\"]([^'\"]+)['\"]\s+value\s*=\s*['\"]([^'\"]*)['\"]",
    re.IGNORECASE,
)


class OriginalApiError(Exception):
    """The original data API could not give the embeds. The message is safe to show."""


@dataclass(frozen=True)
class EmbedResult:
    embed_type: str
    outcome: str
    title: str
    message: str = ""


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


SOURCE_DATABANK = EMBED_SOURCE_DATABANK
SOURCE_ORIGINAL = EMBED_SOURCE_ORIGINAL

_KIND_LABELS = {
    "powerbi": "Power BI",
    "tableau": "Tableau",
    "iframe": "iframe",
    "databank": "Databank visual",
}


def _source_state(*, choice: str, active_count: int, forwarded_all: bool) -> dict[str, Any]:
    """Where the website gets a page from, and a sentence saying why.

    ``choice`` is the stored switch. ``serving`` is what actually answers: Databank
    only when it is chosen and has an active embed.
    """
    if forwarded_all:
        return {
            "serving": SOURCE_ORIGINAL,
            "note": "The Embedded content endpoint is switched to the original API in the Endpoints tab, so this page is not read from Databank.",
        }
    if choice == SOURCE_DATABANK and active_count:
        return {"serving": SOURCE_DATABANK, "note": ""}
    if choice == SOURCE_DATABANK:
        return {
            "serving": SOURCE_ORIGINAL,
            "note": "Databank is selected but has no active embed, so the original API answers.",
        }
    if active_count:
        return {"serving": SOURCE_ORIGINAL, "note": "A Databank embed is ready. Switch to Databank to use it."}
    return {"serving": SOURCE_ORIGINAL, "note": ""}


def _host(url: str | None) -> str:
    return (urlparse((url or "").strip()).hostname or "").lower()


def embed_status() -> dict[str, Any]:
    """One row per frontend embed type, with the Embed Content rows on each page."""
    items = EmbedContent.query.order_by(EmbedContent.sort_order, EmbedContent.id).all()
    forwarded_all = uses_original_api("embeddedcontent")
    rows: list[dict[str, Any]] = []
    for spec in FRONTEND_EMBEDS:
        in_slot = [item for item in items if item.page_slot == spec.page_slot]
        active = [item for item in in_slot if item.is_active]
        choice = embed_type_source(spec.embed_type)
        rows.append(
            {
                "embed_type": spec.embed_type,
                "page_slot": spec.page_slot,
                "label": spec.label,
                "summary": spec.summary,
                "choice": choice,
                "active_count": len(active),
                "can_use_databank": bool(active),
                **_source_state(choice=choice, active_count=len(active), forwarded_all=forwarded_all),
                "needs_setup": not active,
                "slot_items": [
                    {
                        "id": item.id,
                        "title": item.title,
                        "embed_type": item.embed_type,
                        "kind_label": _KIND_LABELS.get(item.embed_type, item.embed_type),
                        "embed_url": item.embed_url,
                        "host": _host(item.embed_url),
                        "is_active": bool(item.is_active),
                        "sort_order": item.sort_order or 0,
                    }
                    for item in in_slot
                ],
            }
        )
    return {
        "rows": rows,
        "forwarded_all": forwarded_all,
        "missing": [row["embed_type"] for row in rows if row["needs_setup"]],
        "visuals": available_visuals(),
    }


def available_visuals() -> list[dict[str, str]]:
    """Visuals that active plugins offer (the same list Embed Content's form shows)."""
    manager = getattr(current_app, "plugin_manager", None)
    if manager is None:
        return []
    try:
        return list(manager.list_embed_visuals())
    except Exception as exc:
        current_app.logger.warning("Could not list plugin embed visuals: %s", exc)
        return []


def set_source(spec: FrontendEmbed, source: str) -> EmbedResult:
    """Choose Databank or the original API for one page.

    Databank needs an active embed on the page. This commits on its own (the
    stored choice lives in plugin data, not Embed Content).
    """
    if source == SOURCE_DATABANK:
        has_active = (
            EmbedContent.query.filter_by(page_slot=spec.page_slot, is_active=True).first() is not None
        )
        if not has_active:
            return EmbedResult(
                spec.embed_type,
                OUTCOME_FAILED,
                spec.label,
                "Add an embed from Databank first, or show a hidden one.",
            )
    elif source != SOURCE_ORIGINAL:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, spec.label, "Unknown source.")
    if embed_type_source(spec.embed_type) == source:
        return EmbedResult(spec.embed_type, OUTCOME_ALREADY, spec.label, "Nothing changed.")
    error = save_embed_type_source(spec.embed_type, source)
    if error:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, spec.label, error)
    return EmbedResult(spec.embed_type, OUTCOME_ASSIGNED, spec.label, source)


def replace_with_visual(spec: FrontendEmbed, item_id: int, visual_id: str) -> EmbedResult:
    """Swap an embed on ``spec``'s page for a plugin visual, in place."""
    visual = next((v for v in available_visuals() if v.get("id") == visual_id), None)
    if visual is None:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That visual is no longer offered by a plugin.")
    return replace_embed(
        spec,
        item_id,
        title=visual.get("title") or "",
        url=visual.get("url") or "",
        kind="databank",
        aspect_ratio=visual.get("aspect_ratio"),
    )


def place_visual(spec: FrontendEmbed, visual_id: str) -> EmbedResult:
    """Create (or reuse) an Embed Content row for a plugin visual on ``spec``'s page."""
    visual = next((v for v in available_visuals() if v.get("id") == visual_id), None)
    if visual is None:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That visual is no longer offered by a plugin.")
    return place_embed(
        spec,
        title=visual.get("title") or spec.label,
        url=visual.get("url") or "",
        kind="databank",
        description=visual.get("description"),
        aspect_ratio=visual.get("aspect_ratio"),
    )


# ---------------------------------------------------------------------------
# Changing slots
# ---------------------------------------------------------------------------


def _norm_url(url: str | None) -> str:
    raw = (url or "").strip().split("#", 1)[0]
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.rstrip("/")
    rebuilt = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"
    return f"{rebuilt}?{parsed.query}" if parsed.query else rebuilt


def _next_sort_order(spec: FrontendEmbed) -> int:
    top = db.session.query(db.func.max(EmbedContent.sort_order)).filter_by(page_slot=spec.page_slot).scalar()
    return (top or 0) + 1


def assign_existing(spec: FrontendEmbed, item_id: int) -> EmbedResult:
    """Put an Embed Content row in ``spec``'s slot and make it active."""
    item = db.session.get(EmbedContent, item_id)
    if item is None:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That embed no longer exists.")
    if item.page_slot and item.page_slot != spec.page_slot:
        return EmbedResult(
            spec.embed_type,
            OUTCOME_FAILED,
            item.title,
            "That embed already has another page slot. Change it in Embed Content first.",
        )
    if item.page_slot == spec.page_slot and item.is_active:
        return EmbedResult(spec.embed_type, OUTCOME_ALREADY, item.title, "Already set.")
    item.page_slot = spec.page_slot
    item.is_active = True
    return EmbedResult(spec.embed_type, OUTCOME_ASSIGNED, item.title)


def remove_from_slot(spec: FrontendEmbed, item_id: int) -> EmbedResult:
    """Clear the slot of a row. The row stays in Embed Content."""
    item = db.session.get(EmbedContent, item_id)
    if item is None or item.page_slot != spec.page_slot:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That embed is not set for this page.")
    item.page_slot = None
    return EmbedResult(spec.embed_type, OUTCOME_ASSIGNED, item.title, "Removed from the page.")


def _resolve_address(
    url: str, kind: str | None, aspect_ratio: str | None = None
) -> tuple[str, str, str | None, str | None]:
    """``(clean_url, kind, aspect_ratio, error)`` for an address or pasted embed code.

    With no ``kind`` the type is worked out from the address.
    """
    kind = (kind or "").strip().lower()
    if not kind:
        detected_url, detected_kind, detected_ratio = address_from_embed_code(url)
        if not detected_url:
            return "", "", None, "Use a Power BI or Tableau address."
        url, kind = detected_url, detected_kind
        aspect_ratio = aspect_ratio or detected_ratio
    if kind not in EMBED_KINDS:
        return "", "", None, "Choose an embed type."
    valid, url_or_error, snippet_ratio = validate_embed_url(url, kind)
    if not valid:
        return "", "", None, url_or_error
    return url_or_error, kind, aspect_ratio or snippet_ratio, None


def replace_embed(
    spec: FrontendEmbed,
    item_id: int,
    *,
    title: str,
    url: str,
    kind: str | None = None,
    aspect_ratio: str | None = None,
) -> EmbedResult:
    """Change the title and address of an embed on ``spec``'s page, in place.

    The row keeps its page, order and active flag, so the website swaps the
    dashboard without any other change. Pass ``kind`` (for example ``databank``
    for a plugin visual) when the address cannot be detected.
    """
    item = db.session.get(EmbedContent, item_id)
    if item is None or item.page_slot != spec.page_slot:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That embed is not on this page.")
    new_title = (title or "").strip()[:255] or item.title
    requested_kind = kind
    clean_url, kind, ratio, error = _resolve_address(url, requested_kind, aspect_ratio)
    if error and not requested_kind and item.embed_type == "databank":
        clean_url, kind, ratio, error = _resolve_address(url, "databank")
    if error:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, new_title, error)
    wanted = _norm_url(clean_url)
    for other in EmbedContent.query.filter_by(page_slot=spec.page_slot).all():
        if other.id != item.id and _norm_url(other.embed_url) == wanted:
            return EmbedResult(
                spec.embed_type,
                OUTCOME_FAILED,
                new_title,
                f"'{other.title}' on this page already uses that address.",
            )
    if (
        _norm_url(item.embed_url) == wanted
        and item.title == new_title
        and item.embed_type == kind
    ):
        return EmbedResult(spec.embed_type, OUTCOME_ALREADY, item.title, "Nothing changed.")
    item.title = new_title
    item.embed_url = clean_url
    item.embed_type = kind
    item.aspect_ratio = ratio
    return EmbedResult(spec.embed_type, OUTCOME_ASSIGNED, new_title, "Replaced.")


def set_active(spec: FrontendEmbed, item_id: int, active: bool) -> EmbedResult:
    """Show or hide an embed on ``spec``'s page without removing it."""
    item = db.session.get(EmbedContent, item_id)
    if item is None or item.page_slot != spec.page_slot:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, "", "That embed is not on this page.")
    if bool(item.is_active) == bool(active):
        return EmbedResult(spec.embed_type, OUTCOME_ALREADY, item.title, "Nothing changed.")
    item.is_active = bool(active)
    return EmbedResult(spec.embed_type, OUTCOME_ASSIGNED, item.title, "Shown." if active else "Hidden.")


def place_embed(
    spec: FrontendEmbed,
    *,
    title: str,
    url: str,
    kind: str,
    description: str | None = None,
    aspect_ratio: str | None = None,
) -> EmbedResult:
    """Set ``url`` for ``spec``: reuse the row that holds it, or create one."""
    title = (title or "").strip()[:255] or spec.label
    clean_url, kind, ratio, error = _resolve_address(url, kind, aspect_ratio)
    if error:
        return EmbedResult(spec.embed_type, OUTCOME_FAILED, title, error)
    aspect_ratio = ratio

    wanted = _norm_url(clean_url)
    for item in EmbedContent.query.all():
        if _norm_url(item.embed_url) != wanted:
            continue
        if item.page_slot and item.page_slot != spec.page_slot:
            continue
        return assign_existing(spec, item.id)

    item = EmbedContent(
        title=title,
        description=(description or "").strip()[:2000] or None,
        category=spec.category,
        embed_url=clean_url,
        embed_type=kind,
        aspect_ratio=aspect_ratio,
        page_slot=spec.page_slot,
        is_active=True,
        sort_order=_next_sort_order(spec),
    )
    db.session.add(item)
    return EmbedResult(spec.embed_type, OUTCOME_CREATED, title)


# ---------------------------------------------------------------------------
# Import from the original data API
# ---------------------------------------------------------------------------


def fetch_original_embeds(embed_type: str) -> list[dict[str, Any]]:
    """Rows the original data API returns for one embed type."""
    from plugins.fdrs.public_compat_routes import DEFAULT_LEGACY_DATA_API_BASE

    cfg = current_app.config
    base = (cfg.get("FDRS_DATA_API_BASE") or DEFAULT_LEGACY_DATA_API_BASE).rstrip("/")
    key = cfg.get("FDRS_DATA_API_KEY")
    if not key:
        raise OriginalApiError("FDRS_DATA_API_KEY is not configured.")
    if has_request_context() and urlparse(base).netloc.lower() == (request.host or "").lower():
        raise OriginalApiError("FDRS_DATA_API_BASE points at this server.")
    try:
        response = requests.get(
            f"{base}/api/embeddedcontent",
            params={"type": embed_type, "apiKey": key},
            timeout=ORIGINAL_API_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        # The exception text can carry the request URL, which holds the key.
        current_app.logger.warning("FDRS embed import for %s failed: %s", embed_type, type(exc).__name__)
        raise OriginalApiError("The original data API could not be reached.") from None
    if response.status_code != 200:
        raise OriginalApiError(f"The original data API answered {response.status_code}.")
    try:
        payload = response.json()
    except ValueError:
        raise OriginalApiError("The original data API did not return JSON.") from None
    if isinstance(payload, dict):
        # OCAC and BOCA come back as one object. An empty object means nothing is set.
        return [payload] if payload else []
    if not isinstance(payload, list):
        raise OriginalApiError("The original data API returned an unexpected shape.")
    return [row for row in payload if isinstance(row, dict)]


def address_from_embed_code(code: Any) -> tuple[str | None, str | None, str | None]:
    """``(url, kind, aspect_ratio)`` from a legacy ``EmbedCode``, or ``(None, None, None)``.

    Reads an iframe ``src``, or a Tableau placeholder's ``host_url`` and ``name``
    parameters, or a bare address. Only Power BI and Tableau hosts are accepted.
    """
    snippet = code.strip() if isinstance(code, str) else ""
    if not snippet:
        return None, None, None

    candidates: list[str] = []
    iframe = _IFRAME_SRC.search(snippet)
    if iframe:
        candidates.append(html.unescape(iframe.group(1)).strip())
    params = {name.lower(): value for name, value in _PARAM.findall(snippet)}
    if params.get("host_url") and params.get("name"):
        candidates.append(f"{unquote(params['host_url']).rstrip('/')}/views/{params['name']}")
    if not candidates and "<" not in snippet:
        candidates.append(snippet)

    for candidate in candidates:
        for kind in _IMPORT_KINDS:
            valid, url, _ratio = validate_embed_url(candidate, kind)
            if not valid:
                continue
            ratio = None
            if "<" in snippet:
                snippet_valid, _url, snippet_ratio = validate_embed_url(snippet, kind)
                ratio = snippet_ratio if snippet_valid else None
            return url, kind, ratio
    return None, None, None


def _order_of(row: dict[str, Any]) -> int:
    try:
        return int(row.get("Order") or 0)
    except (TypeError, ValueError):
        return 0


def import_from_original(specs: Iterable[FrontendEmbed]) -> list[EmbedResult]:
    """Set each type from what the original data API serves for it."""
    results: list[EmbedResult] = []
    for spec in specs:
        try:
            rows = fetch_original_embeds(spec.embed_type)
        except OriginalApiError as exc:
            results.append(EmbedResult(spec.embed_type, OUTCOME_FAILED, "", str(exc)))
            continue
        if not rows:
            results.append(
                EmbedResult(spec.embed_type, OUTCOME_SKIPPED, "", "The original API has no embeds for this type.")
            )
            continue
        for row in sorted(rows, key=_order_of):
            title = str(row.get("TitleEn") or "").strip()
            url, kind, ratio = address_from_embed_code(row.get("EmbedCode"))
            if not url or not kind:
                results.append(
                    EmbedResult(
                        spec.embed_type,
                        OUTCOME_SKIPPED,
                        title or spec.label,
                        "No Power BI or Tableau address in its embed code. Add it in Embed Content.",
                    )
                )
                continue
            results.append(
                place_embed(
                    spec,
                    title=title,
                    url=url,
                    kind=kind,
                    description=str(row.get("TextEn") or ""),
                    aspect_ratio=ratio,
                )
            )
    return results


def original_preview(spec: FrontendEmbed) -> list[dict[str, Any]]:
    """What the original API serves for ``spec``, marked with whether Databank already has it.

    Raises :class:`OriginalApiError` when the original API cannot be read.
    """
    known = {_norm_url(item.embed_url) for item in EmbedContent.query.all()}
    out: list[dict[str, Any]] = []
    for row in sorted(fetch_original_embeds(spec.embed_type), key=_order_of):
        url, kind, _ratio = address_from_embed_code(row.get("EmbedCode"))
        out.append(
            {
                "title": str(row.get("TitleEn") or "").strip() or spec.label,
                "url": url,
                "kind_label": _KIND_LABELS.get(kind or "", ""),
                "usable": bool(url),
                "in_databank": bool(url) and _norm_url(url) in known,
            }
        )
    return out


def specs_for(embed_types: Iterable[str]) -> list[FrontendEmbed]:
    specs = []
    for embed_type in embed_types:
        spec = frontend_embed(embed_type)
        if spec is not None and spec not in specs:
            specs.append(spec)
    return specs


def summarize(results: Iterable[EmbedResult]) -> str:
    """One line for a flash message."""
    results = list(results)
    parts = []
    for outcome, verb in (
        (OUTCOME_CREATED, "created"),
        (OUTCOME_ASSIGNED, "set"),
        (OUTCOME_ALREADY, "already set"),
        (OUTCOME_SKIPPED, "skipped"),
        (OUTCOME_FAILED, "failed"),
    ):
        count = sum(1 for result in results if result.outcome == outcome)
        if count:
            parts.append(f"{count} {verb}")
    return ", ".join(parts) or "Nothing to do"
