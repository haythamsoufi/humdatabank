"""
AI Citation Parser

Extracts inline citations from agent answers and builds a structured 'sources' array
that can be included in API responses.

Inline citation format: [Doc Title, p.N] or [Doc Title]

Used by ai_agent_executor to enrich API responses with citation metadata.

Trust model (AI-3 / AI-10): the model's text is untrusted. A source is only emitted when it can
be tied to a chunk that was actually retrieved this turn, and the only URL ever produced is the
canonical ``/api/ai/documents/<id>/download`` for a retrieved ``document_id``. Model-authored
URLs (absolute, protocol-relative ``//host``, other paths) are dropped.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# Matches [Doc Title, p.N] or [Doc Title]; a following "(" means it is a markdown link, not a citation.
_INLINE_CITATION_RE = re.compile(
    r"\[([^\]]+?)(?:,\s*p\.?\s*(\d+))?\](?!\()"
)

# Matches markdown links that look like sources: [title](url)
_MD_LINK_SOURCE_RE = re.compile(
    r"\[([^\]]+?)\]\((/api/ai/documents/\d+/download[^)]*)\)"
)

_DOC_DOWNLOAD_URL_RE = re.compile(r"^/api/ai/documents/(\d+)/download(?:[?#][^\s]*)?$")


def canonical_document_url(document_id: Any) -> Optional[str]:
    """Server-built download URL for a numeric ``document_id`` (None when not numeric)."""
    try:
        if isinstance(document_id, bool):
            return None
        return f"/api/ai/documents/{int(document_id)}/download"
    except (TypeError, ValueError):
        return None


def is_safe_source_url(url: Any) -> bool:
    """True only for a canonical ``/api/ai/documents/<id>/download`` link (no query/host/scheme)."""
    return isinstance(url, str) and re.fullmatch(r"/api/ai/documents/\d+/download", url) is not None


def retrieved_document_ids(retrieved_chunks: Optional[Iterable[Dict[str, Any]]]) -> Set[str]:
    """Document ids (as strings) present in the retrieved chunks."""
    ids: Set[str] = set()
    for chunk in retrieved_chunks or []:
        if not isinstance(chunk, dict):
            continue
        doc_id = chunk.get("document_id")
        if doc_id is None or isinstance(doc_id, bool):
            continue
        try:
            ids.add(str(int(doc_id)))
        except (TypeError, ValueError):
            continue
    return ids


def sanitize_source_url(url: Any, allowed_document_ids: Optional[Iterable[Any]]) -> Optional[str]:
    """Return the canonical download URL only for a *retrieved* document, else ``None``.

    Rejects protocol-relative (``//evil``), absolute (``https://...``), backslash/control-char
    and any non ``/api/ai/documents/<id>/download`` URL; the id must be in ``allowed_document_ids``
    (derived from retrieved chunks / tool steps - never from model text).
    """
    if not isinstance(url, str):
        return None
    # Control chars / newlines in the raw value (including trailing) never pass.
    if re.search(r"[\x00-\x1f]", url):
        return None
    u = url.strip()
    if not u or u.startswith("//") or "\\" in u or re.search(r"[\x00-\x20]", u):
        return None
    m = _DOC_DOWNLOAD_URL_RE.match(u)
    if not m:
        return None
    allowed = {str(a) for a in (allowed_document_ids or [])}
    doc_id = str(int(m.group(1)))
    if doc_id not in allowed:
        return None
    return canonical_document_url(doc_id)


def extract_inline_citations(answer: str) -> List[Dict[str, Any]]:
    """
    Extract inline [Doc Title, p.N] citations from an answer string.

    Returns a list of dicts:
        [{"title": "...", "page": N or None, "citation_text": "..."}]
    Deduplicates by title.
    """
    seen_titles: set = set()
    citations: List[Dict[str, Any]] = []

    for match in _INLINE_CITATION_RE.finditer(answer or ""):
        title = match.group(1).strip()
        page_str = match.group(2)
        page = int(page_str) if page_str else None
        citation_text = match.group(0)

        if title in seen_titles:
            continue
        seen_titles.add(title)
        citations.append({
            "title": title,
            "page": page,
            "citation_text": citation_text,
        })

    return citations


def extract_markdown_source_links(answer: str) -> List[Dict[str, Any]]:
    """
    Extract markdown source links from the ## Sources section of an answer.

    Returns a list of dicts:
        [{"title": "...", "url": "...", "page": N or None}]
    NOTE: urls here are model-authored; callers must pass them through ``sanitize_source_url``.
    """
    sources: List[Dict[str, Any]] = []
    for match in _MD_LINK_SOURCE_RE.finditer(answer or ""):
        link_text = match.group(1).strip()
        url = match.group(2).strip()
        # Try to parse page number from link text: "Doc Title - page N" or "Doc Title, p. N"
        page = None
        page_match = re.search(r"(?:page|p\.)\s*(\d+)", link_text, re.IGNORECASE)
        if page_match:
            page = int(page_match.group(1))
            title = link_text[:page_match.start()].strip(" -,")
        else:
            title = link_text
        sources.append({"title": title, "url": url, "page": page})
    return sources


# --- matching citations to retrieved chunks (AI-10) ------------------------------------------

def _norm_title(title: Any) -> str:
    t = re.sub(r"\.(pdf|docx?|pptx?|xlsx?)$", "", str(title or "").strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip(" \"'“”«»").casefold()


def _chunk_pages(chunk: Dict[str, Any]) -> Set[int]:
    pages: Set[int] = set()
    for key in ("page_number", "page"):
        v = chunk.get(key)
        if isinstance(v, bool):
            continue
        try:
            if v is not None and str(v).strip():
                pages.add(int(v))
        except (TypeError, ValueError):
            pass
    try:
        lo, hi = chunk.get("page_start"), chunk.get("page_end")
        if lo is not None and hi is not None and 0 <= int(hi) - int(lo) <= 200:
            pages.update(range(int(lo), int(hi) + 1))
    except (TypeError, ValueError):
        pass
    return pages


def _titles_match(cited: str, chunk_title: str) -> bool:
    if not cited or not chunk_title:
        return False
    if cited == chunk_title:
        return True
    shorter, longer = (cited, chunk_title) if len(cited) <= len(chunk_title) else (chunk_title, cited)
    return len(shorter) >= 8 and shorter in longer


def match_citation_to_chunks(
    title: str,
    page: Optional[int],
    retrieved_chunks: Optional[Iterable[Dict[str, Any]]],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Find the retrieved chunk a citation refers to.

    Returns ``(chunk_or_None, page_ok)``. ``page_ok`` is False only when the matching document's
    chunks carry page information and none of it contains ``page``; when no page data exists the
    page cannot be disproved and is accepted.
    """
    cited = _norm_title(title)
    matches = [
        c for c in (retrieved_chunks or [])
        if isinstance(c, dict) and _titles_match(cited, _norm_title(c.get("document_title")))
    ]
    if not matches:
        return None, False
    if page is None:
        return matches[0], True
    known: Set[int] = set()
    for c in matches:
        known |= _chunk_pages(c)
    if not known:
        return matches[0], True
    if page in known:
        best = next((c for c in matches if page in _chunk_pages(c)), matches[0])
        return best, True
    return matches[0], False


def _looks_like_document_citation(cit: Dict[str, Any]) -> bool:
    """Cheap filter so ``[1]``, ``[Note]``, ``[x]`` are not treated as document citations."""
    title = str(cit.get("title") or "")
    if cit.get("page") is not None:
        return True
    if re.fullmatch(r"[\d\s.,;:/-]*", title):
        return False
    return len(title) >= 12 and " " in title.strip()


def split_inline_citations(
    answer: str,
    retrieved_chunks: Optional[Iterable[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split inline citations into ``(matched, unmatched)`` against the retrieved chunks.

    ``matched`` items gain ``chunk`` and ``page_ok``; ``unmatched`` items are document-looking
    citations that point at nothing retrieved this turn.
    """
    chunks = [c for c in (retrieved_chunks or []) if isinstance(c, dict)]
    matched: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, Any]] = []
    for cit in extract_inline_citations(answer):
        if not _looks_like_document_citation(cit):
            continue
        chunk, page_ok = match_citation_to_chunks(cit["title"], cit.get("page"), chunks)
        if chunk is None:
            unmatched.append(cit)
        else:
            matched.append({**cit, "chunk": chunk, "page_ok": page_ok})
    return matched, unmatched


def strip_unmatched_citations(answer: str, unmatched: Iterable[Dict[str, Any]]) -> str:
    """Remove the bracketed text of citations that do not map to any retrieved chunk."""
    out = answer
    for cit in unmatched or []:
        text = cit.get("citation_text")
        if text:
            out = out.replace(text, "")
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]+([.,;:])", r"\1", out)) if out != answer else answer


def build_sources_array(
    answer: str,
    retrieved_chunks: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Build a structured sources array from inline citations and/or retrieved chunks.

    Priority:
    1. Inline [Doc Title, p.N] citations that match a retrieved chunk (unmatched ones are dropped;
       a page the chunk data contradicts is dropped, the document is kept)
    2. Markdown source links whose document id was actually retrieved
    3. Top retrieved_chunks as fallback (if no citations found)

    Every ``url`` is built server-side from a retrieved ``document_id``.
    Returns a list of source dicts suitable for API response.
    """
    chunks = [c for c in (retrieved_chunks or []) if isinstance(c, dict)]
    allowed_ids = retrieved_document_ids(chunks)
    matched, _unmatched = split_inline_citations(answer, chunks)
    md_links = extract_markdown_source_links(answer)

    sources: List[Dict[str, Any]] = []
    seen: set = set()

    for cit in matched:
        chunk = cit["chunk"]
        title = str(chunk.get("document_title") or cit["title"]).strip()
        page = cit.get("page") if cit.get("page_ok") else None
        key = (title.lower(), page)
        if key in seen:
            continue
        seen.add(key)

        doc_id = chunk.get("document_id")
        url = canonical_document_url(doc_id) if doc_id is not None else None

        sources.append({
            "type": "document",
            "title": title,
            "page": page,
            "document_id": doc_id,
            "url": url,
            "document_language": chunk.get("document_language"),
            "document_date": chunk.get("document_date"),
        })

    for lnk in md_links:
        safe_url = sanitize_source_url(lnk["url"], allowed_ids)
        if not safe_url:
            continue  # model-authored link to something not retrieved this turn
        doc_id = int(_DOC_DOWNLOAD_URL_RE.match(safe_url).group(1))
        doc_chunk = next(
            (c for c in chunks if str(c.get("document_id")) == str(doc_id)), None
        ) or {}
        title = str(doc_chunk.get("document_title") or lnk["title"]).strip()
        page = lnk.get("page")
        key = (title.lower(), page)
        if key in seen:
            continue
        seen.add(key)
        sources.append({
            "type": "document",
            "title": title,
            "page": page,
            "url": safe_url,
            "document_id": doc_id,
            "document_language": doc_chunk.get("document_language"),
            "document_date": doc_chunk.get("document_date"),
        })

    # Fallback: include top retrieved chunks as unnamed sources.
    # Skip when the model already emitted a ## Sources block so a dropped
    # model-authored URL is not replaced by a title-matched retrieved link.
    if not sources and chunks and not re.search(r"^##\s+Sources\b", answer or "", re.I | re.M):
        for chunk in chunks[:5]:
            doc_id = chunk.get("document_id")
            title = chunk.get("document_title") or f"Document {doc_id}"
            page = chunk.get("page_number")
            key = (title.lower(), page)
            if key in seen:
                continue
            seen.add(key)
            sources.append({
                "type": "document",
                "title": title,
                "page": page,
                "document_id": doc_id,
                "url": canonical_document_url(doc_id) if doc_id else None,
                "document_language": chunk.get("document_language"),
                "document_date": chunk.get("document_date"),
            })

    return sources
