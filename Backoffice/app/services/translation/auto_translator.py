"""
Automatic Translation Utility

This module provides automatic translation functionality for the platform.
It supports multiple translation services and can be used in translation modals and other places.

Hosted IFRC/Google engines are the default for core languages (English, French, Spanish,
Arabic, Chinese, Russian, Hindi). The self-hosted NLLB sidecar (see NLLBTranslationService
and services/nllb-sidecar/README.md) can translate any mapped language when selected.
"""

import os
import json
import logging
import requests
import re
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from requests.adapters import HTTPAdapter
from typing import Dict, List, Optional, Union, Tuple
from flask import current_app
import time

# IFRC and Libre have no true multi-text endpoint; fan out single-text calls.
# Keep this modest so Azure 429s stay rare.
_ENGINE_BATCH_WORKERS = 6

# Transient upstream HTTP. Retry these; exhausted attempts are warnings
# because AutoTranslator already falls back to another engine.
_TRANSIENT_HTTP = frozenset({429, 500, 502, 503, 504})
_TRANSIENT_RETRY_ATTEMPTS = 3


def _preview_for_log(text: str, limit: int = 50) -> str:
    t = (text or "").replace("\n", " ").strip()
    return t if len(t) <= limit else t[:limit] + "..."


def _post_with_transient_retry(session, url, *, timeout: float, preview: str = "", **kwargs):
    """POST with the shared 429/5xx backoff used by IFRC, Google, and Libre."""
    response = None
    for attempt in range(_TRANSIENT_RETRY_ATTEMPTS):
        response = session.post(url, timeout=timeout, **kwargs)
        if response.status_code not in _TRANSIENT_HTTP or attempt == _TRANSIENT_RETRY_ATTEMPTS - 1:
            break
        logger.debug(
            "Transient %s for '%s', retrying (attempt %s/%s)",
            response.status_code,
            preview or url,
            attempt + 1,
            _TRANSIENT_RETRY_ATTEMPTS,
        )
        time.sleep(0.6 * (attempt + 1))
    return response


def _translate_texts_parallel(translate_one, texts: List[str], target_language: str, source_language: str) -> List[Optional[str]]:
    if not texts:
        return []
    if len(texts) == 1:
        return [translate_one(texts[0], target_language, source_language)]
    results: List[Optional[str]] = [None] * len(texts)
    workers = max(1, min(_ENGINE_BATCH_WORKERS, len(texts)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(translate_one, text, target_language, source_language): i
            for i, text in enumerate(texts)
        }
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = fut.result()
            except Exception as e:
                logger.debug("parallel engine batch item failed: %s", e)
                results[i] = None
    return results

logger = logging.getLogger(__name__)

# Language mapping for different translation services
from config import Config

# Reverse mapping for display purposes
LANGUAGE_DISPLAY_NAMES = Config.LANGUAGE_DISPLAY_NAMES

# Azure Translator text API codes used by the IFRC wrapper. Romansh (rm) is not listed.
# https://learn.microsoft.com/en-us/azure/ai-services/translator/language-support
IFRC_AZURE_LANGS = frozenset({
    "af", "am", "ar", "as", "az", "ba", "bg", "bn", "bo", "bs", "ca", "cs", "cy", "da",
    "de", "dsb", "dv", "el", "en", "es", "et", "eu", "fa", "fi", "fil", "fj", "fo", "fr",
    "ga", "gl", "gom", "gu", "ha", "he", "hi", "hne", "hr", "hsb", "ht", "hu", "hy", "id",
    "ig", "ikt", "is", "it", "iu", "ja", "ka", "kk", "km", "kmr", "kn", "ko", "ks", "ku",
    "ky", "ln", "lo", "lt", "lug", "lv", "lzh", "mai", "mg", "mi", "mk", "ml", "mni", "mr",
    "ms", "mt", "mww", "my", "nb", "ne", "nl", "nso", "nya", "or", "otq", "pa", "pl", "prs",
    "ps", "pt", "ro", "ru", "run", "rw", "sd", "si", "sk", "sl", "sm", "sn", "so", "sq",
    "st", "sv", "sw", "ta", "te", "th", "ti", "tk", "tn", "to", "tr", "tt", "ty", "ug",
    "uk", "ur", "uz", "vi", "xh", "yo", "yua", "yue", "zh", "zu",
})

# Vendored copy of services/nllb-sidecar/iso1_to_flores200.json. A unit test
# fails if the two files diverge. Luba-Katanga (lu) is intentionally absent.
def _load_nllb_iso1_langs() -> frozenset:
    path = Path(__file__).resolve().parents[3] / "config" / "nllb_iso1_to_flores200.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    languages = payload.get("languages") or payload
    return frozenset(str(key) for key in languages)


NLLB_ISO1_LANGS = _load_nllb_iso1_langs()

# Script/region tags forwarded to the sidecar instead of the plain-code default.
_NLLB_TAG_ALIASES = {
    "zh_hant": "zh_Hant",
    "zh_tw": "zh_TW",
    "zh_hk": "zh_HK",
    "zh_hans": "zh_Hans",
    "zh_cn": "zh_CN",
    "sr_latn": "sr_Latn",
    "sr_cyrl": "sr_Cyrl",
    "ku_latn": "ku_Latn",
    "kmr": "kmr",
    "ku_arab": "ku_Arab",
    "ckb": "ckb",
}

_UNSUPPORTED_PAIR_LOGGED: set[tuple[str, str]] = set()


def nllb_sidecar_configured() -> bool:
    """True only when this process was pointed at a sidecar URL."""
    return bool((os.getenv("NLLB_SIDECAR_URL") or "").strip())


def _nllb_language_tag(lang: Optional[Union[str, object]], *, default: str = "en") -> str:
    """Keep script/region hints the sidecar uses to pick a FLORES variant."""
    raw = str(lang or "").strip().replace("-", "_")
    if not raw:
        return default
    alias = _NLLB_TAG_ALIASES.get(raw.lower())
    if alias:
        return alias
    base = _normalize_language_code(raw.split("_", 1)[0], default=default)
    if "_" in raw and base:
        return f"{base}_{raw.split('_', 1)[1]}"
    return base


def _nllb_supports_tag(tag: str) -> bool:
    lowered = (tag or "").strip().lower()
    if not lowered:
        return False
    if lowered in _NLLB_TAG_ALIASES:
        return True
    return lowered.split("_", 1)[0] in NLLB_ISO1_LANGS


def language_has_machine_translation(target_language: str, source_language: str = "en") -> bool:
    """True when at least one configured engine can translate this pair without a guaranteed 400."""
    target = _normalize_language_code(target_language, default="")
    source = _normalize_language_code(source_language, default="en")
    if not target or not source or target == source:
        return False
    if source in IFRC_AZURE_LANGS and target in IFRC_AZURE_LANGS:
        return True
    return (
        nllb_sidecar_configured()
        and _nllb_supports_tag(_nllb_language_tag(source_language, default=""))
        and _nllb_supports_tag(_nllb_language_tag(target_language, default=""))
    )


def resolve_requested_service(
    service_name: Optional[str],
    available: List[str],
    status: Optional[Dict[str, bool]],
    *,
    status_verified: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve an explicit engine choice.

    Returns ``(service_to_use, error)``. A configured engine whose health
    check has actually failed is rejected so the request is not silently
    served by another engine. An unknown name falls back (``None``). An
    unverified status does not reject.
    """
    requested = (service_name or "").strip() or None
    if not requested:
        return None, None
    if requested not in (available or []):
        return None, None
    if status_verified and (status or {}).get(requested) is False:
        return requested, (
            f"Translation service '{requested}' is unavailable. "
            "No other engine was used."
        )
    return requested, None


def _service_supports_language(
    service_name: str, target_language: str, source_language: str = "en"
) -> bool:
    code = _normalize_language_code(target_language, default="")
    source = _normalize_language_code(source_language, default="en")
    if not code or not source:
        return False
    name = (service_name or "").strip().lower()
    if name == "ifrc":
        return code in IFRC_AZURE_LANGS and source in IFRC_AZURE_LANGS
    if name == "nllb":
        return (
            _nllb_supports_tag(_nllb_language_tag(source_language, default=""))
            and _nllb_supports_tag(_nllb_language_tag(target_language, default=""))
        )
    return True


def _log_unsupported_pair(source: str, target: str) -> None:
    key = (source, target)
    if key in _UNSUPPORTED_PAIR_LOGGED:
        return
    _UNSUPPORTED_PAIR_LOGGED.add(key)
    logger.info("No translation engine supports %s->%s; keeping source text", source, target)


def _normalize_language_code(lang: Optional[Union[str, object]], *, default: str = "en") -> str:
    """
    Normalize a language identifier into a base ISO-ish language code.

    Accepts:
    - ISO codes: 'es', 'ar', 'fr', 'zh'
    - Locale variants: 'es_ES', 'ar-SA'
    - Display/model keys: 'Spanish', 'spanish', 'arabic'

    Always returns a lowercase 2-3 letter code when possible; otherwise returns `default`.
    """
    if lang is None:
        return default

    s = str(lang).strip()
    if not s:
        return default

    s_norm = s.replace("-", "_").strip().lower()
    base = s_norm.split("_", 1)[0].strip().lower()
    if not base:
        return default

    # Direct ISO-ish code
    if re.match(r"^[a-z]{2,3}$", base):
        return base

    # Build a small alias map from config so callers can pass "spanish"/"arabic"/"Spanish".
    # (We keep this local and cheap; Config mappings are static.)
    aliases: Dict[str, str] = {}
    try:
        for code, name in (getattr(Config, "LANGUAGE_DISPLAY_NAMES", {}) or {}).items():
            if code and name:
                aliases[str(name).strip().lower()] = str(code).strip().lower()
        for code, key in (getattr(Config, "LOCALE_TO_TRANSLATION_KEY", {}) or {}).items():
            if code and key:
                aliases[str(key).strip().lower()] = str(code).strip().lower()
        for code, key in (getattr(Config, "LANGUAGE_MODEL_KEY", {}) or {}).items():
            if code and key:
                aliases[str(key).strip().lower()] = str(code).strip().lower()
    except Exception as e:
        logger.debug("_normalize_language_code: alias map failed: %s", e)
        aliases = {}

    resolved = aliases.get(base) or aliases.get(s_norm)
    if resolved and re.match(r"^[a-z]{2,3}$", resolved):
        return resolved

    return default


def _iter_email_template_translatable_string_nodes(soup) -> list:
    """
    In-order NavigableString nodes that may contain user-visible (translatable) text.

    Skips ``<style>`` / ``<script>`` (CSS/JS must not be sent to machine translation) and
    comments / CDATA, which would otherwise be mangled or produce garbage translations.
    """
    if soup is None:
        return []
    try:
        from bs4 import CData, Comment, NavigableString, Tag
    except ImportError:  # pragma: no cover
        return []

    out: list = []
    for node in soup.find_all(string=True, recursive=True):
        if not isinstance(node, NavigableString) or not node.parent:
            continue
        if isinstance(node, (Comment, CData)):
            continue
        parent = node.parent
        # Do not translate strings that hang directly off the document root (e.g. doctype
        # fragments) — those are not user-visible and can mangle the serialized output.
        if not isinstance(parent, Tag):
            continue
        pname = (getattr(parent, "name", None) or "").strip()
        if pname in ("[document]",):
            continue
        plower = pname.lower()
        if plower in ("style", "script"):
            continue
        out.append(node)
    return out


def _is_meaningful_after_protection(protected_text: str, token_map: Dict[str, str]) -> bool:
    """
    Return True if there's meaningful text left after placeholder protection.

    This avoids calling external services on strings that are only placeholders/punctuation.
    """
    if not protected_text:
        return False

    probe = protected_text
    for token in (token_map or {}).keys():
        probe = probe.replace(token, "")
    probe = probe.strip()
    if not probe:
        return False
    if all(c in ".,:;!?()[]{}" for c in probe):
        return False
    # Numeric/symbol-only strings (e.g. "<5", "50+", "2024-2025") are language-neutral.
    # Treat them as non-meaningful for translation and keep source text as-is.
    if not any(ch.isalpha() for ch in probe):
        return False
    return True


def _is_likely_untranslated_output(
    *,
    translated_text: str,
    protected_text: str,
    token_map: Dict[str, str],
    source_code: str,
    target_code: str,
) -> bool:
    """
    Heuristic: detect when a service "translated" but returned the same English sentence.

    This is common with some LibreTranslate deployments and results in bogus ES/AR
    translations being saved (identical to English).

    We keep this conservative to avoid blocking legitimate unchanged outputs like:
    - acronyms (IFRC, GPS)
    - proper nouns (person/organization names)
    - very short strings ("OK", "SMS")
    """
    if not translated_text or not protected_text:
        return False
    if source_code == target_code:
        return False

    # Only consider "unchanged" (after protection) as suspicious.
    if translated_text != protected_text:
        return False

    # Remove protected placeholder tokens before analyzing the actual text.
    probe = protected_text
    for token in (token_map or {}).keys():
        probe = probe.replace(token, "")
    probe = re.sub(r"\s+", " ", probe).strip()

    if not probe:
        return False

    # Short strings are often legitimately unchanged.
    if len(probe) < 18:
        return False

    # If the text contains acronym-like ALLCAPS tokens, it's often acceptable for ES/AR
    # to keep it unchanged (or partially unchanged) rather than forcing a failure.
    # Example: "HNS and IFRC Secretariat" may legitimately keep "HNS" and "IFRC".
    acronyms = re.findall(r"\b[A-Z]{2,}\b", probe)
    if len(acronyms) >= 2:
        return False

    # Unchanged multi-word prose is a failed translation, in any script. An engine
    # that was told the source was English used to echo Russian (or French) and
    # that echo was cached as the translation.
    words = re.findall(r"[^\W\d_]{2,}", probe, flags=re.UNICODE)
    if len(words) >= 4:
        return True

    return False


# Short IFRC labels use acronyms that NLLB often misreads. Expanding them
# before that engine sees the text keeps the label in domain. Other engines
# keep the original wording, which they already translate with the acronym.
_NLLB_ACRONYM_EXPANSIONS = {
    "EA": "Emergency Appeal",
    "EAs": "Emergency Appeals",
}
_NLLB_SHORT_LABEL_MAX = 80


def _short_label_anchors(text: str) -> List[str]:
    """Acronyms and numbers that a faithful short-label translation usually keeps."""
    raw = text or ""
    anchors = re.findall(r"\b[A-Z]{2,}\b", raw)
    anchors.extend(re.findall(r"\d+(?:[.,]\d+)?", raw))
    return anchors


def _is_unrelated_short_label_translation(source: str, translated: str) -> bool:
    """True when a short acronym label came back as a long unrelated sentence.

    NLLB can invent fluent text for labels such as ``EA rolling-over (manual)``.
    A translation that drops every source acronym and number, and is much longer
    than the label, is discarded instead of saved.
    """
    src = (source or "").strip()
    hyp = (translated or "").strip()
    if not src or not hyp or src == hyp:
        return False
    anchors = _short_label_anchors(src)
    if not anchors:
        return False
    if any(anchor in hyp for anchor in anchors):
        return False
    if len(hyp) >= max(48, int(len(src) * 2.5)):
        return True
    return len(src) <= 60 and hyp[-1:] in ".:;" and len(hyp) >= len(src) * 2


def _nllb_source_for_short_label(text: str) -> str:
    """Give NLLB a clearer short label without changing the catalog msgid."""
    raw = text or ""
    if len(raw) > _NLLB_SHORT_LABEL_MAX:
        return raw
    expanded = raw
    for acronym, phrase in sorted(_NLLB_ACRONYM_EXPANSIONS.items(), key=lambda item: -len(item[0])):
        expanded = re.sub(rf"\b{re.escape(acronym)}\b", phrase, expanded)
    return re.sub(r"(?<=\w)-(?=\w)", " ", expanded)


def _debug_translation_enabled() -> bool:
    """
    Enable verbose translation debug logs.

    Set env var AUTO_TRANSLATE_DEBUG=true (only true/false accepted).
    """
    try:
        return str(os.getenv("AUTO_TRANSLATE_DEBUG") or "").strip().lower() == "true"
    except Exception as e:
        logger.debug("AUTO_TRANSLATE_DEBUG env check failed: %s", e)
        return False

# Hard budget for availability probes. Status checks must never issue real
# translation calls (10-30s timeouts, retries): concurrent inline probes via
# /admin/api/translation_services pinned Gunicorn worker threads for 15-339s
# in prod (2026-07-16 gateway-504 incident).
STATUS_PROBE_TIMEOUT_SECONDS = 3.0

# Opaque placeholder tokens sent to machine-translation APIs.  Must not contain
# dictionary words (e.g. "IFRC", "PLACEHOLDER", "JINJA") that MT services split
# or translate — see auto-translate leakage in .po msgstr entries.
_MT_VAR_TOKEN_PREFIX = "QZXNTK"
_MT_JINJA_TOKEN_PREFIX = "QZXJNK"

# Python ``str.format`` brace fields (``python-brace-format`` catalog strings), e.g.
# ``{admin_users}``, ``{0}``, ``{obj.attr}``, ``{obj[key]}``, ``{value!r}``, ``{count:,}``.
# A single ``{`` must be followed by an identifier char or digit, so Jinja ``{{ ... }}``
# and ``{% ... %}`` (doubled / ``%`` braces) are never matched. Bounded quantifiers and a
# format spec that forbids nested braces keep this linear and prevent eating prose.
_BRACE_FORMAT_FIELD = re.compile(
    r"\{"
    r"[A-Za-z0-9_]+"                               # field name (identifier or positional index)
    r"(?:\.[A-Za-z_][A-Za-z0-9_]*|\[[^\]{}]{0,100}\])*"  # .attr / [index] access chains
    r"(?:![rsa])?"                                 # conversion
    r"(?::[^{}]{0,100})?"                           # format spec (no nested braces)
    r"\}"
)


def _make_mt_protection_token(prefix: str, counter: int) -> str:
    """Build an alphanumeric-only token (no digits) for MT placeholder protection."""
    n = counter
    letters: list[str] = []
    while True:
        letters.append(chr(ord("A") + (n % 26)))
        n = (n // 26) - 1
        if n < 0:
            break
    suffix = "".join(reversed(letters))
    return f"{prefix}{suffix}"


class TranslationService:
    """Base class for translation services"""

    # Every real translate_text()/translate_batch() call from a given service
    # instance targets the same host, so pool persistent connections instead
    # of paying for a fresh TCP+TLS handshake on every call. Sized against
    # _ENGINE_BATCH_WORKERS so the fan-out in _translate_texts_parallel never
    # blocks waiting for a free connection in the pool.
    _SESSION_POOL_SIZE = max(10, _ENGINE_BATCH_WORKERS * 2)

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key
        self.service_name = "base"
        self.session = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=self._SESSION_POOL_SIZE,
            pool_maxsize=self._SESSION_POOL_SIZE,
        )
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    def translate_text(self, text: str, target_language: str, source_language: str = 'en') -> Optional[str]:
        """Translate text to target language"""
        raise NotImplementedError

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en') -> List[Optional[str]]:
        """Translate multiple texts to target language"""
        raise NotImplementedError

    def check_health(self) -> bool:
        """Cheap availability probe, bounded by STATUS_PROBE_TIMEOUT_SECONDS.

        Subclasses override with a minimal HTTP call (never a full translation
        with production timeouts/retries).
        """
        return True

class GoogleTranslateService(TranslationService):
    """Google Translate API service"""

    def __init__(self, api_key: Optional[str] = None):
        super().__init__(api_key)
        self.service_name = "google"
        self.base_url = "https://translation.googleapis.com/language/translate/v2"

    def translate_text(self, text: str, target_language: str, source_language: str = 'en') -> Optional[str]:
        """Translate text using Google Translate API"""
        if not self.api_key:
            logger.warning("Google Translate API key not configured")
            return None

        try:
            params = {
                'key': self.api_key,
                'q': text,
                'target': target_language,
                'source': source_language
            }

            preview = _preview_for_log(text)
            response = _post_with_transient_retry(
                self.session, self.base_url, timeout=10, preview=preview, params=params
            )
            if response.status_code in _TRANSIENT_HTTP:
                logger.warning(
                    "Google Translate API transient error for '%s' after retries: "
                    "Status %s. Response: %s",
                    preview,
                    response.status_code,
                    (response.text or "")[:200],
                )
                return None
            response.raise_for_status()

            data = response.json()
            if 'data' in data and 'translations' in data['data']:
                return data['data']['translations'][0]['translatedText']

        except Exception as e:
            logger.warning("Google Translate API error for '%s': %s", _preview_for_log(text), e)

        return None

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en') -> List[Optional[str]]:
        """Translate multiple texts using Google Translate API"""
        if not self.api_key:
            logger.warning("Google Translate API key not configured")
            return [None] * len(texts)

        try:
            params = {
                'key': self.api_key,
                'target': target_language,
                'source': source_language
            }

            # Google Translate API supports multiple texts in one request
            for i, text in enumerate(texts):
                params[f'q[{i}]'] = text

            preview = _preview_for_log(texts[0] if texts else "")
            response = _post_with_transient_retry(
                self.session, self.base_url, timeout=10, preview=preview, params=params
            )
            if response.status_code in _TRANSIENT_HTTP:
                logger.warning(
                    "Google Translate API batch transient error after retries: "
                    "Status %s. Response: %s",
                    response.status_code,
                    (response.text or "")[:200],
                )
                return [None] * len(texts)
            response.raise_for_status()

            data = response.json()
            if 'data' in data and 'translations' in data['data']:
                return [translation['translatedText'] for translation in data['data']['translations']]

        except Exception as e:
            logger.warning("Google Translate API batch error: %s", e)

        return [None] * len(texts)

    def check_health(self) -> bool:
        """Probe the (free) languages endpoint instead of running a translation."""
        if not self.api_key:
            return False
        response = requests.get(
            f"{self.base_url}/languages",
            params={'key': self.api_key, 'target': 'en'},
            timeout=STATUS_PROBE_TIMEOUT_SECONDS,
        )
        # 429 = reachable but rate-limited: the service itself is up.
        return response.status_code in (200, 429)


class LibreTranslateService(TranslationService):
    """LibreTranslate service (free, self-hosted option)"""

    # After a connection failure, stop retrying the host for this many seconds.
    _CIRCUIT_OPEN_COOLDOWN_SECONDS: int = 300  # 5 minutes

    def __init__(self, api_key: Optional[str] = None, base_url: str = "https://libretranslate.com"):
        super().__init__(api_key)
        self.service_name = "libre"
        self.base_url = base_url.rstrip('/')
        self.session.max_redirects = 0
        # Cache supported languages to avoid calling /languages repeatedly during bulk operations.
        self._supported_languages: Optional[set[str]] = None
        self._supported_languages_fetched_at: float = 0.0
        self._supported_languages_ttl_seconds: float = 60 * 60  # 1 hour
        # Circuit breaker: timestamp until which all calls short-circuit to None.
        self._circuit_open_until: float = 0.0

    def _is_circuit_open(self) -> bool:
        """Return True if the host was recently unreachable and we should not retry."""
        return time.time() < self._circuit_open_until

    def _trip_circuit(self) -> None:
        """Mark the host as unreachable for the cooldown period."""
        self._circuit_open_until = time.time() + self._CIRCUIT_OPEN_COOLDOWN_SECONDS
        logger.debug(
            "LibreTranslate circuit open for %ds (host unreachable at %s)",
            self._CIRCUIT_OPEN_COOLDOWN_SECONDS,
            self.base_url,
        )

    def _is_localhost(self) -> bool:
        """True when base_url must not be contacted: loopback, or rejected by the outbound URL policy.

        Private / link-local / metadata targets are refused unless listed in
        ``LIBRE_TRANSLATE_ALLOWED_NETWORKS`` (comma-separated CIDRs / IPs). Plain ``http`` is only
        accepted in explicit local dev.
        """
        cached = getattr(self, "_endpoint_verdict", None)
        now = time.time()
        if cached is not None and now - cached[0] < 300:
            return cached[1]
        verdict = self._compute_endpoint_blocked()
        self._endpoint_verdict = (now, verdict)
        return verdict

    def _compute_endpoint_blocked(self) -> bool:
        try:
            host = urllib.parse.urlparse(self.base_url).hostname or ""
            if host in ("localhost", "127.0.0.1", "::1"):
                return True
            from app.utils.http.outbound_url import (
                is_local_dev_environment,
                parse_network_allowlist,
                validate_outbound_url,
            )

            result = validate_outbound_url(
                self.base_url,
                allow_http=is_local_dev_environment(),
                allowed_networks=parse_network_allowlist(os.getenv("LIBRE_TRANSLATE_ALLOWED_NETWORKS")),
            )
            if not result.ok:
                logger.warning("LibreTranslate base URL rejected by outbound policy: %s", result.reason)
            return not result.ok
        except Exception:
            return True

    def _get_supported_languages(self) -> Optional[set[str]]:
        """
        Best-effort fetch of supported languages from LibreTranslate (/languages).

        Returns:
        - set({...}) of language codes when available
        - None if unknown/unavailable (we then assume "maybe supported" and try anyway)
        """
        # Don't probe localhost — it's a dev/Docker setup that may not be running.
        if self._is_localhost():
            return None

        now = time.time()
        if (
            self._supported_languages is not None
            and self._supported_languages_fetched_at
            and (now - self._supported_languages_fetched_at) < self._supported_languages_ttl_seconds
        ):
            return self._supported_languages

        try:
            resp = self.session.get(f"{self.base_url}/languages", timeout=2)
            resp.raise_for_status()
            data = resp.json()
            # Common response: [{"code":"en","name":"English"}, ...]
            codes: set[str] = set()
            if isinstance(data, list):
                for row in data:
                    if isinstance(row, dict):
                        code = str(row.get("code") or "").strip().lower()
                        code = code.replace("-", "_").split("_", 1)[0]
                        if re.match(r"^[a-z]{2,3}$", code):
                            codes.add(code)
            self._supported_languages = codes or None
            self._supported_languages_fetched_at = now
            return self._supported_languages
        except requests.exceptions.ConnectionError as e:
            logger.debug("LibreTranslate supported languages probe failed (connection refused): %s", e)
            self._supported_languages = None
            self._supported_languages_fetched_at = now
            self._trip_circuit()
            return None
        except Exception as e:
            logger.debug("LibreTranslate supported languages probe failed: %s", e)
            self._supported_languages = None
            self._supported_languages_fetched_at = now
            return None

    def _supports_language(self, code: str) -> bool:
        codes = self._get_supported_languages()
        if not codes:
            return True  # Unknown => optimistic
        return code in codes

    def translate_text(self, text: str, target_language: str, source_language: str = 'en') -> Optional[str]:
        """Translate text using LibreTranslate"""
        # Skip localhost entirely — a locally-running LibreTranslate instance will use the
        # circuit breaker after the first failure; short-circuiting here avoids the initial probe.
        if self._is_localhost():
            return None

        # Circuit breaker: don't retry a host that just refused connections.
        if self._is_circuit_open():
            return None

        # Normalize language codes
        source_norm = _normalize_language_code(source_language, default="en")
        target_norm = _normalize_language_code(target_language, default="en")

        # If source and target are the same, return None (no translation needed)
        if source_norm == target_norm:
            logger.debug(f"LibreTranslate: Source and target languages are the same ({source_norm}), skipping translation")
            return None

        # If the server publishes supported languages, log when it doesn't list what we need.
        # Do NOT hard-skip here: some deployments have incomplete /languages responses.
        try:
            codes = self._get_supported_languages()
            if codes and (source_norm not in codes or target_norm not in codes):
                logger.info(
                    f"LibreTranslate /languages does not list {source_norm}->{target_norm} "
                    f"(listed={sorted(list(codes))[:30]}...); attempting anyway."
                )
        except Exception as e:
            logger.debug("LibreTranslate: _get_supported_languages check failed: %s", e)

        try:
            def _call_translate(source_code: str, q: str) -> Optional[str]:
                payload = {
                    'q': q,
                    'source': source_code,
                    'target': target_norm,
                    'format': 'text'
                }
                if self.api_key:
                    payload['api_key'] = self.api_key

                # Retry transient failures (rate-limits / upstream flakiness) to reduce "random" misses in bulk runs.
                preview = _preview_for_log(q)
                response = _post_with_transient_retry(
                    self.session,
                    f"{self.base_url}/translate",
                    timeout=15,
                    preview=preview,
                    json=payload,
                )
                if response.status_code in _TRANSIENT_HTTP:
                    logger.warning(
                        "LibreTranslate transient failure after retries (%s->%s): %s",
                        source_code,
                        target_norm,
                        (response.text or "")[:200],
                    )
                    return None
                response.raise_for_status()

                data = response.json()
                return data.get('translatedText')

            # First attempt: explicit source language (typical and fastest when correct).
            translated_text = _call_translate(source_norm, text)

            # Some Libre deployments behave better with language auto-detection.
            # If we got unchanged output (or empty), try once more with source="auto".
            if (not translated_text) or (translated_text == text and source_norm != target_norm):
                translated_text2 = _call_translate("auto", text)
                if translated_text2:
                    translated_text = translated_text2

            # Some deployments treat Title Case words as proper nouns and keep them unchanged.
            # If we still got unchanged output, try a lowercase "nudge" once (best-effort).
            if translated_text == text and source_norm != target_norm:
                lowered = str(text).lower()
                if lowered and lowered != text:
                    translated_text3 = _call_translate("auto", lowered)
                    # Only accept if it's not just echoing the lowered input.
                    if translated_text3 and translated_text3 != lowered:
                        translated_text = translated_text3

            return translated_text

        except requests.exceptions.ConnectionError:
            # Host is unreachable — open the circuit breaker to avoid per-string timeouts.
            self._trip_circuit()
            logger.debug(f"LibreTranslate connection error for '{text[:50]}...' — circuit open for {self._CIRCUIT_OPEN_COOLDOWN_SECONDS}s")
            return None
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                # Service endpoint doesn't exist, don't log repeatedly
                logger.debug(f"LibreTranslate endpoint not found (404)")
                return None
            logger.warning(f"LibreTranslate HTTP error {e.response.status_code} for '{text[:50]}...': {e.response.text[:200]}")
            return None
        except Exception as e:
            # Log the exception for debugging but don't spam logs
            logger.debug(f"LibreTranslate error for '{text[:50]}...': {e}")
            return None

    def check_health(self) -> bool:
        """Probe /languages instead of running a translation (which retries 3x15s)."""
        if self._is_localhost() or self._is_circuit_open():
            return False
        try:
            response = requests.get(
                f"{self.base_url}/languages",
                timeout=STATUS_PROBE_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.exceptions.ConnectionError:
            self._trip_circuit()
            return False
        return response.status_code in (200, 429)

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en') -> List[Optional[str]]:
        """Translate multiple texts using LibreTranslate (parallel single-text calls)."""
        return _translate_texts_parallel(self.translate_text, texts, target_language, source_language)


class IFRCTranslationService(TranslationService):
    """IFRC Translation API service"""

    def __init__(self, api_key: Optional[str] = None, base_url: str = "https://ifrc-translationapi-staging.azurewebsites.net"):
        super().__init__(api_key)
        self.service_name = "ifrc"
        self.base_url = base_url.rstrip('/')
        self.api_endpoint = f"{self.base_url}/api/translate"

        if not self.api_key:
            raise ValueError("IFRCTranslationService requires a valid API key")

        self.headers = {
            'x-api-key': self.api_key,
            'Content-Type': 'application/json'
        }

    def translate_text(self, text: str, target_language: str, source_language: str = 'en') -> Optional[str]:
        """Translate text using IFRC Translation API"""
        if not text or not text.strip():
            return None
        if not _service_supports_language("ifrc", target_language, source_language):
            return None

        try:
            payload = {
                "Text": text,
                "From": source_language,
                "To": target_language
            }

            # Retry transient failures (rate limit / upstream flakiness) with the same
            # backoff schedule as LibreTranslateService, instead of dropping the fragment
            # on the first 429 -- _ENGINE_BATCH_WORKERS is kept conservative specifically
            # because this endpoint previously had no retry at all.
            preview = _preview_for_log(text)
            response = _post_with_transient_retry(
                self.session,
                self.api_endpoint,
                timeout=30,
                preview=preview,
                headers=self.headers,
                data=json.dumps(payload),
            )

            if response.status_code == 200:
                # Check if response is JSON before parsing
                content_type = response.headers.get('Content-Type', '').lower()
                if 'application/json' not in content_type:
                    logger.warning(
                        "IFRC API returned non-JSON response for '%s': Content-Type: %s, "
                        "Response preview: %s",
                        preview,
                        content_type,
                        response.text[:200],
                    )
                    return None

                try:
                    response_data = response.json()
                except json.JSONDecodeError as e:
                    logger.warning(
                        "IFRC API JSON decode error for '%s': %s. Response preview: %s",
                        preview,
                        e,
                        response.text[:200],
                    )
                    return None

                # IFRC API returns a list with translation data
                if isinstance(response_data, list) and len(response_data) > 0:
                    translation_data = response_data[0]
                    if 'translations' in translation_data and len(translation_data['translations']) > 0:
                        translated_text = translation_data['translations'][0]['text']
                        logger.debug(f"IFRC Translation: '{text}' -> '{translated_text}' ({source_language}->{target_language})")
                        return translated_text
                    else:
                        logger.warning("IFRC API: No translation found in response for '%s'", preview)
                else:
                    logger.warning("IFRC API: Unexpected response format for '%s': %s", preview, response_data)
            elif response.status_code in _TRANSIENT_HTTP:
                # Exhausted the retries above. Upstream-only: we already fall
                # back to another engine, so this is a warning not an app error.
                logger.warning(
                    "IFRC API transient error for '%s' after retries: Status %s. Response: %s",
                    preview,
                    response.status_code,
                    response.text[:200],
                )
                return None
            else:
                # Check if error response is HTML
                content_type = response.headers.get('Content-Type', '').lower()
                if 'text/html' in content_type:
                    logger.warning(
                        "IFRC API returned HTML error page for '%s': Status %s. "
                        "This usually indicates an authentication or endpoint issue.",
                        preview,
                        response.status_code,
                    )
                else:
                    logger.warning(
                        "IFRC API error for '%s': Status %s, Response: %s",
                        preview,
                        response.status_code,
                        response.text[:500],
                    )

        except requests.exceptions.RequestException as e:
            logger.warning("IFRC API request failed for '%s': %s", _preview_for_log(text), e)
        except json.JSONDecodeError as e:
            logger.warning("IFRC API JSON decode error for '%s': %s", _preview_for_log(text), e)
        except Exception as e:
            logger.warning("IFRC API unexpected error for '%s': %s", _preview_for_log(text), e)

        return None

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en') -> List[Optional[str]]:
        """Translate multiple texts using IFRC (parallel single-text calls)."""
        return _translate_texts_parallel(self.translate_text, texts, target_language, source_language)

    def check_health(self) -> bool:
        """Minimal one-word translate with a tight timeout (API has no status endpoint).

        The production `translate_text` path uses timeout=30 — the call that pinned
        worker threads when used as a status probe. This one is bounded at
        STATUS_PROBE_TIMEOUT_SECONDS and never retries.
        """
        response = requests.post(
            self.api_endpoint,
            headers=self.headers,
            data=json.dumps({"Text": "ping", "From": "en", "To": "fr"}),
            timeout=STATUS_PROBE_TIMEOUT_SECONDS,
        )
        # 429 = reachable but rate-limited: the service itself is up.
        return response.status_code in (200, 429)



class NLLBTranslationService(TranslationService):
    """Self-hosted NLLB sidecar (``services/nllb-sidecar``).

    Not the default engine (IFRC/Azure stays default for core languages).
    When the user explicitly selects NLLB, it translates every requested
    language including the core seven. See ``services/nllb-sidecar/README.md``.
    """

    # After a connection failure, stop retrying the host for this many seconds.
    # (Mirrors LibreTranslateService; a 503 "model still loading" response does
    # NOT trip this -- the host is reachable, just not ready yet, and first-boot
    # model conversion can take 10-30+ minutes.)
    _CIRCUIT_OPEN_COOLDOWN_SECONDS: int = 300  # 5 minutes

    def __init__(self, api_key: Optional[str] = None, base_url: str = "http://nllb:9100"):
        super().__init__(api_key)
        self.service_name = "nllb"
        self.base_url = base_url.rstrip('/')
        self._circuit_open_until: float = 0.0

    def _is_circuit_open(self) -> bool:
        return time.time() < self._circuit_open_until

    def _trip_circuit(self) -> None:
        self._circuit_open_until = time.time() + self._CIRCUIT_OPEN_COOLDOWN_SECONDS
        logger.debug(
            "NLLB sidecar circuit open for %ds (host unreachable at %s)",
            self._CIRCUIT_OPEN_COOLDOWN_SECONDS,
            self.base_url,
        )

    def _headers(self) -> Dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['x-api-key'] = self.api_key
        return headers

    @staticmethod
    def _request_timeout(n_items: int) -> float:
        """Scale with batch size. One string stays at 30s; large batches cap at 3 minutes."""
        count = max(1, int(n_items or 1))
        if count <= 1:
            return 30.0
        return min(180.0, 30.0 + 2.0 * count)

    @staticmethod
    def _usable_text(item: object) -> Optional[str]:
        if not isinstance(item, dict):
            return None
        if item.get("deferred") or item.get("truncated"):
            return None
        text = item.get("text")
        return text if isinstance(text, str) and text.strip() else None

    def translate_text(self, text: str, target_language: str, source_language: str = 'en') -> Optional[str]:
        """Translate text using the self-hosted NLLB sidecar."""
        if self._is_circuit_open():
            return None

        source_tag = _nllb_language_tag(source_language, default="en")
        target_tag = _nllb_language_tag(target_language, default="en")
        if source_tag.lower() == target_tag.lower():
            return None
        if not (_nllb_supports_tag(source_tag) and _nllb_supports_tag(target_tag)):
            return None

        try:
            response = self.session.post(
                f"{self.base_url}/api/translate",
                headers=self._headers(),
                data=json.dumps({"Text": text, "From": source_tag, "To": target_tag}),
                timeout=self._request_timeout(1),
            )
        except requests.exceptions.ConnectionError as e:
            self._trip_circuit()
            logger.debug(f"NLLB sidecar connection error for '{text[:50]}...': {e} -- circuit open for {self._CIRCUIT_OPEN_COOLDOWN_SECONDS}s")
            return None
        except Exception as e:
            logger.debug(f"NLLB sidecar request failed for '{text[:50]}...': {e}")
            return None

        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError as e:
                logger.warning(f"NLLB sidecar returned non-JSON response: {e}")
                return None
            if data.get("truncated"):
                logger.warning("NLLB sidecar truncated %s->%s; discarding partial text", source_tag, target_tag)
            return self._usable_text(data)
        if response.status_code == 503:
            logger.warning("NLLB sidecar not ready (503) for %s->%s", source_tag, target_tag)
            return None
        if response.status_code == 400:
            logger.warning("NLLB sidecar unsupported language %s->%s (400)", source_tag, target_tag)
            return None
        if response.status_code == 401:
            logger.warning("NLLB sidecar rejected request: invalid API key (401)")
            return None
        logger.warning(f"NLLB sidecar error {response.status_code} for '{text[:50]}...': {response.text[:200]}")
        return None

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en') -> List[Optional[str]]:
        """Translate multiple texts using the self-hosted NLLB sidecar's batch endpoint."""
        if not texts:
            return []
        if self._is_circuit_open():
            return [None] * len(texts)

        source_tag = _nllb_language_tag(source_language, default="en")
        target_tag = _nllb_language_tag(target_language, default="en")
        if source_tag.lower() == target_tag.lower():
            return [None] * len(texts)
        if not (_nllb_supports_tag(source_tag) and _nllb_supports_tag(target_tag)):
            return [None] * len(texts)

        payload = [{"Text": t, "From": source_tag, "To": target_tag} for t in texts]
        try:
            response = self.session.post(
                f"{self.base_url}/api/translate/batch",
                headers=self._headers(),
                data=json.dumps(payload),
                timeout=self._request_timeout(len(texts)),
            )
        except requests.exceptions.ConnectionError as e:
            self._trip_circuit()
            logger.debug(f"NLLB sidecar batch connection error: {e} -- circuit open for {self._CIRCUIT_OPEN_COOLDOWN_SECONDS}s")
            return [None] * len(texts)
        except Exception as e:
            logger.debug(f"NLLB sidecar batch request failed: {e}")
            return [None] * len(texts)

        if response.status_code != 200:
            logger.warning(f"NLLB sidecar batch error {response.status_code}: {response.text[:200]}")
            return [None] * len(texts)

        try:
            data = response.json()
        except ValueError as e:
            logger.warning(f"NLLB sidecar batch returned non-JSON response: {e}")
            return [None] * len(texts)

        if not isinstance(data, list) or len(data) != len(texts):
            logger.warning("NLLB sidecar batch response shape mismatch")
            return [None] * len(texts)

        return [self._usable_text(item) for item in data]

    def check_health(self) -> bool:
        """Probe /health and require the model to actually be loaded (``ok=true``).

        Unlike Google/Libre, the sidecar's /health always answers 200 (even
        while the model is still downloading/converting on first boot) --
        readiness is signalled by the ``ok`` field, which we must inspect.
        """
        if self._is_circuit_open():
            return False
        try:
            response = self.session.get(
                f"{self.base_url}/health",
                timeout=STATUS_PROBE_TIMEOUT_SECONDS,
            )
        except requests.exceptions.ConnectionError:
            self._trip_circuit()
            return False
        except Exception:
            return False
        if response.status_code != 200:
            return False
        try:
            return bool(response.json().get('ok'))
        except ValueError:
            return False


class AutoTranslator:
    """Main automatic translation class"""

    # Service-status results are cached; refreshes run on a single background
    # thread using the cheap check_health probes (never real translation calls).
    _STATUS_CACHE_TTL_SECONDS = 300

    def __init__(self, service_name: str = None, api_key: str = None):
        self.services = {}
        self.default_service = None
        self._status_cache: Optional[Tuple[float, Dict[str, bool]]] = None
        self._status_probe_lock = threading.Lock()
        self._engine_trace = threading.local()

        # Initialize available services
        self._init_services(service_name, api_key)

    def begin_engine_trace(self) -> None:
        """Start recording which engines actually produce text on this thread."""
        self._engine_trace.names = []
        self._engine_trace.finished = None

    def note_engine(self, name: Optional[str]) -> None:
        if not name:
            return
        names = getattr(self._engine_trace, "names", None)
        if names is None or getattr(self._engine_trace, "finished", None) is not None:
            return
        if name not in names:
            names.append(name)

    def finish_engine_trace(self, fallback: Optional[str] = None) -> Optional[str]:
        """Return the engines that produced text, or ``fallback`` when none did.

        Safe to call more than once on the same thread: later calls repeat
        the first result.
        """
        finished = getattr(self._engine_trace, "finished", None)
        if finished is not None:
            return finished
        names = list(getattr(self._engine_trace, "names", None) or [])
        if len(names) == 1:
            label: Optional[str] = names[0]
        elif names:
            label = ",".join(names)
        else:
            label = fallback
        self._engine_trace.finished = label
        self._engine_trace.names = None
        return label

    def _init_services(self, service_name: str = None, api_key: str = None):
        """Initialize translation services"""

        # Try to get API key from environment if not provided
        if not api_key:
            api_key = os.getenv('GOOGLE_TRANSLATE_API_KEY') or os.getenv('TRANSLATE_API_KEY')

        # Initialize Google Translate if API key is available
        if api_key:
            self.services['google'] = GoogleTranslateService(api_key)
            self.default_service = 'google'

        # Initialize LibreTranslate (free tier) - DISABLED by default
        # Only enable if explicitly configured with a valid external URL
        libre_api_key = os.getenv('LIBRE_TRANSLATE_API_KEY')
        libre_url = os.getenv('LIBRE_TRANSLATE_URL')

        # Only initialize LibreTranslate if URL is explicitly set and not pointing to localhost:5000
        # Allow other localhost ports (e.g., 5001 for Docker-mapped port when running locally)
        if libre_url and libre_url != 'http://localhost:5000' and libre_url != 'http://127.0.0.1:5000':
            self.services['libre'] = LibreTranslateService(libre_api_key, libre_url)

        # Initialize IFRC Translation API
        ifrc_api_key = os.getenv('IFRC_TRANSLATE_API_KEY')
        ifrc_url = os.getenv('IFRC_TRANSLATE_URL', 'https://ifrc-translationapi-staging.azurewebsites.net')
        if ifrc_api_key:
            self.services['ifrc'] = IFRCTranslationService(ifrc_api_key, ifrc_url)
        else:
            logger.warning("IFRC_TRANSLATE_API_KEY not set; IFRC translation service disabled")

        # Initialize NLLB sidecar (self-hosted, long-tail languages only) - opt-in.
        # Only enable if explicitly pointed at a sidecar URL (docker-compose
        # profile "nllb", or an external deployment).
        nllb_api_key = os.getenv('NLLB_SIDECAR_API_KEY')
        nllb_url = os.getenv('NLLB_SIDECAR_URL')
        if nllb_url:
            self.services['nllb'] = NLLBTranslationService(nllb_api_key, nllb_url)

        # Set default service
        if service_name and service_name in self.services:
            self.default_service = service_name
        elif not self.default_service:
            # Prefer IFRC API (official IFRC service), then Google, then LibreTranslate.
            # NLLB is last: it is a supplementary engine for long-tail languages the
            # others don't cover, not a general-purpose default.
            if 'ifrc' in self.services:
                self.default_service = 'ifrc'
            elif 'google' in self.services:
                self.default_service = 'google'
            elif 'libre' in self.services:
                self.default_service = 'libre'
            elif 'nllb' in self.services:
                self.default_service = 'nllb'
            else:
                self.default_service = None

    @staticmethod
    def _protect_jinja_expressions(text: str) -> Tuple[str, Dict[str, str]]:
        """
        Protect Jinja2 ``{{ ... }}`` and ``{% ... %}`` fragments before machine translation
        of HTML email templates, so variable names and control tags are not translated.

        Uses ``QZXJNK*`` tokens (distinct from ``QZXNTK*`` used in
        :meth:`_protect_variables`) to reduce collision if both run on nested protection passes.
        """
        if not text:
            return text, {}
        token_map: Dict[str, str] = {}
        token_counter = 0

        def make_token() -> str:
            nonlocal token_counter
            token = _make_mt_protection_token(_MT_JINJA_TOKEN_PREFIX, token_counter)
            token_counter += 1
            return token

        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            if text.startswith("{{", i):
                end = text.find("}}", i + 2)
                if end == -1:
                    out.append(text[i])
                    i += 1
                    continue
                original = text[i : end + 2]
            elif text.startswith("{%", i):
                end = text.find("%}", i + 2)
                if end == -1:
                    out.append(text[i])
                    i += 1
                    continue
                original = text[i : end + 2]
            else:
                out.append(text[i])
                i += 1
                continue
            tok = make_token()
            token_map[tok] = original
            out.append(tok)
            i = end + 2
        return "".join(out), token_map

    @staticmethod
    def _protect_variables(text: str) -> Tuple[str, Dict[str, str]]:
        """
        Protect template placeholders so translation services don't alter them.

        We intentionally treat **any balanced bracket expression** as a placeholder:
        - Simple: `[variable]`
        - Nested/expressions: `[[period]+2]`, `[[a]+[b]]`, etc.

        We also protect Python str.format brace fields (``python-brace-format``):
        - Simple: `{name}`, `{admin_users}`, `{0}`
        - With attribute/index access and conversion/format specs:
          `{obj.attr}`, `{obj[key]}`, `{value!r}`, `{count:,}`, `{pct:.1%}`

        Jinja ``{{ ... }}`` / ``{% ... %}`` are *not* matched here (that is the job of
        :meth:`_protect_jinja_expressions` for email templates) — the field regex
        requires an identifier/number right after a single ``{``, so doubled or
        ``{%`` braces never match.

        We also protect Python %-format tokens:
        - Named: `%(name)s`, `%(count)d`, `%(value).2f`
        - Positional: `%s`, `%d`, `%.2f`, etc.

        Returns `(protected_text, variable_map)` where `variable_map` is `{token: original}`.
        """
        if not text:
            return text, {}

        token_map: Dict[str, str] = {}
        token_counter = 0

        def make_token() -> str:
            nonlocal token_counter
            # Alphanumeric-only (no punctuation); letter suffixes only (no digits — Arabic
            # MT may localize numerals).  Prefix is opaque consonants, not dictionary words.
            token = _make_mt_protection_token(_MT_VAR_TOKEN_PREFIX, token_counter)
            token_counter += 1
            return token

        # 0) Protect Python str.format brace fields FIRST, so a whole `{obj[key]}`
        # expression is masked before the bracket scanner (step 1) can tokenize the
        # inner `[key]`. The field name must start with an identifier char or digit
        # right after a single `{`, which keeps Jinja `{{ ... }}` / `{% ... %}`
        # untouched. Format/conversion specs are matched conservatively (no nested
        # braces) to avoid eating surrounding prose.
        def replace_brace(match: re.Match) -> str:
            original = match.group(0)
            token = make_token()
            token_map[token] = original
            return token

        text = _BRACE_FORMAT_FIELD.sub(replace_brace, text)

        # 1) Protect any balanced bracket expressions (supports nested brackets).
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch != '[':
                out.append(ch)
                i += 1
                continue

            start = i
            depth = 0
            j = i
            closed_at: Optional[int] = None
            while j < n:
                if text[j] == '[':
                    depth += 1
                elif text[j] == ']':
                    depth -= 1
                    if depth == 0:
                        closed_at = j
                        break
                j += 1

            if closed_at is None:
                # Unbalanced bracket; treat as literal.
                out.append(ch)
                i += 1
                continue

            original = text[start:closed_at + 1]
            token = make_token()
            token_map[token] = original
            out.append(token)
            i = closed_at + 1

        protected_text = ''.join(out)

        # 2) Protect Python %-format tokens.
        # Named: %(name)s, %(value).2f, %(count)d, etc.
        # Bounded quantifiers prevent polynomial backtracking on adversarial input
        named_fmt = re.compile(r"%\([^)]{1,100}\)[#0\- +]{0,8}\d{0,10}(?:\.\d{1,10})?[sdfoxX]")
        # Positional: %s, %d, %.2f, etc. (avoid %% and avoid named formats)
        positional_fmt = re.compile(r"%(?!%)(?!\()[#0\- +]{0,8}\d{0,10}(?:\.\d{1,10})?[sdfoxX]")

        def replace_fmt(match: re.Match) -> str:
            original = match.group(0)
            token = make_token()
            token_map[token] = original
            return token

        protected_text = named_fmt.sub(replace_fmt, protected_text)
        protected_text = positional_fmt.sub(replace_fmt, protected_text)

        return protected_text, token_map

    @staticmethod
    def _token_present_in_text(text: str, token: str) -> bool:
        """Return True if *token* appears in *text* (exact or bidi/zero-width tolerant)."""
        if not text or not token:
            return False
        if token in text:
            return True
        try:
            zw = r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\u200b\u200c\u200d\s]*"
            pattern = zw.join(map(re.escape, list(token)))
            return re.search(pattern, text, flags=re.IGNORECASE) is not None
        except Exception as e:
            logger.debug("_token_present_in_text: pattern match failed: %s", e)
            return False

    @staticmethod
    def _all_tokens_preserved(translated: str, token_map: Dict[str, str]) -> bool:
        """Return False when an MT service mangled or translated placeholder tokens."""
        if not token_map:
            return True
        return all(
            AutoTranslator._token_present_in_text(translated, token)
            for token in token_map
        )

    @staticmethod
    def _finalize_protected_translation(
        original_text: str,
        translated: str,
        token_map: Dict[str, str],
    ) -> Optional[str]:
        """Restore protected placeholders and require all source placeholders in the result."""
        if not translated:
            return None
        restored = AutoTranslator._restore_variables(translated, token_map or {})
        if not token_map:
            return restored
        from app.services.translation.placeholder_validator import validate_placeholders

        if validate_placeholders(original_text, restored).get('valid'):
            return restored
        return None

    @staticmethod
    def _restore_variables(text: str, variable_map: Dict[str, str]) -> str:
        """
        Restore protected placeholders into translated text.

        `variable_map` is `{token: original}` created by `_protect_variables`.
        """
        if not text or not variable_map:
            return text

        restored = text

        # Replace longest tokens first (defensive; prevents partial overlaps).
        tokens = sorted(variable_map.keys(), key=len, reverse=True)
        for token in tokens:
            original = variable_map.get(token, '')
            if not original:
                continue
            # Fast path: exact replacement
            restored = restored.replace(token, original)

            # Defensive: some services may inject bidi marks / zero-width chars or whitespace
            # between token characters. Attempt a regex-based restore that tolerates those.
            try:
                # Bidi/zero-width marks commonly seen around RTL text
                zw = r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\u200b\u200c\u200d\s]*"
                # Build pattern that matches token chars with optional marks/spaces between them
                pattern = zw.join(map(re.escape, list(token)))
                restored = re.sub(pattern, original, restored, flags=re.IGNORECASE)
            except Exception as e:
                logger.debug("_restore_protected_variables: bidi restore failed: %s", e)

        # Defensive: if a service HTML-escaped the token, try unescaping and restoring again.
        # (Rare, but cheap to handle.)
        try:
            import html
            unescaped = html.unescape(restored)
            if unescaped != restored:
                restored2 = unescaped
                for token in tokens:
                    original = variable_map.get(token, '')
                    if not original:
                        continue
                    restored2 = restored2.replace(token, original)
                    try:
                        zw = r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\u200b\u200c\u200d\s]*"
                        pattern = zw.join(map(re.escape, list(token)))
                        restored2 = re.sub(pattern, original, restored2, flags=re.IGNORECASE)
                    except Exception as e:
                        logger.debug("_restore_protected_variables: unescape bidi restore failed: %s", e)
                restored = restored2
        except Exception as e:
            logger.debug("_restore_protected_variables: html unescape restore failed: %s", e)

        # Last-resort safety: if a translation service *dropped* the placeholder token entirely,
        # ensure we do not lose variables. Append any missing originals at the end (once).
        try:
            missing: list[str] = []
            for token in tokens:
                original = variable_map.get(token, '')
                if original and original not in restored:
                    missing.append(original)
            if missing:
                # Keep deterministic order based on appearance in original token_map iteration
                restored = (restored.rstrip() + " " + " ".join(missing)).strip()
        except Exception as e:
            logger.debug("_restore_protected_variables: missing vars append failed: %s", e)

        return restored

    def _result_cache_engine(self, service_name: Optional[str], svc=None) -> str:
        return (getattr(svc, "service_name", None) if svc else None) or service_name or self.default_service or "default"

    @staticmethod
    def _glossary_term_translator(svc, target_code: str, source_code: str, cache: Dict[str, Optional[str]]):
        """Build a short EN->target term translator, backed by the DB result cache.

        Distinct ``:term-raw`` engine namespace: this intentionally returns the
        engine's *unofficial* rendering of a bare term (used to detect and swap it
        for the glossary's official form), which must not collide with -- or be
        satisfied by -- a full-sentence cache entry that has already had glossary
        enforcement applied (that would store the *official* form instead and
        defeat the point of this lookup). Without the DB-backed cache, every
        string containing a must-term paid for a live MT call per call/batch,
        including on every cache *hit* of the final translated string (see
        ``_enforce_cached_translation``).
        """
        engine_key = f"{getattr(svc, 'service_name', None) or 'default'}:term-raw"

        def translate_term(term: str) -> Optional[str]:
            key = (term or "").strip()
            if not key:
                return None
            if key in cache:
                return cache[key]

            try:
                from app.services.translation.result_cache import get_cached

                persisted = get_cached(key, source_code, target_code, engine_key)
            except Exception:
                logger.debug("glossary term cache read skipped for %r", key, exc_info=True)
                persisted = None
            if persisted:
                cache[key] = persisted
                return persisted

            try:
                out = svc.translate_text(key, target_code, source_code)
            except Exception:
                logger.debug("glossary term MT failed for %r", key, exc_info=True)
                out = None
            cache[key] = out

            if out:
                try:
                    from app.services.translation.result_cache import put_cached

                    put_cached(key, source_code, target_code, engine_key, out)
                except Exception:
                    logger.debug("glossary term cache write skipped for %r", key, exc_info=True)
            return out

        return translate_term

    @staticmethod
    def _apply_glossary_enforcement(
        source_text: str,
        translated: Optional[str],
        target_code: str,
        translate_term,
    ) -> Optional[str]:
        if not translated:
            return translated
        try:
            from app.services.translation.glossary_forcing import enforce_glossary_terms

            return enforce_glossary_terms(source_text, translated, target_code, translate_term)
        except Exception:
            logger.debug("glossary enforcement skipped", exc_info=True)
            return translated

    def _enforce_cached_translation(
        self,
        source_text: str,
        cached: str,
        target_code: str,
        source_code: str,
        service_name: Optional[str],
    ) -> str:
        """Re-apply must-terms to a cache hit so glossary edits take effect."""
        try:
            from app.services.translation.glossary_forcing import source_has_must_terms

            if not source_has_must_terms(source_text, target_code):
                return cached
        except Exception:
            logger.debug("glossary cache precheck skipped", exc_info=True)
            return cached

        svc = self._get_service(service_name)
        if svc is None:
            tried = self._ordered_services_to_try(service_name)
            svc = tried[0] if tried else None
        if not svc:
            return cached

        enforced = self._apply_glossary_enforcement(
            source_text,
            cached,
            target_code,
            self._glossary_term_translator(svc, target_code, source_code, {}),
        )
        if not enforced:
            return cached
        if enforced != cached:
            try:
                from app.services.translation.result_cache import put_cached

                put_cached(
                    source_text,
                    source_code,
                    target_code,
                    self._result_cache_engine(service_name, svc=svc),
                    enforced,
                )
            except Exception as e:
                logger.debug("result cache rewrite after glossary skipped: %s", e)
        return enforced

    def translate_text(self, text: str, target_language: str, source_language: str = 'en',
                      service_name: str = None) -> Optional[str]:
        """Translate a single text, preserving template variables."""
        if not text or not str(text).strip():
            return None

        original_text = str(text)
        protected_text, token_map = self._protect_variables(original_text)

        # Normalize languages to ISO-ish base codes
        target_code = _normalize_language_code(target_language, default="en")
        source_code = _normalize_language_code(source_language, default="en")

        cache_engine = self._result_cache_engine(service_name)
        try:
            from app.services.translation.result_cache import get_cached

            cached = get_cached(original_text, source_code, target_code, cache_engine)
            if cached and _is_unrelated_short_label_translation(original_text, cached):
                logger.info(
                    "Discarding cached translation that dropped short-label anchors: %r",
                    original_text[:120],
                )
                cached = None
            if cached:
                self.note_engine(cache_engine)
                return self._enforce_cached_translation(
                    original_text, cached, target_code, source_code, service_name
                )
        except Exception as e:
            logger.debug("result cache read skipped: %s", e)

        # If protection removed all meaningful text (e.g., text is only placeholders/punctuation),
        # skip calling the translation service to avoid placeholder churn.
        if not _is_meaningful_after_protection(protected_text, token_map):
            return original_text

        if token_map:
            try:
                logger.debug(
                    "AutoTranslator: protected placeholders",
                    extra={"protected_preview": protected_text[:120], "tokens": list(token_map.keys())[:10]},
                )
            except Exception as e:
                logger.debug("AutoTranslator: placeholder debug log failed: %s", e)

        services_to_try = [
            svc
            for svc in self._ordered_services_to_try(service_name)
            if _service_supports_language(getattr(svc, "service_name", ""), target_code, source_code)
        ]
        if not services_to_try:
            _log_unsupported_pair(source_code, target_code)
            return None

        debug = _debug_translation_enabled()
        # Last-resort result for strings an engine returns *unchanged* but which the
        # heuristic deems legitimately-unchanged (short phrases, acronyms,
        # placeholder-dominated fragments). If no engine produces a real translation
        # we keep the source rather than dropping the string to None (which the caller
        # reports as a "skip" and leaves the catalog entry blank). Suspicious long
        # English echoes still go through `_is_likely_untranslated_output` and are
        # rejected, so this never persists a fake prose translation.
        unchanged_source_fallback: Optional[str] = None
        for svc_idx, svc in enumerate(services_to_try):
            engine_input = protected_text
            if getattr(svc, "service_name", "") == "nllb":
                engine_input = _nllb_source_for_short_label(protected_text)
            try:
                translated = svc.translate_text(engine_input, target_code, source_code)
            except Exception as e:
                logger.warning(f"Translation service {getattr(svc, 'service_name', 'unknown')} failed: {e}")
                continue

            if not translated:
                if debug:
                    logger.info(
                        f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                        f"{source_code}->{target_code} result=None text={original_text[:120]!r}"
                    )
                continue

            if translated == protected_text and source_code != target_code:
                if _is_likely_untranslated_output(
                    translated_text=translated,
                    protected_text=protected_text,
                    token_map=token_map,
                    source_code=source_code,
                    target_code=target_code,
                ):
                    if debug:
                        logger.info(
                            f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                            f"{source_code}->{target_code} rejected=unchanged_englishish text={original_text[:120]!r}"
                        )
                    continue
                # Engine had nothing to change: remember the source as a fallback.
                if unchanged_source_fallback is None:
                    unchanged_source_fallback = original_text
                is_last_service = (svc_idx >= (len(services_to_try) - 1))
                if not is_last_service:
                    if debug:
                        logger.info(
                            f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                            f"{source_code}->{target_code} softfail=unchanged_try_fallback text={original_text[:120]!r}"
                        )
                    continue

            restored = self._finalize_protected_translation(original_text, translated, token_map)
            restored = self._apply_glossary_enforcement(
                original_text,
                restored,
                target_code,
                self._glossary_term_translator(svc, target_code, source_code, {}),
            )
            if token_map and restored is None:
                if debug:
                    logger.info(
                        f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                        f"{source_code}->{target_code} rejected=missing_placeholders_after_restore "
                        f"text={original_text[:120]!r}"
                    )
                continue
            if not restored:
                continue
            if restored.strip() == engine_input.strip() and engine_input.strip() != original_text.strip():
                continue
            if _is_unrelated_short_label_translation(original_text, restored):
                if debug:
                    logger.info(
                        f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                        f"{source_code}->{target_code} rejected=unrelated_short_label "
                        f"text={original_text[:120]!r} out={restored[:120]!r}"
                    )
                continue

            tokens_inline = not token_map or self._all_tokens_preserved(translated, token_map)
            if not tokens_inline and svc_idx < (len(services_to_try) - 1):
                if debug:
                    logger.info(
                        f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                        f"{source_code}->{target_code} softfail=mangled_tokens_try_fallback "
                        f"text={original_text[:120]!r}"
                    )
                continue

            if debug:
                logger.info(
                    f"[auto_translate_debug] svc={getattr(svc,'service_name','?')} "
                    f"{source_code}->{target_code} ok text={original_text[:120]!r} out={restored[:120]!r}"
                )
            try:
                from app.services.translation.result_cache import put_cached

                put_cached(
                    original_text,
                    source_code,
                    target_code,
                    self._result_cache_engine(service_name, svc=svc),
                    restored,
                )
            except Exception as e:
                logger.debug("result cache write skipped: %s", e)
            self.note_engine(getattr(svc, "service_name", None))
            return restored

        if unchanged_source_fallback is not None:
            if debug:
                logger.info(
                    f"[auto_translate_debug] {source_code}->{target_code} "
                    f"kept_source=no_engine_translated text={original_text[:120]!r}"
                )
            return unchanged_source_fallback
        return None

    def translate_batch(self, texts: List[str], target_language: str, source_language: str = 'en',
                       service_name: str = None) -> List[Optional[str]]:
        """Translate multiple texts, preserving template variables"""
        if not texts:
            return []

        # Normalize languages to ISO-ish base codes
        target_code = _normalize_language_code(target_language, default="en")
        source_code = _normalize_language_code(source_language, default="en")

        # Protect variables for all texts, and pre-decide which ones should not be sent to a service.
        protected_texts: list[str] = []
        variable_maps: list[Dict[str, str]] = []
        originals: list[str] = []
        should_translate: list[bool] = []
        for t in texts:
            original = "" if t is None else str(t)
            protected, vmap = self._protect_variables(original)
            protected_texts.append(protected)
            variable_maps.append(vmap)
            originals.append(original)
            should_translate.append(_is_meaningful_after_protection(protected, vmap))

        # Prepare output list.
        out: list[Optional[str]] = [None] * len(texts)
        # Per-item last-resort source fallback (see translate_text for rationale):
        # populated when an engine returns a legitimately-unchanged echo but no engine
        # produces a real translation, so the item keeps its source instead of None.
        unchanged_fallback: list[Optional[str]] = [None] * len(texts)
        try:
            from app.services.translation.result_cache import get_cached_many

            cache_hits = get_cached_many(
                originals,
                source_code,
                target_code,
                self._result_cache_engine(service_name),
            )
            for i, original in enumerate(originals):
                cached = cache_hits.get(original)
                if cached and _is_unrelated_short_label_translation(original, cached):
                    cached = None
                if cached:
                    out[i] = self._enforce_cached_translation(
                        original, cached, target_code, source_code, service_name
                    )
                    should_translate[i] = False
                    self.note_engine(self._result_cache_engine(service_name))
        except Exception as e:
            logger.debug("batch result cache read skipped: %s", e)
        for i, ok in enumerate(should_translate):
            if not ok and out[i] is None:
                out[i] = originals[i]

        services_to_try = [
            svc
            for svc in self._ordered_services_to_try(service_name)
            if _service_supports_language(getattr(svc, "service_name", ""), target_code, source_code)
        ]
        if not services_to_try:
            _log_unsupported_pair(source_code, target_code)
            return [originals[i] if out[i] is None else out[i] for i in range(len(out))]

        # Try services, filling missing items as we go (per-item fallback).
        for svc_idx, svc in enumerate(services_to_try):
            term_mt_cache: Dict[str, Optional[str]] = {}
            # Indices that still need translation and should be sent.
            pending = [i for i in range(len(out)) if out[i] is None and should_translate[i]]
            if not pending:
                break

            try:
                batch_inputs = [protected_texts[i] for i in pending]
                if getattr(svc, "service_name", "") == "nllb":
                    batch_inputs = [_nllb_source_for_short_label(text) for text in batch_inputs]
                batch_results = svc.translate_batch(batch_inputs, target_code, source_code)
            except Exception as e:
                logger.warning(f"Batch translation service {getattr(svc, 'service_name', 'unknown')} failed: {e}")
                continue

            if not batch_results:
                continue

            engine_key = self._result_cache_engine(service_name, svc=svc)
            to_cache: list[tuple[str, str]] = []

            # Map results back and restore placeholders.
            for idx, translated in enumerate(batch_results):
                i = pending[idx] if idx < len(pending) else None
                if i is None:
                    continue
                if not translated:
                    continue

                if translated == protected_texts[i] and source_code != target_code:
                    if _is_likely_untranslated_output(
                        translated_text=translated,
                        protected_text=protected_texts[i],
                        token_map=variable_maps[i],
                        source_code=source_code,
                        target_code=target_code,
                    ):
                        continue
                    # Engine had nothing to change: remember source as a fallback.
                    if unchanged_fallback[i] is None:
                        unchanged_fallback[i] = originals[i]
                    is_last_service = (svc_idx >= (len(services_to_try) - 1))
                    if not is_last_service:
                        continue

                restored = self._finalize_protected_translation(
                    originals[i],
                    translated,
                    variable_maps[i],
                )
                restored = self._apply_glossary_enforcement(
                    originals[i],
                    restored,
                    target_code,
                    self._glossary_term_translator(svc, target_code, source_code, term_mt_cache),
                )
                if variable_maps[i] and restored is None:
                    continue
                if not restored:
                    continue
                engine_input = batch_inputs[idx] if idx < len(batch_inputs) else originals[i]
                if restored.strip() == str(engine_input).strip() and str(engine_input).strip() != originals[i].strip():
                    continue
                if _is_unrelated_short_label_translation(originals[i], restored):
                    continue

                tokens_inline = (
                    not variable_maps[i]
                    or self._all_tokens_preserved(translated, variable_maps[i])
                )
                if not tokens_inline and svc_idx < (len(services_to_try) - 1):
                    continue

                out[i] = restored
                to_cache.append((originals[i], restored))
                self.note_engine(getattr(svc, "service_name", None))

            if to_cache:
                try:
                    from app.services.translation.result_cache import put_cached_many

                    put_cached_many(to_cache, source_code, target_code, engine_key)
                except Exception as e:
                    logger.debug("batch result cache write skipped: %s", e)

        # Keep the source for items an engine only ever echoed unchanged (and that no
        # engine translated), instead of returning None (which the caller skips).
        for i in range(len(out)):
            if out[i] is None and unchanged_fallback[i] is not None:
                out[i] = unchanged_fallback[i]

        return out

    def _get_language_code_from_name(self, language_name: str) -> Optional[str]:
        """Convert language name to language code using Config mapping."""
        if not language_name:
            return None
        needle = str(language_name).strip().lower()
        if not needle:
            return None
        for code, name in Config.LANGUAGE_MODEL_KEY.items():
            try:
                if str(name).strip().lower() == needle:
                    return str(code).strip().lower()
            except Exception as e:
                logger.debug("_get_language_code_from_name: item check failed for %r: %s", code, e)
                continue
        return None

    def _get_language_code(self, lang: str) -> Optional[str]:
        """Get language code from either a code or a name.

        If lang is already a code (key in LANGUAGE_MODEL_KEY), return it.
        Otherwise, try to convert from language name to code.
        """
        if not lang:
            return None

        # Normalize to base ISO code (e.g., fr_FR -> fr)
        lang_norm = str(lang).strip()
        lang_norm = lang_norm.replace("-", "_").split("_", 1)[0].strip().lower()
        if not lang_norm:
            return None

        # Known mapping (legacy/static)
        if lang_norm in Config.LANGUAGE_MODEL_KEY:
            return lang_norm

        # Try to resolve from configured model keys (display names)
        resolved = self._get_language_code_from_name(lang)
        if resolved:
            return resolved

        # Dynamic language support: accept any ISO-ish code even if not in mapping.
        # This enables newly enabled languages (e.g. 'ja') without code changes.
        if re.match(r"^[a-z]{2,3}$", lang_norm):
            return lang_norm

        return None

    def _default_target_languages(self, target_languages: List[str] = None) -> List[str]:
        if target_languages:
            return target_languages
        return [Config.LANGUAGE_MODEL_KEY.get(code, code) for code in Config.TRANSLATABLE_LANGUAGES]

    def _translate_short_text_to_languages(self, text: Optional[str], target_languages: List[str] = None,
                                            service_name: str = None) -> Dict[str, str]:
        """Translate one short string (name/label/option) into each target language.

        Shared implementation for translate_section_name/translate_question_option/
        translate_page_name/translate_template_name/translate_form_item, which
        previously each re-implemented this same loop.

        Returns:
            {'fr': '...', 'es': '...', ...}
        """
        result: Dict[str, str] = {}
        if not (text and text.strip()):
            return result

        for lang in self._default_target_languages(target_languages):
            translated = self.translate_text(text, lang, 'en', service_name)
            if translated:
                # Get language code (handles both codes and names)
                lang_code = self._get_language_code(lang)
                if lang_code:
                    result[lang_code] = translated

        return result

    def translate_form_item(self, label: str, definition: str = None,
                           target_languages: List[str] = None,
                           service_name: str = None) -> Dict[str, Dict[str, str]]:
        """
        Translate form item (label and definition) to multiple languages

        Returns:
            {
                'label_translations': {'fr': '...', 'es': '...', ...},
                'definition_translations': {'fr': '...', 'es': '...', ...}
            }
        """
        target_languages = self._default_target_languages(target_languages)
        return {
            'label_translations': self._translate_short_text_to_languages(label, target_languages, service_name),
            'definition_translations': self._translate_short_text_to_languages(definition, target_languages, service_name),
        }

    def translate_section_name(self, name: str, target_languages: List[str] = None,
                              service_name: str = None) -> Dict[str, str]:
        """
        Translate section name to multiple languages

        Returns:
            {'fr': '...', 'es': '...', ...}
        """
        return self._translate_short_text_to_languages(name, target_languages, service_name)

    def translate_question_option(self, option_text: str, target_languages: List[str] = None,
                                 service_name: str = None) -> Dict[str, str]:
        """
        Translate a single question option to multiple languages

        Returns:
            {'fr': '...', 'es': '...', ...}
        """
        return self._translate_short_text_to_languages(option_text, target_languages, service_name)

    def translate_page_name(self, name: str, target_languages: List[str] = None,
                           service_name: str = None) -> Dict[str, str]:
        """
        Translate page name to multiple languages

        Returns:
            {'fr': '...', 'es': '...', ...}
        """
        return self._translate_short_text_to_languages(name, target_languages, service_name)

    def translate_template_name(self, name: str, target_languages: List[str] = None,
                              service_name: str = None) -> Dict[str, str]:
        """
        Translate template name to multiple languages

        Returns:
            {'fr': '...', 'es': '...', ...}
        """
        return self._translate_short_text_to_languages(name, target_languages, service_name)

    def _translate_email_template_html_by_text_nodes(
        self,
        html: str,
        target_languages: List[str],
        service_name: str = None,
    ) -> Optional[Dict[str, str]]:
        """
        Parse HTML, translate only string nodes (not ``<style>`` / ``<script>``),
        re-run Jinja protection per node, and replace text in a fresh tree per target language.

        Returns:
            - ``{}`` if parsing succeeded but there is no translatable text.
            - ``None`` if BeautifulSoup is unavailable or the document could not be parsed
              (caller may fall back to full-document translation).
        """
        try:
            from bs4 import BeautifulSoup
        except ImportError as e:  # pragma: no cover
            logger.warning("translate_email_template_html: beautifulsoup4 not available: %s", e)
            return None

        source = str(html)
        result: Dict[str, str] = {}
        try:
            soup0 = BeautifulSoup(source, "html.parser")
        except Exception as e:
            logger.warning("translate_email_template_html: HTML parse failed: %s", e)
            return None

        work_template: list = []
        for node in _iter_email_template_translatable_string_nodes(soup0):
            raw = str(node)
            jpro, jmap = self._protect_jinja_expressions(raw)
            if not _is_meaningful_after_protection(jpro, jmap):
                continue
            work_template.append((jpro, jmap, raw))

        if not work_template:
            return {}

        n_segments = len(work_template)
        for lang in target_languages or []:
            lang_code = self._get_language_code(lang)
            if not lang_code:
                continue
            try:
                soup2 = BeautifulSoup(source, "html.parser")
            except Exception as e:
                logger.warning("translate_email_template_html: re-parse for %r failed: %s", lang, e)
                continue

            work = []
            for node in _iter_email_template_translatable_string_nodes(soup2):
                raw = str(node)
                jpro, jmap = self._protect_jinja_expressions(raw)
                if not _is_meaningful_after_protection(jpro, jmap):
                    continue
                work.append((node, jpro, jmap, raw))

            if len(work) != n_segments:
                logger.warning(
                    "translate_email_template_html: translatable node count changed (%s vs %s) for %r; skipping language",
                    len(work),
                    n_segments,
                    lang,
                )
                continue

            ok = True
            for i in range(n_segments):
                jpro_w, jmap_w, raw_w = work_template[i]
                node, jpro, jmap, _raw = work[i]
                if jpro != jpro_w or jmap != jmap_w:
                    logger.warning("translate_email_template_html: node mismatch at index %s for %r; skipping", i, lang)
                    ok = False
                    break
                tr = self.translate_text(jpro, lang, "en", service_name)
                if not tr:
                    tr = raw_w
                else:
                    tr = self._restore_variables(tr, jmap_w)
                try:
                    node.replace_with(tr)
                except Exception as e:  # pragma: no cover
                    logger.debug("translate_email_template_html: replace failed at %s: %s", i, e)
                    ok = False
                    break
            if ok:
                result[lang_code] = str(soup2)
        return result

    def _translate_email_template_html_as_full_blob(
        self,
        html: str,
        target_languages: List[str],
        service_name: str = None,
    ) -> Dict[str, str]:
        """
        Legacy path: protect Jinja, send the entire HTML in one request.

        Vulnerable to MT rewriting tags/CSS; used only on parse failure or as last resort.
        """
        if not target_languages:
            return {}
        if not html or not str(html).strip():
            return {}

        jinja_protected, jinja_map = self._protect_jinja_expressions(str(html))
        if not _is_meaningful_after_protection(jinja_protected, jinja_map):
            return {}

        result: Dict[str, str] = {}
        for lang in target_languages:
            tr = self.translate_text(jinja_protected, lang, "en", service_name)
            if tr:
                restored = self._restore_variables(tr, jinja_map)
                lang_code = self._get_language_code(lang)
                if lang_code:
                    result[lang_code] = restored
        return result

    def translate_email_template_html(
        self,
        html: str,
        target_languages: List[str] = None,
        service_name: str = None,
    ) -> Dict[str, str]:
        """
        Translate email HTML (English source) to multiple languages.

        The document is parsed as HTML: **only text nodes** outside ``<style>`` and ``<script>``
        are sent to the translator, so **HTML tags, inline CSS, and full ``<style>`` blocks are
        left unchanged** (as in the source). Jinja2 ``{{ }}`` / ``{% %}`` in those text nodes are
        protected and restored the same as before.

        Returns:
            ``{'fr': '...', 'es': '...', ...}`` with ISO language keys.
        """
        if not target_languages:
            return {}
        if not html or not str(html).strip():
            return {}

        by_node = self._translate_email_template_html_by_text_nodes(
            str(html), target_languages, service_name=service_name
        )
        if by_node is not None:
            return by_node
        return self._translate_email_template_html_as_full_blob(
            str(html), target_languages, service_name=service_name
        )

    def _ordered_services_to_try(self, service_name: Optional[str] = None) -> List[TranslationService]:
        """Return engines to try, in order, for one translate call.

        An explicit service (including NLLB) is exclusive — no fallbacks.
        Selecting NLLB in the UI means NLLB for every target language,
        including the core seven. When no service is named, use the default
        then the remaining configured engines.
        """
        requested = (self.services or {}).get(service_name) if service_name else None
        if requested and getattr(requested, "service_name", None) != "mock":
            return [requested]

        services_to_try: list[TranslationService] = []
        default_service = self._get_service()
        if default_service and getattr(default_service, "service_name", None) != "mock":
            services_to_try.append(default_service)
        for _, svc in (self.services or {}).items():
            if not svc or getattr(svc, "service_name", None) == "mock":
                continue
            if svc not in services_to_try:
                services_to_try.append(svc)
        return services_to_try

    def _get_service(self, service_name: str = None) -> Optional[TranslationService]:
        """Get translation service by name"""
        if service_name and service_name in self.services:
            return self.services[service_name]
        elif self.default_service:
            return self.services[self.default_service]
        elif self.services:
            # Fallback to the first available service
            first_key = next(iter(self.services.keys()))
            return self.services[first_key]
        return None

    def get_available_services(self) -> List[str]:
        """Get list of available translation services"""
        return list(self.services.keys())

    def get_default_service(self) -> str:
        """Get the default translation service name"""
        return self.default_service or 'mock'

    def _unverified_status(self) -> Dict[str, bool]:
        """Unprobed services are unavailable until a health check succeeds."""
        return {name: False for name in self.services}

    def has_status_cache(self) -> bool:
        return self._status_cache is not None

    def check_service_status(self, service_name: str = None, *, use_cache: bool = True) -> Dict[str, bool]:
        """Check the status of translation services without ever blocking the caller.

        Full-status results are cached for _STATUS_CACHE_TTL_SECONDS. On a cache
        miss (or stale cache) the caller gets the last-known result — or
        unavailable when nothing was ever probed — immediately, and the
        actual probing happens on a single background thread. Inline probing
        used to pin Gunicorn worker threads for 15-339s per request via
        /admin/api/translation_services (prod gateway-504 incident, 2026-07-16).

        ``use_cache=False`` forces a synchronous refresh; it is for tooling and
        tests only and must not be used on a request path. Prefer
        :meth:`wait_for_fresh_status` when a UI needs a verified snapshot.
        """
        status = {}

        if service_name:
            # Check specific service (synchronous, but bounded by the cheap probe)
            service = self._get_service(service_name)
            if service:
                status[service_name] = self._test_service(service)
            return status

        now = time.monotonic()
        cached = self._status_cache
        if use_cache and cached is not None and now - cached[0] < self._STATUS_CACHE_TTL_SECONDS:
            return dict(cached[1])

        if not use_cache:
            refreshed = self._refresh_status_blocking()
            if refreshed is not None:
                return refreshed
            cached = self._status_cache  # another thread just finished probing
            if cached is not None:
                return dict(cached[1])
            return self._unverified_status()

        # Stale or empty cache: refresh in the background and answer now.
        self._start_status_refresh_in_background()
        if cached is not None:
            return dict(cached[1])
        return self._unverified_status()

    def wait_for_fresh_status(self) -> Dict[str, bool]:
        """Return a verified snapshot, probing when the cache is empty or stale.

        Used when the service list is opened. Fresh cache is returned immediately;
        otherwise this waits for the cheap health probes (bounded by
        STATUS_PROBE_TIMEOUT_SECONDS per service).
        """
        now = time.monotonic()
        cached = self._status_cache
        if cached is not None and now - cached[0] < self._STATUS_CACHE_TTL_SECONDS:
            return dict(cached[1])

        refreshed = self._refresh_status_blocking(wait=True)
        if refreshed is not None:
            return refreshed
        cached = self._status_cache
        if cached is not None:
            return dict(cached[1])
        return self._unverified_status()

    def _refresh_status_blocking(self, *, wait: bool = False) -> Optional[Dict[str, bool]]:
        """Probe all services now; returns None when a probe is already in flight.

        ``wait=True`` blocks until the in-flight probe finishes (or times out),
        then reuses a fresh cache if another thread filled it.
        """
        if wait:
            timeout = STATUS_PROBE_TIMEOUT_SECONDS * max(1, len(self.services)) + 2
            acquired = self._status_probe_lock.acquire(timeout=timeout)
        else:
            acquired = self._status_probe_lock.acquire(blocking=False)
        if not acquired:
            return None
        try:
            cached = self._status_cache
            if cached is not None and time.monotonic() - cached[0] < self._STATUS_CACHE_TTL_SECONDS:
                return dict(cached[1])
            return self._probe_all_services()
        finally:
            self._status_probe_lock.release()

    def _start_status_refresh_in_background(self) -> None:
        """Kick off a single background probe run; no-op when one is in flight."""
        if not self._status_probe_lock.acquire(blocking=False):
            return

        def _run() -> None:
            try:
                self._probe_all_services()
            except Exception as exc:
                logger.warning("[TRANSLATION_STATUS_PROBE] background refresh failed: %s", exc)
            finally:
                self._status_probe_lock.release()

        started = False
        try:
            threading.Thread(
                target=_run, name='translation-status-probe', daemon=True
            ).start()
            started = True
        finally:
            if not started:
                self._status_probe_lock.release()

    def _probe_all_services(self) -> Dict[str, bool]:
        """Run the cheap health probes and update the cache. Callers hold the probe lock."""
        status = {name: self._test_service(service) for name, service in self.services.items()}
        self._status_cache = (time.monotonic(), dict(status))
        logger.info("[TRANSLATION_STATUS_PROBE] refreshed: %s", status)
        return status

    def _test_service(self, service: TranslationService) -> bool:
        """Cheap availability probe, bounded by STATUS_PROBE_TIMEOUT_SECONDS.

        Never issues a real translation (production timeouts are 10-30s with
        retries); see TranslationService.check_health implementations.
        """
        try:
            return bool(service.check_health())
        except Exception as e:
            logger.debug(f"Service {service.service_name} health check failed: {e}")
            return False

# Global instance
auto_translator = AutoTranslator()

def get_auto_translator() -> AutoTranslator:
    """Get the global auto translator instance"""
    return auto_translator

def translate_text(text: str, target_language: str, source_language: str = 'en',
                  service_name: str = None) -> Optional[str]:
    """Convenience function to translate text"""
    return auto_translator.translate_text(text, target_language, source_language, service_name)


def translate_batch(texts: List[str], target_language: str, source_language: str = 'en',
                    service_name: str = None) -> List[Optional[str]]:
    """Convenience function to translate a batch of texts."""
    return auto_translator.translate_batch(texts, target_language, source_language, service_name)

def translate_form_item_auto(label: str, definition: str = None,
                            target_languages: List[str] = None,
                            service_name: str = None) -> Dict[str, Dict[str, str]]:
    """Convenience function to translate form item"""
    return auto_translator.translate_form_item(label, definition, target_languages, service_name)

def translate_section_name_auto(name: str, target_languages: List[str] = None,
                               service_name: str = None) -> Dict[str, str]:
    """Convenience function to translate section name"""
    return auto_translator.translate_section_name(name, target_languages, service_name)

def translate_question_option_auto(option_text: str, target_languages: List[str] = None,
                                  service_name: str = None) -> Dict[str, str]:
    """Convenience function to translate question option"""
    return auto_translator.translate_question_option(option_text, target_languages, service_name)

def translate_page_name_auto(name: str, target_languages: List[str] = None,
                            service_name: str = None) -> Dict[str, str]:
    """Convenience function to translate page name"""
    return auto_translator.translate_page_name(name, target_languages, service_name)

def translate_template_name_auto(name: str, target_languages: List[str] = None,
                               service_name: str = None) -> Dict[str, str]:
    """Convenience function to translate template name"""
    return auto_translator.translate_template_name(name, target_languages, service_name)


def translate_email_template_html_auto(
    html: str,
    target_languages: List[str] = None,
    service_name: str = None,
) -> Dict[str, str]:
    """Translate English email HTML to target languages; preserves Jinja2 syntax."""
    return auto_translator.translate_email_template_html(html, target_languages, service_name)
