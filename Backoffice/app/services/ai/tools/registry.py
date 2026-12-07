"""
AI Tools Registry

Defines all available tools that the AI agent can use.
Includes function signatures, parameter validation, and execution wrappers.
"""

import copy
import hashlib
import logging
import re
import time
import json
from typing import Any, Dict, List, Optional, Callable, Set
from functools import wraps
from collections import defaultdict
from flask import current_app, g, has_request_context
from flask_login import current_user

from app.services.data_retrieval.service import (
    get_indicator_details,
    get_country_info,
    resolve_country,
    get_template_structure,
    get_value_breakdown,
    get_indicator_timeseries,
    get_assignments_for_country,
    get_assignment_indicator_values,
    get_platform_stats,
    get_user_profile,
    get_form_field_value as get_form_field_value_service,
    get_indicator_values_for_all_countries as get_indicator_values_for_all_countries_service,
    get_form_field_values_for_all_countries as get_form_field_values_for_all_countries_service,
)
from plugins.upr.ai.data_retrieval import (
    get_upr_kpi_value as get_upr_kpi_value_service,
    get_upr_kpi_timeseries as get_upr_kpi_timeseries_service,
    get_upr_kpi_values_for_all_countries as get_upr_kpi_values_for_all_countries_service,
)
from plugins.upr.ai.tool_specs import UPR_TOOL_SPECS, UPR_KPI_TOOL_NAMES, UPR_CACHEABLE_TOOLS
from app.services.ai.data.form_retrieval import resolve_indicator_to_primary_id
from app.services.ai.documents.vector_store import AIVectorStore

from app.services.ai.tools._cache import permission_epoch, tool_cache_get, tool_cache_set

logger = logging.getLogger(__name__)

from app.services.ai.tools._utils import (
    log_tool_usage,
    truncate_json_value,
    ToolExecutionError,
    resolve_ai_user_context,
    resolve_source_config,
    apply_document_source_filters,
    split_tool_kw_for_call,
    resolve_indicator_bank_permissions,
    require_indicator_bank_permission,
    INDICATOR_BANK_MGMT_TOOL_NAMES,
)
from app.services.ai.tools._utils import (
    resolve_form_builder_context,
    resolve_form_builder_user,
    resolve_form_template_permissions,
)
from app.services.ai.tools.form_template_specs import FORM_TEMPLATE_TOOL_SPECS
from app.services.ai.tools._query_utils import (
    infer_country_identifier_from_query,
    rewrite_document_search_query,
    resolve_country_search_filters,
)
from plugins.upr.ai.query_detection import query_prefers_upr_documents

_INDICATOR_QUERY_PREAMBLE_RE = re.compile(
    r"^.*?(?:"
    r"closest\s+indicator\s+(?:to|for)"
    r"|indicator\s+(?:closest|most\s+similar|similar)\s+(?:to|for)"
    r"|find\s+(?:me\s+)?(?:an?\s+)?indicator\s+(?:for|to|that\s+matches?)"
    r"|indicator\s+matching"
    r"|most\s+relevant\s+indicator\s+(?:for|to)"
    r"|nearest\s+indicator\s+(?:to|for)"
    r"|which\s+indicator\s+(?:best\s+)?(?:matches?|fits?)"
    r"|search\s+(?:the\s+)?indicator\s+bank\s+for"
    r"|indicator\s+for\s+this\s+concept\s*:"
    r"|indicator\s+to\s+this"
    r")\s*:?\s*",
    re.IGNORECASE | re.DOTALL,
)


def _extract_indicator_search_phrase(query: str) -> str:
    """
    Strip preambles like "what's the closest indicator to:" from a user query
    so that text-aligned and vector search receive just the outcome phrase.

    Only strips when the remainder is long enough to be a meaningful phrase (>= 10 chars).
    If no preamble is found, returns the original query unchanged.
    """
    q = (query or "").strip()
    m = _INDICATOR_QUERY_PREAMBLE_RE.match(q)
    if m:
        remainder = q[m.end():].strip().split("\n", 1)[-1].strip() or q[m.end():].strip()
        if len(remainder) >= 10:
            return remainder
    if "\n" in q:
        last_line = q.rsplit("\n", 1)[-1].strip()
        if len(last_line) >= 10 and len(last_line) < len(q) * 0.8:
            return last_line
    return q


def _plugin_tool_sets() -> list:
    try:
        manager = getattr(current_app, "plugin_manager", None)
        return manager.get_ai_tool_sets() if manager is not None else []
    except Exception:
        return []


def _plugin_tool_names() -> frozenset:
    """Names of the AI tools contributed by loaded plugins (Decision Maker today)."""
    names: set = set()
    for tool_set in _plugin_tool_sets():
        names |= tool_set.names
    return frozenset(names)


def _plugin_tool_specs() -> List[Dict[str, Any]]:
    """Plugin tool specs offered to this request (the plugin decides: active, user may use it)."""
    specs: List[Dict[str, Any]] = []
    for tool_set in _plugin_tool_sets():
        try:
            if tool_set.is_available():
                specs.extend(tool_set.specs)
        except Exception:
            continue
    return specs


def openapi_function_name(tool_def: Dict[str, Any]) -> Optional[str]:
    """Return the ``function.name`` field from an OpenAI-style tool specification dict."""
    try:
        fn = tool_def.get("function") if isinstance(tool_def, dict) else None
        if isinstance(fn, dict):
            return str(fn.get("name") or "").strip() or None
    except Exception:
        pass
    return None


_FORM_WRITE_TOOLS_NEEDING_CONFIRM = frozenset(
    {"create_form_template", "edit_form_template", "translate_form_template"}
)


def _form_template_spec_for_llm(tool_def: Dict[str, Any]) -> Dict[str, Any]:
    """Advertise the shared confirmation_token on write tools (SEC-12)."""
    name = openapi_function_name(tool_def)
    if name not in _FORM_WRITE_TOOLS_NEEDING_CONFIRM:
        return tool_def
    spec = copy.deepcopy(tool_def)
    fn = spec.setdefault("function", {})
    params = fn.setdefault("parameters", {})
    props = params.setdefault("properties", {})
    props.setdefault(
        "confirmation_token",
        {
            "type": "string",
            "description": (
                "Server-issued token from the first call; only valid after the user "
                "confirms in a later message. The first call changes nothing."
            ),
        },
    )
    desc = fn.get("description") or ""
    if "confirmation_token" not in desc:
        fn["description"] = (
            desc.rstrip()
            + " Two-step: first call returns confirmation_token and makes no change; "
            "call again with that token after the user confirms in their NEXT turn."
        )
    return spec


def _filter_indicator_bank_mgmt_tools(tool_defs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove Indicator Bank management tools the current user cannot access."""
    ib_perms = resolve_indicator_bank_permissions()
    view_tools = {
        "get_indicator_usage_stats",
        "browse_indicators",
        "get_indicator_bank_stats",
        "get_indicator_change_history",
    }
    suggest_tools = {"list_indicator_suggestions"}
    allowed_mgmt: Set[str] = set()
    if ib_perms.get("view"):
        allowed_mgmt.update(view_tools)
    if ib_perms.get("suggest"):
        allowed_mgmt.update(suggest_tools)

    filtered: List[Dict[str, Any]] = []
    for td in tool_defs or []:
        name = openapi_function_name(td)
        if name in INDICATOR_BANK_MGMT_TOOL_NAMES and name not in allowed_mgmt:
            continue
        filtered.append(td)
    return filtered


def _form_template_allowed_tools() -> Set[str]:
    """
    Form-builder assistant tools: only exposed when the request carries the
    form-builder panel context AND the user holds the matching RBAC permissions.
    """
    ctx = resolve_form_builder_context()
    if not ctx:
        return set()
    perms = resolve_form_template_permissions()
    allowed: Set[str] = set()
    if perms.get("view"):
        allowed.add("get_form_template_full_structure")
    if perms.get("create"):
        allowed.add("create_form_template")
    if perms.get("edit"):
        allowed.update(
            {"edit_form_template", "translate_form_template", "discard_template_draft"}
        )
    return allowed


def _indicator_bank_mgmt_allowed_tools() -> Set[str]:
    ib_perms = resolve_indicator_bank_permissions()
    allowed: Set[str] = set()
    if ib_perms.get("view"):
        allowed.update(
            {
                "get_indicator_usage_stats",
                "browse_indicators",
                "get_indicator_bank_stats",
                "get_indicator_change_history",
            }
        )
    if ib_perms.get("suggest"):
        allowed.add("list_indicator_suggestions")
    return allowed


def _soft_error_from_result(result: Any) -> Optional[str]:
    """Return the error message when a tool *returned* a failure dict instead of raising.

    Service helpers report failures as ``{"error": ...}`` / ``{"success": False, "error": ...}``;
    those must not be reported as a successful tool call (or cached as one).
    """
    if not isinstance(result, dict) or result.get("success") is True:
        return None
    err = result.get("error")
    if err:
        return str(err)
    if result.get("success") is False:
        return "Tool returned an unsuccessful result."
    return None


def summarize_tool_args(args: Any, kwargs: Any) -> str:
    """Log-safe summary of tool arguments: names, value types/lengths and a short hash.

    Raw kwargs can carry PII, form content or large template drafts (AI-20), so the info
    log only records the *shape* plus a stable hash that lets operators correlate calls.
    """
    try:
        kw = kwargs if isinstance(kwargs, dict) else {}
        shape = {}
        for k in sorted(kw, key=str):
            v = kw[k]
            if isinstance(v, (str, bytes)):
                shape[str(k)] = f"{type(v).__name__}[{len(v)}]"
            elif isinstance(v, (list, tuple, set, dict)):
                shape[str(k)] = f"{type(v).__name__}[{len(v)}]"
            else:
                shape[str(k)] = type(v).__name__
        digest = hashlib.sha256(
            json.dumps(
                {"a": [str(a) for a in (args or ())], "k": {str(k): kw[k] for k in kw}},
                sort_keys=True,
                default=str,
            ).encode("utf-8", "replace")
        ).hexdigest()[:12]
        return f"nargs={len(args or ())} kwargs={shape} hash={digest}"
    except Exception:
        return "unavailable"


def access_fingerprint() -> str:
    """Short hash of the caller's effective data + document access (AI-21 cache key part).

    A change to a user's role, country scope or document principal therefore yields a new
    cache key immediately, even without an explicit epoch bump.
    """
    try:
        from app.services.ai.policies.access_policy import resolve_ai_access_policy

        pol = resolve_ai_access_policy()
        docs = pol.documents
        material = {
            "principal": pol.data.principal,
            "unrestricted": bool(pol.data.unrestricted_countries),
            "countries": sorted(int(c) for c in pol.data.country_ids),
            "level": str(pol.access_level),
            "roles": sorted(str(r) for r in docs.role_tokens),
            "doc_admin": bool(docs.is_document_admin),
            "doc_unrestricted": bool(docs.unrestricted_countries),
            "doc_countries": sorted(int(c) for c in docs.country_ids),
        }
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:16]
    except Exception as exc:
        # Unknown access => unique, never-shared fingerprint so nothing is served from cache.
        logger.debug("access_fingerprint failed: %s", exc)
        return f"nofp-{time.time_ns()}"


def tool_wrapper(func: Callable) -> Callable:
    """Decorator to wrap tool execution with caching, source gating, error handling, and logging."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        tool_name = func.__name__
        call_kwargs, log_kwargs = split_tool_kw_for_call(func, kwargs)

        logger.info("Executing tool: %s %s", tool_name, summarize_tool_args(args, log_kwargs))

        start_time = time.time()
        user_id, user_role, _ = resolve_ai_user_context()
        sources_norm = resolve_source_config()
        fb_active = bool(resolve_form_builder_context())

        try:
            # Form-builder panel: only template tools + indicator search may run.
            if fb_active and tool_name not in _form_template_allowed_tools() and tool_name != "search_indicator_bank":
                raise ToolExecutionError(
                    f"Tool '{tool_name}' is not available in the form-builder assistant."
                )
            cache_enabled = str(current_app.config.get("AI_TOOL_CACHE_ENABLED", True)).lower() == "true"
            ttl_seconds = int(current_app.config.get("AI_TOOL_CACHE_TTL_SECONDS", 300))
            try:
                max_entries = int(current_app.config.get("AI_TOOL_CACHE_MAX_ENTRIES", 2000))
            except Exception:
                max_entries = 2000

            # Enforce source selection for tools that should not run when a source is disabled.
            if sources_norm is not None:
                databank_tools = {
                    "get_indicator_value", "get_indicator_values_for_all_countries",
                    "get_indicator_timeseries", "get_indicator_metadata",
                    "search_indicator_bank",
                    "get_country_information", "get_template_details",
                    "get_user_assignments", "get_assignment_indicator_values",
                    "get_form_field_value", "get_form_field_values_for_all_countries",
                } | set(_plugin_tool_names())
                upr_tools = UPR_KPI_TOOL_NAMES
                # Inside the form-builder panel, indicator resolution must keep working
                # regardless of the user's source toggles.
                if (
                    tool_name in databank_tools
                    and not sources_norm.get("historical", False)
                    and not (fb_active and tool_name == "search_indicator_bank")
                ):
                    raise ToolExecutionError("Databank source is disabled for this chat request.")
                if tool_name in upr_tools and not sources_norm.get("upr_documents", False):
                    raise ToolExecutionError("UPR documents source is disabled for this chat request.")

            cacheable_tools = {
                "get_indicator_value", "get_indicator_values_for_all_countries",
                "get_indicator_timeseries", "get_country_information",
                "get_template_details", "get_user_assignments",
                "get_assignment_indicator_values", "get_system_statistics",
                "get_current_user_info", "get_indicator_metadata",
                "search_indicator_bank",
                "get_indicator_usage_stats", "browse_indicators",
                "get_indicator_bank_stats", "get_indicator_change_history",
                "list_indicator_suggestions",
                "get_form_field_value",
                "get_form_field_values_for_all_countries",
                "search_documents", "search_documents_hybrid",
                "list_documents",
                "search_workflow_docs", "get_workflow_guide",
            } | UPR_CACHEABLE_TOOLS

            cache_key = None
            if cache_enabled and tool_name in cacheable_tools:
                try:
                    cache_kwargs = dict(log_kwargs)
                    if tool_name in {
                        "get_indicator_value", "get_indicator_values_for_all_countries",
                        "get_indicator_timeseries", "get_indicator_metadata",
                    }:
                        raw_ind = cache_kwargs.get("indicator_name")
                        if isinstance(raw_ind, str):
                            ind = raw_ind.strip()
                            if ind:
                                try:
                                    pid = resolve_indicator_to_primary_id(ind)
                                except Exception:
                                    pid = None
                                if pid is not None:
                                    cache_kwargs["indicator_name_raw"] = ind
                                    cache_kwargs["indicator_name"] = f"primary_id:{int(pid)}"
                    cache_key = json.dumps(
                        {
                            "tool": tool_name,
                            "user_id": int(user_id or 0),
                            "role": str(user_role or "public"),
                            "sources": sources_norm,
                            "access": access_fingerprint(),
                            "epoch": permission_epoch(),
                            "kwargs": cache_kwargs,
                        },
                        sort_keys=True,
                        ensure_ascii=True,
                        default=str,
                    )
                except Exception:
                    cache_key = None

            if cache_key:
                cached = tool_cache_get(cache_key)
                if isinstance(cached, dict):
                    logger.info("Tool %s cache hit", tool_name)
                    try:
                        from app.services.ai.runtime.cache_trace import record_ai_cache_event

                        record_ai_cache_event("tool_result_cache", name=tool_name, hit=True)
                    except Exception:
                        pass
                    log_tool_usage(
                        tool_name=tool_name,
                        tool_input=log_kwargs,
                        tool_output=cached,
                        success=bool(cached.get("success", True)),
                        error_message=str(cached.get("error")) if cached.get("error") else None,
                        execution_time_ms=cached.get("execution_time_ms"),
                        user_id=user_id,
                    )
                    cached_out = dict(cached)
                    cached_out["cache_hit"] = True
                    cached_out["cache_source"] = "tool_result_cache"
                    return cached_out

            result = func(*args, **call_kwargs)
            execution_time = (time.time() - start_time) * 1000

            logger.info("Tool %s completed in %.0fms", tool_name, execution_time)
            result_error = _soft_error_from_result(result)
            payload = {
                'success': result_error is None,
                'result': result,
                'execution_time_ms': execution_time,
            }
            if result_error is not None:
                payload['error'] = result_error
                payload['error_type'] = 'ToolResultError'
                logger.warning("Tool %s returned an error result: %s", tool_name, result_error)
            log_tool_usage(
                tool_name=tool_name,
                tool_input=log_kwargs,
                tool_output=payload,
                success=result_error is None,
                error_message=result_error,
                execution_time_ms=execution_time,
                user_id=user_id,
            )
            if cache_key and result_error is None:
                tool_cache_set(cache_key, payload, ttl_seconds=ttl_seconds, max_entries=max_entries)
            return payload
        except ToolExecutionError as e:
            execution_time = (time.time() - start_time) * 1000
            logger.warning("Tool %s raised ToolExecutionError: %s", tool_name, e)
            payload = {
                'success': False,
                'error': str(e),
                'error_type': 'ToolExecutionError',
                'execution_time_ms': execution_time,
            }
            log_tool_usage(
                tool_name=tool_name,
                tool_input=log_kwargs,
                tool_output=payload,
                success=False,
                error_message=str(e),
                execution_time_ms=execution_time,
                user_id=user_id,
            )
            return payload
        except Exception as e:
            execution_time = (time.time() - start_time) * 1000
            logger.error("Tool %s failed: %s", tool_name, e, exc_info=True)
            payload = {
                'success': False,
                'error': 'Tool execution failed.',
                'error_type': type(e).__name__,
            }
            # Expose only the exception *class* of the underlying cause (e.g. OperationalError,
            # QueryCanceled, Timeout) so traces show why without leaking messages/SQL.
            _cause = getattr(e, '__cause__', None) or getattr(e, '__context__', None)
            if _cause is not None:
                payload['error_cause_type'] = type(_cause).__name__
            payload['execution_time_ms'] = execution_time
            log_tool_usage(
                tool_name=tool_name,
                tool_input=log_kwargs,
                tool_output=payload,
                success=False,
                error_message="Tool execution failed.",
                execution_time_ms=execution_time,
                user_id=user_id,
            )
            return payload

    return wrapper


class AIToolsRegistry:
    """
    Registry of all available tools for the AI agent.

    Tools are organized by category:
    - Database query tools: Query structured data
    - Document search tools: Search vectorized documents
    - Analysis tools: Perform calculations and comparisons
    """

    def __init__(self):
        """Initialize the tools registry."""
        self.vector_store = AIVectorStore()

    # ==================== DATABASE QUERY TOOLS ====================

    @tool_wrapper
    def get_indicator_value(
        self,
        country_identifier: str,
        indicator_name: str,
        period: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Get indicator value for a country and optional period.

        Args:
            country_identifier: Country name, ISO3 code, or ID
            indicator_name: Name of the indicator
            period: Optional period filter (e.g., "2023", "FY2023")

        Returns:
            Dictionary with indicator value, breakdown, and metadata
        """
        # Resolve country WITHOUT RBAC gating; RBAC is enforced at the data layer.
        country = resolve_country(country_identifier)
        if not country or not getattr(country, "id", None):
            raise ToolExecutionError(f"Country not found: {country_identifier}")
        country_id = int(country.id)

        # Get value breakdown
        breakdown = get_value_breakdown(
            country_id=country_id,
            indicator_identifier=indicator_name,
            period=period
        )

        return breakdown

    @tool_wrapper
    def get_indicator_timeseries(
        self,
        country_identifier: str,
        indicator_name: str,
        limit_periods: int = 12,
        include_saved: bool = True,
    ) -> Dict[str, Any]:
        """
        Get an indicator time series for a country (best available value per year/period).

        Use for queries like:
        - "volunteers in Syria over time"
        - "trend of branches in Kenya by year"

        Returns one point per year so the UI can render a line chart.
        """
        country = resolve_country(country_identifier)
        if not country or not getattr(country, "id", None):
            raise ToolExecutionError(f"Country not found: {country_identifier}")
        return get_indicator_timeseries(
            country_id=int(country.id),
            indicator_identifier=indicator_name,
            limit_periods=int(limit_periods or 12),
            include_saved=bool(include_saved),
        )

    @tool_wrapper
    def get_country_information(self, country_identifier: str) -> Dict[str, Any]:
        """
        Get comprehensive information about a country.

        Args:
            country_identifier: Country name, ISO3 code, or ID

        Returns:
            Dictionary with country details, assignments, and statistics
        """
        return get_country_info(country_identifier)

    @tool_wrapper
    def get_template_details(self, template_identifier: str) -> Dict[str, Any]:
        """
        Get details about a form template structure.

        Args:
            template_identifier: Template ID or name

        Returns:
            Dictionary with template structure and metadata
        """
        return get_template_structure(template_identifier)

    @tool_wrapper
    def get_user_assignments(
        self,
        country_identifier: str,
        status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Get assignments for a country.

        Args:
            country_identifier: Country name, ISO3 code, or ID
            status: Optional status filter ('pending', 'submitted', etc.)

        Returns:
            List of assignments
        """
        country_info = get_country_info(country_identifier)
        if 'error' in country_info:
            err = str(country_info.get("error") or "").strip() or "Country lookup failed"
            if err.lower().startswith("country not found"):
                raise ToolExecutionError(f"Country not found: {country_identifier}")
            raise ToolExecutionError(err)

        country_id = country_info['country']['id']

        return get_assignments_for_country(
            country_id=country_id,
            status_filter=status
        )

    @tool_wrapper
    def get_assignment_indicator_values(
        self,
        country_identifier: str,
        template_identifier: str,
        period: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get reported indicator values for an assignment (country + template + period).

        Use for questions like "FDRS 2024 Syria indicators" or "what values did Syria report for FDRS 2024".
        Returns the list of indicators and their submitted (or saved) values for that assignment.
        Do NOT use search_documents for this — use this tool and get_template_details / get_user_assignments.
        """
        return get_assignment_indicator_values(
            country_identifier=country_identifier,
            template_identifier=template_identifier,
            period=period,
        )

    @tool_wrapper
    def get_system_statistics(self) -> Dict[str, Any]:
        """
        Get platform-wide statistics.

        Returns:
            Dictionary with platform statistics
        """
        return get_platform_stats(user_scoped=True)

    @tool_wrapper
    def get_current_user_info(self) -> Dict[str, Any]:
        """
        Get information about the current user.

        Returns:
            Dictionary with user profile and permissions
        """
        return get_user_profile()

    @tool_wrapper
    def get_indicator_metadata(self, indicator_name: str) -> Dict[str, Any]:
        """
        Get metadata about an indicator (definition, unit, sectors, etc.).

        Args:
            indicator_name: Name of the indicator

        Returns:
            Dictionary with indicator details
        """
        details = get_indicator_details(indicator_name)
        if not details:
            raise ToolExecutionError(f"Indicator not found: {indicator_name}")
        return details

    @tool_wrapper
    def search_indicator_bank(self, query: str, top_k: int = 5) -> Dict[str, Any]:
        """
        Find Indicator Bank definitions most similar to a free-text description (vector search).

        Use when the user asks for the closest/nearest indicator to an outcome phrase or concept,
        not for a country's reported value (use get_indicator_value for values).
        """
        from app.services.indicators.resolution_service import IndicatorResolutionService

        qtext = (query or "").strip()
        if not qtext:
            raise ToolExecutionError("query is required")
        try:
            tk = int(top_k)
        except (ValueError, TypeError):
            tk = 5
        tk = max(1, min(int(tk), 10))

        # Strip preambles so text-aligned and vector search receive just the outcome phrase.
        search_phrase = _extract_indicator_search_phrase(qtext)

        svc = IndicatorResolutionService()
        matches: List[Dict[str, Any]] = []
        seen_ids: set = set()

        # Text-aligned lookup first: exact bank names must win over semantic neighbours.
        try:
            from app.services.data_retrieval.shared import find_indicator_bank_text_aligned

            for ind, match_kind, score in find_indicator_bank_text_aligned(search_phrase, limit=tk):
                if int(ind.id) in seen_ids:
                    continue
                defn = (getattr(ind, "definition", None) or "") or ""
                matches.append(
                    {
                        "id": int(ind.id),
                        "name": ind.name or "",
                        "definition": (defn[:300] + ("…" if len(defn) > 300 else "")),
                        "unit": (ind.unit or "") if getattr(ind, "unit", None) else "",
                        "similarity_score": round(float(score), 4),
                        "match_kind": match_kind,
                    }
                )
                seen_ids.add(int(ind.id))
        except Exception as _align_err:
            logger.debug("search_indicator_bank text-aligned lookup failed: %s", _align_err)

        if not svc.has_embeddings():
            if matches:
                return {"matches": matches, "query": qtext, "count": len(matches)}
            return {
                "matches": [],
                "query": qtext,
                "count": 0,
                "message": (
                    "Indicator Bank semantic search is unavailable: no embeddings found. "
                    "Run indicator embedding sync in admin or set AI_INDICATOR_RESOLUTION_METHOD to build embeddings."
                ),
            }

        results = svc.resolve(search_phrase, top_k=tk)
        for ind, sim in results or []:
            if int(ind.id) in seen_ids:
                continue
            defn = (getattr(ind, "definition", None) or "") or ""
            matches.append(
                {
                    "id": int(ind.id),
                    "name": ind.name or "",
                    "definition": (defn[:300] + ("…" if len(defn) > 300 else "")),
                    "unit": (ind.unit or "") if getattr(ind, "unit", None) else "",
                    "similarity_score": round(float(sim), 4),
                }
            )
            seen_ids.add(int(ind.id))

        # Short-query keyword fallback only (long queries are covered by text-aligned search).
        if len(search_phrase) < 40:
            try:
                from app.services.data_retrieval.shared import get_indicator_candidates_by_keyword
                keyword_hits = get_indicator_candidates_by_keyword(qtext, limit=tk)
                for ind in keyword_hits:
                    if int(ind.id) not in seen_ids and not getattr(ind, "archived", False):
                        defn = (getattr(ind, "definition", None) or "") or ""
                        matches.append(
                            {
                                "id": int(ind.id),
                                "name": ind.name or "",
                                "definition": (defn[:300] + ("…" if len(defn) > 300 else "")),
                                "unit": (ind.unit or "") if getattr(ind, "unit", None) else "",
                                "similarity_score": "text",
                            }
                        )
                        seen_ids.add(int(ind.id))
            except Exception as _kw_err:
                logger.debug("search_indicator_bank keyword complement failed: %s", _kw_err)

        out: Dict[str, Any] = {
            "matches": matches,
            "query": qtext,
            "search_phrase": search_phrase if search_phrase != qtext else None,
            "count": len(matches),
        }
        if not matches:
            out["message"] = (
                "No Indicator Bank rows returned for this query. Try rephrasing or check that indicators are embedded."
            )
        return out

    @tool_wrapper
    def get_indicator_usage_stats(self, indicator_name: str) -> Dict[str, Any]:
        """
        Get form/template usage and reporting reach for a specific Indicator Bank row.

        Requires admin.indicator_bank.view. Use when asked how many forms or templates
        use an indicator, or how widely it has been reported.
        """
        from app.services.ai.tools._indicator_bank_mgmt import (
            get_indicator_usage_details,
            resolve_indicator_by_name,
        )

        require_indicator_bank_permission("admin.indicator_bank.view")
        ident = (indicator_name or "").strip()
        if not ident:
            raise ToolExecutionError("indicator_name is required")
        ind = resolve_indicator_by_name(ident)
        if not ind:
            raise ToolExecutionError(f"Indicator not found: {indicator_name}")
        details = get_indicator_usage_details(int(ind.id))
        if not details:
            raise ToolExecutionError(f"Could not load usage stats for: {indicator_name}")
        return details

    @tool_wrapper
    def browse_indicators(
        self,
        sector: Optional[str] = None,
        type: Optional[str] = None,
        archived: Optional[bool] = False,
        has_no_usage: bool = False,
        has_no_definition: bool = False,
        search: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """
        Browse/filter the Indicator Bank catalog (metadata only).

        Requires admin.indicator_bank.view. Use for unused indicators, missing definitions,
        or sector/type filtered lists.
        """
        from app.services.ai.tools._indicator_bank_mgmt import query_indicators_filtered

        require_indicator_bank_permission("admin.indicator_bank.view")
        return query_indicators_filtered(
            sector=sector,
            type_=type,
            archived=archived,
            has_no_usage=bool(has_no_usage),
            has_no_definition=bool(has_no_definition),
            search=search,
            limit=limit,
            offset=offset,
        )

    @tool_wrapper
    def get_indicator_bank_stats(self) -> Dict[str, Any]:
        """
        High-level Indicator Bank health statistics (counts by type, sector, orphans).

        Requires admin.indicator_bank.view.
        """
        from app.services.ai.tools._indicator_bank_mgmt import get_indicator_bank_aggregate_stats

        require_indicator_bank_permission("admin.indicator_bank.view")
        return get_indicator_bank_aggregate_stats()

    @tool_wrapper
    def get_indicator_change_history(
        self,
        indicator_name: str,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """
        Audit trail for changes to one indicator (who changed what and when).

        Requires admin.indicator_bank.view.
        """
        from app.services.ai.tools._indicator_bank_mgmt import (
            get_indicator_change_history_rows,
            resolve_indicator_by_name,
        )

        require_indicator_bank_permission("admin.indicator_bank.view")
        ident = (indicator_name or "").strip()
        if not ident:
            raise ToolExecutionError("indicator_name is required")
        ind = resolve_indicator_by_name(ident)
        if not ind:
            raise ToolExecutionError(f"Indicator not found: {indicator_name}")
        try:
            lim = int(limit)
        except (ValueError, TypeError):
            lim = 10
        lim = max(1, min(lim, 50))
        history = get_indicator_change_history_rows(int(ind.id), limit=lim)
        return {
            "indicator_id": int(ind.id),
            "indicator": ind.name or "",
            "history": history,
            "count": len(history),
        }

    @tool_wrapper
    def list_indicator_suggestions(
        self,
        status: str = "pending",
        limit: int = 20,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """
        List indicator suggestions submitted for review (corrections, new indicators, etc.).

        Requires admin.indicator_bank.suggestions.review.
        """
        from app.services.ai.tools._indicator_bank_mgmt import list_indicator_suggestion_rows

        require_indicator_bank_permission("admin.indicator_bank.suggestions.review")
        return list_indicator_suggestion_rows(status=status, limit=limit, offset=offset)

    @tool_wrapper
    def get_form_field_value(
        self,
        country_identifier: str,
        field_label_or_name: str,
        period: Optional[str] = None,
        assignment_period: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Get value(s) for a form field (section or matrix) for a country.

        Use for "People to be reached by Bangladesh in 2027". Matches by SECTION name (e.g. "People to be reached")
        or ITEM label (e.g. "Longer term programmes"). period filters the MATRIX ROW (e.g. 2027), not the assignment
        period. Optionally pass assignment_period (e.g. "2025") to restrict to that assignment.

        Args:
            country_identifier: Country name (e.g. 'Bangladesh'), ISO3 (e.g. 'BGD'), or ID
            field_label_or_name: Section name or form item label (e.g. 'people to be reached', 'Longer term programmes')
            period: Matrix row/key filter (e.g. '2027') — which row of the matrix to sum, NOT assignment period
            assignment_period: Optional assignment period (e.g. '2025') to restrict which submission(s)

        Returns:
            Dict with success, field_label, section_label, country, period, total, breakdown, data_status, notes, debug
        """
        return get_form_field_value_service(
            country_identifier=country_identifier,
            field_label_or_name=field_label_or_name,
            period=period,
            assignment_period=assignment_period,
        )

    def _decision_tool(self, name: str, **kwargs: Any) -> Dict[str, Any]:
        kwargs.pop("_progress_callback", None)
        for tool_set in _plugin_tool_sets():
            function = tool_set.functions.get(name)
            if function is not None:
                return function(**kwargs)
        raise KeyError(f"No plugin provides the AI tool {name!r}")

    @tool_wrapper
    def list_decisions(self, **kwargs: Any) -> Dict[str, Any]:
        """List Decision Maker decisions the user may see (IFRC plugin)."""
        return self._decision_tool("list_decisions", **kwargs)

    @tool_wrapper
    def get_decision_definition(self, decision_id: str, **kwargs: Any) -> Dict[str, Any]:
        """Definition, metrics, rules and methodology of one decision."""
        return self._decision_tool("get_decision_definition", decision_id=decision_id, **kwargs)

    @tool_wrapper
    def get_decision_summary(self, decision_id: str, **kwargs: Any) -> Dict[str, Any]:
        """Evidence summary for one decision."""
        return self._decision_tool("get_decision_summary", decision_id=decision_id, **kwargs)

    @tool_wrapper
    def get_decision_metrics(self, decision_id: str, **kwargs: Any) -> Dict[str, Any]:
        """Metric values for one decision, optionally grouped."""
        return self._decision_tool("get_decision_metrics", decision_id=decision_id, **kwargs)

    @tool_wrapper
    def get_decision_flags(self, decision_id: str, **kwargs: Any) -> Dict[str, Any]:
        """Rule-based attention flags for one decision."""
        return self._decision_tool("get_decision_flags", decision_id=decision_id, **kwargs)

    @tool_wrapper
    def get_flag_evidence(self, flag_id: str, **kwargs: Any) -> Dict[str, Any]:
        """One flag with its rule and evidence records."""
        return self._decision_tool("get_flag_evidence", flag_id=flag_id, **kwargs)

    @tool_wrapper
    def get_source_record(self, reference: str, **kwargs: Any) -> Dict[str, Any]:
        """One evidence or submission source record."""
        return self._decision_tool("get_source_record", reference=reference, **kwargs)

    @tool_wrapper
    def get_upr_kpi_value(
        self,
        country_identifier: str,
        metric: str,
        year: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Get UPR-extracted KPI values (branches/local units/volunteers/staff) from document chunk metadata.

        This is a deterministic metadata lookup (does not require vector search).
        Use it for questions like:
        - "Number of branches in Syria"
        - "How many volunteers does Afghanistan have?"
        - "How many volunteers did Afghanistan report in the 2023 Unified Plan?" (pass year=2023)
        """
        prefer_year: Optional[int] = None
        if year is not None:
            try:
                prefer_year = int(year)
            except (TypeError, ValueError):
                prefer_year = None
        return get_upr_kpi_value_service(country_identifier=country_identifier, metric=metric, prefer_year=prefer_year)

    @tool_wrapper
    def get_upr_kpi_timeseries(
        self,
        country_identifier: str,
        metric: str,
    ) -> Dict[str, Any]:
        """
        Get UPR KPI time series (best value per document-year) for ONE country from document metadata.

        Use for queries like:
        - "volunteers in Syria over time (from documents)"
        - "trend of branches in Kenya by year"
        when UPR/document sources are enabled and the user asks for a trend or time series.

        Returns one point per document-year so the UI can render a line chart.
        """
        return get_upr_kpi_timeseries_service(country_identifier=country_identifier, metric=metric)

    @tool_wrapper
    def get_upr_kpi_values_for_all_countries(self, metric: str, **kwargs: Any) -> Dict[str, Any]:
        """
        Get UPR KPI values (branches, local_units, volunteers, staff) for ALL user-accessible
        countries in one call. Use for "volunteers for all countries", "list branches by country",
        "table of staff by country", etc. Returns one row per country that has data.

        Prefer this over calling get_upr_kpi_value 192 times. For single-country questions use
        get_upr_kpi_value instead.
        """
        kwargs.pop("_progress_callback", None)  # executor may pass it; we don't use it
        return get_upr_kpi_values_for_all_countries_service(metric=metric)

    @tool_wrapper
    def get_indicator_values_for_all_countries(
        self,
        indicator_name: str,
        period: Optional[str] = None,
        min_value: Optional[float] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Get indicator values for ALL user-accessible countries in one call. Use for "volunteers
        for all countries", "list indicator X by country", "table of [indicator] for every country", etc.
        Returns one row per country that has a value (from the databank / Indicator Bank).

        When the user asks for countries above a threshold (e.g. "more than 10000 volunteers"),
        pass min_value so the backend returns only qualifying rows (e.g. min_value=10001 for "more than 10000").
        Then you only need to display every row in the response — no filtering in your answer.

        Prefer this over calling get_indicator_value 192 times. For single-country questions use
        get_indicator_value instead. For UPR metrics (branches, volunteers, staff, local_units)
        also use get_upr_kpi_values_for_all_countries when you need document-extracted values.
        """
        on_progress = kwargs.pop("_progress_callback", None)
        max_countries = int(current_app.config.get("AI_INDICATOR_MAX_COUNTRIES", 250))
        return get_indicator_values_for_all_countries_service(
            indicator_name=indicator_name,
            period=period,
            max_countries=max_countries,
            min_value=min_value,
            on_progress=on_progress,
        )

    @tool_wrapper
    def get_form_field_values_for_all_countries(
        self,
        field_label_or_name: str,
        template_identifier: Optional[str] = None,
        assignment_period: Optional[str] = None,
        matrix_row_filter: Optional[str] = None,
        min_total: Optional[float] = None,
        matrix_share_rows: Optional[List[str]] = None,
        matrix_share_column: Optional[str] = None,
        min_share_pct: Optional[float] = None,
        share_match: Optional[str] = None,
        denominator_kpi_code: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Cross-country form field / matrix values by item label or section name.

        Use for bulk matrix analysis across countries. Pass matrix_share_rows and min_share_pct
        for share/threshold questions (e.g. countries where home government >= 75% of income).
        NOT for Indicator Bank named indicators.
        """
        on_progress = kwargs.pop("_progress_callback", None)
        max_countries = int(current_app.config.get("AI_INDICATOR_MAX_COUNTRIES", 250))
        return get_form_field_values_for_all_countries_service(
            field_label_or_name=field_label_or_name,
            template_identifier=template_identifier,
            assignment_period=assignment_period,
            matrix_row_filter=matrix_row_filter,
            min_total=min_total,
            matrix_share_rows=matrix_share_rows,
            matrix_share_column=matrix_share_column,
            min_share_pct=min_share_pct,
            share_match=share_match or "any",
            denominator_kpi_code=denominator_kpi_code,
            max_countries=max_countries,
            on_progress=on_progress,
        )

    # ==================== DOCUMENT SEARCH TOOLS ====================

    @tool_wrapper
    def list_documents(
        self,
        query: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
        status: Optional[str] = None,
        file_type: Optional[str] = None,
        country_identifier: Optional[str] = None,
        document_category: Optional[str] = None,
        year: Optional[int] = None,
        include_metadata: bool = False,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        List public knowledge-base documents by metadata.

        Calls the same inventory as GET /public/documents/catalog. Use for which
        documents exist (Unified Plans, annual reports, DREF, appeals, situation
        reports). Use search_documents to read document text.
        """
        kwargs.pop("_progress_callback", None)  # executor may pass it; we don't use it
        del include_metadata  # The catalog returns titles, types, dates, and links only.

        from app.services.ai.documents.emergency_catalogue import EMERGENCY_CATEGORY_VALUES
        from app.services.public.document_service import catalog_public_documents

        country_hint = (country_identifier or "").strip() or None
        country_id = None
        country_name = None
        if country_hint:
            try:
                country = resolve_country(country_hint)
                if country and getattr(country, "id", None):
                    country_id = int(country.id)
                else:
                    country_name = country_hint
            except Exception as e:
                logger.debug("country filter failed: %s", e)
                country_name = country_hint

        catalog_year = int(year) if year else None
        payload = catalog_public_documents(
            document_type=(document_category or "").strip(),
            q=(query or "").strip(),
            year=catalog_year,
            country_id=country_id,
            country_name=country_name,
            file_type=(file_type or "").strip(),
            include_documents=True,
        )

        rows: List[Dict[str, Any]] = []
        for bucket in payload.get("by_country") or []:
            if not isinstance(bucket, dict):
                continue
            place = (bucket.get("country") or "").strip()
            for entry in bucket.get("documents") or []:
                if not isinstance(entry, dict):
                    continue
                doc_type = entry.get("document_type") or ""
                row = {
                    "title": entry.get("document_title"),
                    "filename": entry.get("filename"),
                    "document_category": doc_type,
                    "document_date": entry.get("document_date"),
                    "document_url": entry.get("document_url") or entry.get("download_url"),
                    "country_name": place or (entry.get("countries") or [None])[0],
                    "country_iso3": entry.get("country_iso3"),
                    "country_region": entry.get("country_region"),
                    "public_id": entry.get("document_id"),
                }
                if doc_type in EMERGENCY_CATEGORY_VALUES:
                    row["operation_kind"] = doc_type
                if doc_type == "unified_plan" and entry.get("year"):
                    row["plan_year"] = entry.get("year")
                countries = entry.get("countries") or []
                if isinstance(countries, list) and len(countries) > 1:
                    row["countries"] = [{"name": name} for name in countries if name]
                rows.append(row)

        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        total = int(payload.get("total_documents") or len(rows))
        page = rows[offset:offset + limit]
        applied = payload.get("filters_applied") or {}
        match = applied.get("document_type")
        result: Dict[str, Any] = {
            "source": "public_documents_catalog",
            "total": total,
            "limit": limit,
            "offset": offset,
            "documents": page,
            "by_type": payload.get("by_type") or {},
            "countries_count": payload.get("countries_count"),
            "notes": payload.get("notes") or [],
        }
        if match and match != "all":
            result["match"] = "emergency_operations" if match == "emergency" else match
        if status and str(status).strip().lower() not in ("", "completed"):
            result["notes"] = list(result["notes"]) + [
                "The public catalog includes completed documents only."
            ]
        return result

    @tool_wrapper
    def analyze_unified_plans_focus_areas(
        self,
        areas: Optional[List[str]] = None,
        limit: int = 500,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Analyze Unified Plan documents and classify which plans mention focus areas.

        Returns per-plan flags, counts by area, and summary metadata in one deterministic pass.
        """
        kwargs.pop("_progress_callback", None)

        from plugins.upr.ai.focus_area_analysis import run_analyze_unified_plans_focus_areas

        return run_analyze_unified_plans_focus_areas(areas=areas, limit=limit)

    def _hybrid_search_with_retry(self, **search_kwargs: Any) -> List[Dict[str, Any]]:
        """Run vector_store.hybrid_search, retrying transient VectorStoreError.

        Vector/DB failures (connection drops, statement timeouts, cold starts) are usually
        transient; a failed attempt also leaves the SQLAlchemy session in a bad state, so
        roll back between attempts. The last error is re-raised unchanged.
        """
        from app.services.ai.documents.vector_store import VectorStoreError
        from app.extensions import db

        try:
            attempts = max(1, int(current_app.config.get("AI_VECTOR_SEARCH_MAX_ATTEMPTS", 3)))
            base_delay = float(current_app.config.get("AI_VECTOR_SEARCH_RETRY_DELAY_SEC", 0.75))
        except (TypeError, ValueError):
            attempts, base_delay = 3, 0.75

        last_exc: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                return self.vector_store.hybrid_search(**search_kwargs)
            except VectorStoreError as exc:
                last_exc = exc
                cause = exc.__cause__ or exc.__context__
                logger.warning(
                    "Vector search attempt %d/%d failed: %s (cause: %s: %s)",
                    attempt, attempts, exc,
                    type(cause).__name__ if cause else "n/a", cause,
                )
                try:
                    db.session.rollback()
                except Exception as rb_err:
                    logger.debug("Vector search retry: rollback failed: %s", rb_err)
                if attempt < attempts:
                    time.sleep(base_delay * attempt)
        assert last_exc is not None
        raise last_exc

    @tool_wrapper
    def search_documents(
        self,
        query: str,
        top_k: int = 5,
        document_type: Optional[str] = None,
        country_identifier: Optional[str] = None,
        return_all_countries: bool = False,
        offset: int = 0,
        limit: Optional[int] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Search documents using hybrid search (vector + keyword).
        Returns full chunk content so the LLM can read and decide; supports pagination via offset/limit.

        Args:
            query: Search query
            top_k: Number of results to return (1-20 normally; up to config limit when return_all_countries=True)
            document_type: Optional file type filter ('pdf', 'docx', etc.)
            country_identifier: Optional country filter (country name, ISO3, or ID). Ignored if return_all_countries=True.
            return_all_countries: If True, do NOT filter by country and allow higher top_k for list-style queries.
            offset: For pagination: skip this many chunks (use with limit to fetch all in batches).
            limit: For pagination: return at most this many chunks per call. When return_all_countries=True,
                   use limit (e.g. 100) and call again with offset=offset+limit until you have total_count.

        Returns:
            Dict with success, result (list of chunks with full content), total_count, offset, limit.
        """
        on_progress = kwargs.pop("_progress_callback", None)  # optional detail-only progress callback
        last_progress_msg: str | None = None
        def _emit_progress(msg: str) -> None:
            nonlocal last_progress_msg
            if not callable(on_progress):
                return
            s = (msg or "").strip()
            if not s:
                return
            if last_progress_msg == s:
                return
            last_progress_msg = s
            try:
                on_progress(s)
            except Exception as e:
                logger.debug("_emit_progress failed: %s", e)
                return

        max_default = 20
        max_list = int(current_app.config.get("AI_DOCUMENT_SEARCH_MAX_TOP_K_LIST", 500))
        batch_size = int(current_app.config.get("AI_SEARCH_DOCUMENTS_BATCH_SIZE", 100))
        if return_all_countries:
            top_k = max(1, int(max_list))
            if limit is None:
                limit = batch_size  # default batching so LLM can request all pages
        else:
            top_k = max(1, min(top_k, max_default))
            if limit is None:
                limit = top_k

        filters = {}
        if document_type:
            filters['file_type'] = document_type

        sources_cfg = resolve_source_config()
        if not apply_document_source_filters(filters, sources_cfg, query=query):
            return {"success": True, "result": [], "total_count": 0, "offset": 0, "limit": limit or 100}

        if not return_all_countries:
            country_hint = (country_identifier or "").strip() or infer_country_identifier_from_query(query)
            resolve_country_search_filters(country_hint, filters)

        user_id, user_role, _ = resolve_ai_user_context()

        # Default to hybrid search for better lexical + semantic matching.
        rewritten = None
        try:
            if current_app.config.get("AI_DOCUMENT_SEARCH_SANITIZE_QUERY", True):
                rewritten = rewrite_document_search_query(query)
        except Exception as e:
            logger.debug("rewrite_document_search_query failed: %s", e)
            rewritten = None

        vector_query = (rewritten or {}).get("vector_query") if isinstance(rewritten, dict) else None
        keyword_query = (rewritten or {}).get("keyword_query") if isinstance(rewritten, dict) else None
        vector_query = (vector_query or "").strip() or query
        keyword_query = (keyword_query or "").strip() or query

        # Pagination cache: key by (query, filters) so offset>0 can reuse the same result set
        cache_key = None
        if has_request_context() and offset > 0:
            try:
                cache_key = json.dumps({"q": query, "f": sorted((k, str(v)) for k, v in filters.items())}, sort_keys=True)
                cached = getattr(g, "ai_search_documents_cache", None)
                if isinstance(cached, dict) and cached.get("key") == cache_key and isinstance(cached.get("results"), list):
                    full_results = cached["results"]
                    total_count = len(full_results)
                    chunk_slice = full_results[offset : offset + limit]
                    try:
                        from app.services.ai.runtime.cache_trace import record_ai_cache_event

                        record_ai_cache_event(
                            "search_documents_pagination",
                            name="search_documents",
                            hit=True,
                            detail={"offset": offset, "limit": limit},
                        )
                    except Exception:
                        pass
                    return {
                        "success": True,
                        "result": chunk_slice,
                        "total_count": total_count,
                        "offset": offset,
                        "limit": limit,
                        "execution_time_ms": 0,
                    }
            except Exception as e:
                logger.debug("cache lookup failed: %s", e)

        _emit_progress(f"Retrieving up to {int(top_k)} matches…")

        results = self._hybrid_search_with_retry(
            query_text=query,
            vector_query_text=vector_query,
            keyword_query_text=keyword_query,
            top_k=top_k,
            filters=filters,
            user_id=user_id,
            user_role=user_role,
        )

        results = results or []

        # Score-based filtering: drop chunks below relevance threshold.
        # Uses both a fixed floor and an adaptive cutoff relative to the top score,
        # so low-similarity noise is pruned even when the embedding model produces
        # high baseline similarities.
        if return_all_countries and results:
            floor = float(current_app.config.get("AI_DOCUMENT_SEARCH_MIN_SCORE", 0.3))
            ratio = float(current_app.config.get("AI_DOCUMENT_SEARCH_MIN_SCORE_RATIO", 0.45))
            top_score = max(r.get("combined_score", 0) for r in results)
            adaptive = top_score * ratio if top_score > 0 else 0
            threshold = max(floor, adaptive)
            before = len(results)
            results = [r for r in results if r.get("combined_score", 0) >= threshold]
            if len(results) < before:
                logger.info(
                    "Score filter (floor=%.2f, adaptive=%.2f→threshold=%.2f): %d → %d chunks",
                    floor, adaptive, threshold, before, len(results),
                )
        try:
            doc_ids = []
            for r in results:
                did = r.get("document_id")
                if did is not None and did not in doc_ids:
                    doc_ids.append(did)
            num_chunks = len(results)
            num_docs = len(doc_ids)
            logger.info(
                "Document search result: chunks=%d distinct_documents=%d top_k_requested=%s return_all_countries=%s",
                num_chunks, num_docs, top_k, return_all_countries,
            )
            _emit_progress(f"Found {num_chunks} chunks across {num_docs} document(s).")
            total_docs = len(doc_ids)
            if total_docs >= 25:
                for i in range(total_docs):
                    if i == 0 or (i + 1) % 10 == 0 or i == total_docs - 1:
                        _emit_progress(f"Processing documents: {i + 1}/{total_docs}")
        except Exception as e:
            logger.debug("document processing progress failed: %s", e)

        # Add document_url so the agent can hyperlink citations (direct download)
        for r in results:
            doc_id = r.get('document_id')
            if doc_id is not None:
                r['document_url'] = f'/api/ai/documents/{int(doc_id)}/download'
            else:
                r['document_url'] = None

        # Cache full result for pagination (same request only)
        if has_request_context() and limit is not None and len(results) > limit:
            if cache_key is None:
                try:
                    cache_key = json.dumps({"q": query, "f": sorted((k, str(v)) for k, v in filters.items())}, sort_keys=True)
                except Exception as e:
                    logger.debug("cache_key json.dumps failed: %s", e)
                    cache_key = ""
            if cache_key:
                g.ai_search_documents_cache = {"key": cache_key, "results": results}

        total_count = len(results)
        chunk_slice = results[offset : offset + limit]
        return {
            "success": True,
            "result": chunk_slice,
            "total_count": total_count,
            "offset": offset,
            "limit": limit,
        }

    @tool_wrapper
    def search_documents_hybrid(
        self,
        query: str,
        top_k: int = 5,
        document_type: Optional[str] = None,
        country_identifier: Optional[str] = None,
        **kwargs: Any,
    ) -> List[Dict[str, Any]]:
        """
        Search documents using hybrid search (vector + keyword).

        Better for queries with specific terms or technical vocabulary.

        Args:
            query: Search query
            top_k: Number of results to return (1-20)
            document_type: Optional file type filter
            country_identifier: Optional country filter (country name, ISO3, or ID)

        Returns:
            List of matching document chunks with combined scores
        """
        kwargs.pop("_progress_callback", None)
        top_k = max(1, min(top_k, 20))

        filters = {}
        if document_type:
            filters['file_type'] = document_type

        sources_cfg = resolve_source_config()
        if not apply_document_source_filters(filters, sources_cfg, query=query):
            return []

        country_hint = (country_identifier or "").strip() or infer_country_identifier_from_query(query)
        resolve_country_search_filters(country_hint, filters)

        user_id, user_role, _ = resolve_ai_user_context()

        rewritten = None
        try:
            if current_app.config.get("AI_DOCUMENT_SEARCH_SANITIZE_QUERY", True):
                rewritten = rewrite_document_search_query(query)
        except Exception as e:
            logger.debug("rewrite_document_search_query failed: %s", e)
            rewritten = None
        vector_query = (rewritten or {}).get("vector_query") if isinstance(rewritten, dict) else None
        keyword_query = (rewritten or {}).get("keyword_query") if isinstance(rewritten, dict) else None
        vector_query = (vector_query or "").strip() or query
        keyword_query = (keyword_query or "").strip() or query

        # Multi-step retrieval for complex/comparative queries
        multistep_enabled = current_app.config.get("AI_MULTISTEP_RETRIEVAL_ENABLED", True)
        if multistep_enabled:
            try:
                from app.services.ai.documents.multistep_retrieval import is_decomposable_query, MultiStepRetriever
                if is_decomposable_query(query):
                    logger.debug("Multi-step retrieval activated for query: %r", query[:80])
                    _retriever = MultiStepRetriever()
                    results, _sqs = _retriever.retrieve(
                        query,
                        filters=filters,
                        user_id=user_id,
                        user_role=user_role,
                        top_k=top_k,
                    )
                else:
                    results = self._hybrid_search_with_retry(
                        query_text=query,
                        vector_query_text=vector_query,
                        keyword_query_text=keyword_query,
                        top_k=top_k,
                        filters=filters,
                        user_id=user_id,
                        user_role=user_role,
                    )
            except Exception as _msr_err:
                logger.warning("Multi-step retrieval error, falling back: %s", _msr_err)
                results = self._hybrid_search_with_retry(
                    query_text=query,
                    vector_query_text=vector_query,
                    keyword_query_text=keyword_query,
                    top_k=top_k,
                    filters=filters,
                    user_id=user_id,
                    user_role=user_role,
                )
        else:
            results = self._hybrid_search_with_retry(
                query_text=query,
                vector_query_text=vector_query,
                keyword_query_text=keyword_query,
                top_k=top_k,
                filters=filters,
                user_id=user_id,
                user_role=user_role,
            )
        doc_ids_hybrid = []
        for r in results or []:
            did = r.get("document_id")
            if did is not None and did not in doc_ids_hybrid:
                doc_ids_hybrid.append(did)
        logger.info(
            "Document search (hybrid) result: chunks=%d distinct_documents=%d top_k=%s",
            len(results or []), len(doc_ids_hybrid), top_k,
        )
        # Add document_url so the agent can hyperlink citations (direct download)
        for r in results or []:
            doc_id = r.get('document_id')
            if doc_id is not None:
                r['document_url'] = f'/api/ai/documents/{int(doc_id)}/download'
            else:
                r['document_url'] = None
        return results

    # ==================== WORKFLOW SEARCH TOOLS ====================

    @tool_wrapper
    def search_workflow_docs(
        self,
        query: str,
        top_k: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Search workflow documentation for how-to guides and tutorials.

        Use this tool when users ask:
        - "How do I add a user?"
        - "How to create a template?"
        - "What are the steps for submitting data?"
        - "What does Original vs Current mean in a matrix tooltip?"
        - "Guide me through [workflow]"

        Args:
            query: Search query about a workflow or process
            top_k: Number of results to return (1-10)

        Returns:
            List of matching workflow documents with steps and tour configs
        """
        from app.services.documentation.workflow_docs_service import WorkflowDocsService

        top_k = max(1, min(top_k, 10))

        # Get user access level for filtering
        from app.services.organization.authorization_service import AuthorizationService
        user_role = AuthorizationService.access_level(current_user) if current_user.is_authenticated else 'public'

        service = WorkflowDocsService()

        # First try keyword-based search
        workflows = service.search_workflows(query, role=user_role)

        results = []
        for workflow in workflows[:top_k]:
            results.append({
                'workflow_id': workflow.id,
                'title': workflow.title,
                'description': workflow.description,
                'category': workflow.category,
                'roles': workflow.roles,
                'steps': [
                    {
                        'step_number': s.step_number,
                        'title': s.title,
                        'page': s.page,
                        'selector': s.selector,
                        'help': s.help_text,
                        'actionText': s.action_text
                    }
                    for s in workflow.steps
                ],
                'tour_config': workflow.to_tour_config(),
                'summary': service.get_workflow_summary(workflow.id)
            })

        return results

    @tool_wrapper
    def get_workflow_guide(
        self,
        workflow_id: str
    ) -> Dict[str, Any]:
        """
        Get detailed workflow guide by ID.

        Use this when you know the specific workflow ID.

        Args:
            workflow_id: The workflow identifier (e.g., 'add-user', 'submit-data')

        Returns:
            Complete workflow with steps, tour config, and formatted summary
        """
        from app.services.documentation.workflow_docs_service import WorkflowDocsService

        service = WorkflowDocsService()
        workflow = service.get_workflow_by_id(workflow_id)

        if not workflow:
            raise ToolExecutionError(f"Workflow not found: {workflow_id}")

        # Check access level
        from app.services.organization.authorization_service import AuthorizationService
        user_role = AuthorizationService.access_level(current_user) if current_user.is_authenticated else 'public'
        if user_role not in ['admin', 'system_manager']:
            if user_role not in workflow.roles and 'all' not in workflow.roles:
                raise ToolExecutionError(f"Access denied to workflow: {workflow_id}")

        return {
            'workflow_id': workflow.id,
            'title': workflow.title,
            'description': workflow.description,
            'category': workflow.category,
            'roles': workflow.roles,
            'prerequisites': workflow.prerequisites,
            'steps': [
                {
                    'step_number': s.step_number,
                    'title': s.title,
                    'page': s.page,
                    'selector': s.selector,
                    'help': s.help_text,
                    'action': s.action,
                    'actionText': s.action_text,
                    'fields': s.fields
                }
                for s in workflow.steps
            ],
            'tips': workflow.tips,
            'tour_config': workflow.to_tour_config(),
            'formatted_summary': service.get_workflow_summary(workflow.id),
            'llm_context': service.format_workflow_for_llm(workflow)
        }

    # ==================== ANALYSIS TOOLS ====================

    @tool_wrapper
    def compare_countries(
        self,
        country_identifiers: List[str],
        indicator_name: str,
        period: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Compare indicator values across multiple countries.

        Args:
            country_identifiers: List of country names/ISO3 codes
            indicator_name: Name of the indicator to compare
            period: Optional period filter

        Returns:
            Dictionary with comparison results
        """
        if len(country_identifiers) > 10:
            raise ToolExecutionError("Cannot compare more than 10 countries at once")

        comparisons = []

        for country_id in country_identifiers:
            try:
                result = self.get_indicator_value(
                    country_identifier=country_id,
                    indicator_name=indicator_name,
                    period=period
                )

                if result.get('success'):
                    data = result.get('result') or {}
                    comparisons.append({
                        'country': country_id,
                        'value': data.get('total', 0),
                        'records_count': data.get('records_count', 0),
                        'period': period
                    })
            except Exception as e:
                logger.warning("Failed to get data for %s: %s", country_id, e)
                comparisons.append({
                    'country': country_id,
                    'error': 'An error occurred.'
                })

        return {
            'indicator': indicator_name,
            'period': period,
            'countries': comparisons,
            'comparison_count': len(comparisons)
        }

    @tool_wrapper
    def validate_against_guidelines(
        self,
        country_identifier: str,
        indicator_name: str,
        guideline_query: str,
        period: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Compare indicator value against guidelines found in documents.

        Args:
            country_identifier: Country to check
            indicator_name: Indicator to validate
            guideline_query: Query to find relevant guidelines
            period: Optional period

        Returns:
            Dictionary with actual value, guidelines, and comparison
        """
        # Get actual value
        value_result = self.get_indicator_value(
            country_identifier=country_identifier,
            indicator_name=indicator_name,
            period=period
        )

        if not value_result.get('success'):
            raise ToolExecutionError(f"Failed to get indicator value: {value_result.get('error')}")

        value_data = value_result.get('result') or {}
        actual_value = value_data.get('total', 0)

        # Search for guidelines
        guideline_results = self.search_documents(
            query=guideline_query,
            top_k=3
        )

        if not guideline_results.get('success'):
            raise ToolExecutionError(f"Failed to search guidelines: {guideline_results.get('error')}")

        raw_guidelines = guideline_results.get('result')
        guidelines = raw_guidelines if isinstance(raw_guidelines, list) else []

        return {
            'country': country_identifier,
            'indicator': indicator_name,
            'period': period,
            'actual_value': actual_value,
            'guidelines_found': len(guidelines),
            'guidelines': [
                {
                    'source': chunk.get('document_filename', ''),
                    'page': chunk.get('page_number'),
                    'content': (chunk.get('content') or '')[:500],
                    'similarity': chunk.get('similarity_score', 0)
                }
                for chunk in guidelines
            ]
        }

    # ==================== FORM BUILDER ASSISTANT TOOLS ====================
    # Only exposed inside the form-builder AI panel (context + RBAC gated).
    # All writes go to draft versions; the service enforces the invariants.

    @staticmethod
    def _form_template_service():
        from app.services.forms.template_ai_service import FormTemplateAIService

        return FormTemplateAIService()

    @staticmethod
    def _require_form_builder_user():
        user = resolve_form_builder_user()
        if user is None:
            raise ToolExecutionError("Authentication required for form template tools.")
        return user

    def _gate_destructive_form_tool(
        self,
        *,
        action: str,
        resource_id: Any,
        confirmation_token: Optional[str],
        pending_fields: Dict[str, Any],
        pending_message: str,
    ) -> Optional[Dict[str, Any]]:
        """Two-step SEC-12 gate using the shared confirmation-token helper.

        Returns a ``requires_confirmation`` payload (nothing executed) or ``None``
        when the token is valid for this later turn. Raises ``ToolExecutionError``
        if the token is present but not acceptable.
        """
        from app.services.ai.tools.confirmation import (
            CONFIRMATION_REASON_MESSAGES,
            current_turn_id,
            issue_confirmation_token,
            verify_confirmation_token,
        )

        user = self._require_form_builder_user()
        user_id = int(getattr(user, "id", 0) or 0)
        turn_id = current_turn_id()
        if not (isinstance(confirmation_token, str) and confirmation_token.strip()):
            token = issue_confirmation_token(
                action=action,
                user_id=user_id,
                resource_id=resource_id,
                turn_id=turn_id,
            )
            logger.info(
                "%s: confirmation requested user_id=%s resource_id=%s",
                action, user_id, resource_id,
            )
            return {
                "requires_confirmation": True,
                "confirmation_token": token,
                "message": pending_message,
                **pending_fields,
            }
        ok, reason = verify_confirmation_token(
            confirmation_token,
            action=action,
            user_id=user_id,
            resource_id=resource_id,
            turn_id=turn_id,
        )
        if not ok:
            logger.warning(
                "%s: confirmation rejected reason=%s user_id=%s resource_id=%s",
                action, reason, user_id, resource_id,
            )
            raise ToolExecutionError(CONFIRMATION_REASON_MESSAGES.get(reason, "Confirmation failed."))
        return None

    @tool_wrapper
    def get_form_template_full_structure(
        self, template_id: int, version_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Read the full version-scoped structure of a form template."""
        from app.services.forms.template_ai_service import FormTemplateAIError

        user = self._require_form_builder_user()
        try:
            return self._form_template_service().get_full_structure(
                int(template_id), user, version_id=int(version_id) if version_id else None
            )
        except FormTemplateAIError as e:
            raise ToolExecutionError(str(e))

    @tool_wrapper
    def create_form_template(self, confirmation_token: Optional[str] = None, **schema) -> Dict[str, Any]:
        """Create a new form template (as a draft) from a canonical schema."""
        from app.services.forms.template_ai_service import FormTemplateAIError

        if "confirmation_token" in schema:
            confirmation_token = confirmation_token or schema.pop("confirmation_token")
        user = self._require_form_builder_user()
        resource_id = str(schema.get("name") or "new").strip() or "new"
        pending = self._gate_destructive_form_tool(
            action="create_form_template",
            resource_id=resource_id,
            confirmation_token=confirmation_token,
            pending_fields={"created": False, "name": resource_id},
            pending_message=(
                "Nothing was created. Ask the user to explicitly confirm that they want to "
                "create this draft template. Only after the user confirms in their NEXT "
                "message, call create_form_template again with this confirmation_token."
            ),
        )
        if pending is not None:
            return pending
        try:
            return self._form_template_service().create_template(schema, user)
        except FormTemplateAIError as e:
            raise ToolExecutionError(str(e))

    @tool_wrapper
    def edit_form_template(
        self,
        template_id: int,
        operations: List[Dict[str, Any]],
        confirmation_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply edit operations to a template's draft version."""
        from app.services.forms.template_ai_service import FormTemplateAIError

        user = self._require_form_builder_user()
        pending = self._gate_destructive_form_tool(
            action="edit_form_template",
            resource_id=int(template_id),
            confirmation_token=confirmation_token,
            pending_fields={"applied": False, "template_id": int(template_id)},
            pending_message=(
                "Nothing was changed. Ask the user to explicitly confirm that they want to "
                "apply these draft edits. Only after the user confirms in their NEXT "
                "message, call edit_form_template again with this confirmation_token."
            ),
        )
        if pending is not None:
            return pending
        try:
            return self._form_template_service().apply_edits(int(template_id), operations, user)
        except FormTemplateAIError as e:
            raise ToolExecutionError(str(e))

    @tool_wrapper
    def translate_form_template(
        self,
        template_id: int,
        languages: List[str],
        scope: str = "untranslated",
        confirmation_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Machine-translate draft template content into the requested languages."""
        from app.services.forms.template_ai_service import FormTemplateAIError

        user = self._require_form_builder_user()
        pending = self._gate_destructive_form_tool(
            action="translate_form_template",
            resource_id=int(template_id),
            confirmation_token=confirmation_token,
            pending_fields={"translated": False, "template_id": int(template_id)},
            pending_message=(
                "Nothing was translated. Ask the user to explicitly confirm that they want to "
                "machine-translate this draft. Only after the user confirms in their NEXT "
                "message, call translate_form_template again with this confirmation_token."
            ),
        )
        if pending is not None:
            return pending
        try:
            return self._form_template_service().translate_template(
                int(template_id), languages, user, scope=scope
            )
        except FormTemplateAIError as e:
            raise ToolExecutionError(str(e))

    @tool_wrapper
    def discard_template_draft(
        self, template_id: int, confirmation_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Discard the draft version of a template (explicit user request + server confirmation).

        Two-step (AI-14/SEC-12): the first call changes nothing and returns a server-issued
        ``confirmation_token``; the draft is only discarded when that token is presented in a
        later turn by the same user for the same template.
        """
        from app.services.forms.template_ai_service import FormTemplateAIError

        user = self._require_form_builder_user()
        pending = self._gate_destructive_form_tool(
            action="discard_template_draft",
            resource_id=int(template_id),
            confirmation_token=confirmation_token,
            pending_fields={"discarded": False, "template_id": int(template_id)},
            pending_message=(
                "Nothing was discarded. Ask the user to explicitly confirm that they want to "
                "permanently discard the draft changes. Only after the user confirms in their NEXT "
                "message, call discard_template_draft again with this confirmation_token."
            ),
        )
        if pending is not None:
            return pending
        try:
            return self._form_template_service().discard_draft(int(template_id), user)
        except FormTemplateAIError as e:
            raise ToolExecutionError(str(e))

    # ==================== TOOL DEFINITIONS FOR LLM ====================

    def get_tool_definitions_openai(self) -> List[Dict[str, Any]]:
        """
        Get tool definitions in OpenAI function calling format.

        The request's :class:`AIAccessPolicy` has the final say: anonymous (public proxy) callers only
        ever see the public allow-list, whatever the source toggles or page context claim.
        """
        from app.services.ai.policies.access_policy import resolve_ai_access_policy

        defs = self._build_tool_definitions_openai()
        return resolve_ai_access_policy().filter_tool_definitions(defs)

    def _build_tool_definitions_openai(self) -> List[Dict[str, Any]]:
        tool_defs: List[Dict[str, Any]] = [
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_value",
                    "description": "Get the value of a specific INDICATOR from the Indicator Bank for a country (databank). Use for indicator names like 'Number of volunteers', 'Volunteers'. period is optional (e.g. 2024, FY2024 — matched by substring). For listing all indicators IN A FORM ASSIGNMENT use get_assignment_indicator_values; for a specific section/matrix field (e.g. people to be reached) use get_form_field_value. Only cite as SOURCE when records_count > 0 and total is meaningful.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name (e.g., 'Kenya'), ISO3 code (e.g., 'KEN'), or country ID"
                            },
                            "indicator_name": {
                                "type": "string",
                                "description": "Name of the indicator (e.g., 'volunteers', 'blood donations')"
                            },
                            "period": {
                                "type": "string",
                                "description": "Optional period filter (e.g., '2023', 'FY2023', 'Q1 2023')"
                            }
                        },
                        "required": ["country_identifier", "indicator_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_timeseries",
                    "description": "Get an indicator time series (best available value per year/period) for ONE country from the databank. Use when the user asks for 'over time', 'trend', 'by year', 'time series'. Returns points with year + value, suitable for rendering a line chart. include_saved=true includes draft/saved values when a country hasn't submitted the latest cycle yet (flagged via data_status).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name (e.g., 'Syria'), ISO3 code (e.g., 'SYR'), or country ID"
                            },
                            "indicator_name": {
                                "type": "string",
                                "description": "Name of the indicator (e.g., 'volunteers', 'Number of people volunteering')"
                            },
                            "limit_periods": {
                                "type": "integer",
                                "description": "Max number of year points to return (default 12, max 50).",
                                "default": 12
                            },
                            "include_saved": {
                                "type": "boolean",
                                "description": "If true, include saved/draft values when no submitted value exists for that year (default true).",
                                "default": True
                            }
                        },
                        "required": ["country_identifier", "indicator_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_form_field_value",
                    "description": "Get value(s) for a specific form SECTION or matrix FIELD (e.g. people to be reached, longer term programmes). Use when the user asks for a named section/field; for listing ALL indicators in an assignment use get_assignment_indicator_values. Handles indicators (with disaggregation), questions (numeric or text), and matrix tables. period = matrix ROW/key filter (e.g. 2027); assignment_period = which assignment (e.g. 2025, 2023-2024, FY2024 — any format, matched by substring). Returns total, breakdown, optional text_values. Only cite as SOURCE when records_count > 0 and data is meaningful.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name (e.g., 'Bangladesh'), ISO3 code (e.g., 'BGD'), or country ID"
                            },
                            "field_label_or_name": {
                                "type": "string",
                                "description": "Section name or form item label (e.g., 'people to be reached', 'Longer term programmes')"
                            },
                            "period": {
                                "type": "string",
                                "description": "Matrix row/key filter (e.g., '2027') — which row in the table to sum; NOT the assignment period"
                            },
                            "assignment_period": {
                                "type": "string",
                                "description": "Optional assignment period (e.g. 2025, 2023-2024, FY2024, Jan 2024) — matched by substring"
                            }
                        },
                        "required": ["country_identifier", "field_label_or_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_country_information",
                    "description": "Get comprehensive information about ONE country (assignments, deadlines, recent activity). Use when the user asks about a specific country. Do NOT call this once per country to build a map or list of countries in a region (e.g. 'UPR countries in MENA') — use get_upr_kpi_values_for_all_countries, get_indicator_values_for_all_countries, or list_documents and filter by region instead.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name, ISO3 code, or ID"
                            }
                        },
                        "required": ["country_identifier"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_form_field_values_for_all_countries",
                    "description": "Get values for a specific FORM FIELD or matrix across ALL countries. Use when the user asks about a form matrix section across countries (e.g. 'income sources across all NS', 'people to be reached in all countries', 'countries where home government is >75% of income'). Requires field_label_or_name matching a form item label or section name. Pass template_identifier to avoid ambiguous matches (e.g. 'FDRS'). For share/threshold questions on matrix rows, pass matrix_share_rows (row labels), matrix_share_column (e.g. 'Funding'), min_share_pct, and optionally denominator_kpi_code for total-income denominator. NOT for Indicator Bank named indicators — use get_indicator_values_for_all_countries for those. After this tool returns rows, finish with summary + ## Sources — do NOT call search_documents for structured form matrix data. For ONE country use get_form_field_value.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "field_label_or_name": {
                                "type": "string",
                                "description": "Form item label or section name (e.g. 'income sources', 'people to be reached')"
                            },
                            "template_identifier": {
                                "type": "string",
                                "description": "Optional template name (e.g. 'FDRS', 'Unified Plan') or ID — strongly recommended to disambiguate"
                            },
                            "assignment_period": {
                                "type": "string",
                                "description": "Optional assignment period filter (e.g. '2024', '2023-2024', 'FY2024') — matched by substring"
                            },
                            "matrix_row_filter": {
                                "type": "string",
                                "description": "Optional matrix row/key substring filter (e.g. '2027', 'Home Government')"
                            },
                            "min_total": {
                                "type": "number",
                                "description": "Optional minimum total value threshold; backend filters rows"
                            },
                            "matrix_share_rows": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Matrix row labels for share analysis (e.g. ['Home Government', 'Foreign Government'])"
                            },
                            "matrix_share_column": {
                                "type": "string",
                                "description": "Matrix column for share amounts (e.g. 'Funding' for FDRS Income Sources)"
                            },
                            "min_share_pct": {
                                "type": "number",
                                "description": "Optional minimum share threshold (e.g. 75 for '>75%'). Backend filters rows when matrix_share_rows is set."
                            },
                            "share_match": {
                                "type": "string",
                                "enum": ["any", "all"],
                                "description": "When min_share_pct is set: 'any' = at least one matrix_share_row meets threshold (default); 'all' = every listed row meets threshold."
                            },
                            "denominator_kpi_code": {
                                "type": "string",
                                "description": "Optional KPI code for total denominator (e.g. 'KPI_IncomeLC_CHF' for FDRS total income). When omitted, matrix row sum is used."
                            }
                        },
                        "required": ["field_label_or_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_values_for_all_countries",
                    "description": "Get indicator values from the databank (Indicator Bank) for ALL countries in one call. PRIMARY source for volunteers, staff, branches, local units: call this FIRST for those metrics. Use for list/table across countries. NOT for form matrix sections (e.g. FDRS Income Sources home/foreign government rows) — use get_form_field_values_for_all_countries with matrix_share_rows instead. When the user asks for countries above a threshold (e.g. 'more than 10000 volunteers'), pass min_value so the tool returns only those countries — then display every row. After this, use get_upr_kpi_values_for_all_countries only to fill gaps (countries with no FDRS value) unless the user explicitly asked for 'from UPR' or 'from documents'. Do NOT use if the user asked for 'documents only' or 'from reports only'. Each row includes a 'region' field (operational region: Asia Pacific, MENA, Europe & CA, Africa, Americas). When the user asks for 'continent', that means operational region — use this field only; do not add a separate continent column or use geographic continents from model knowledge.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "indicator_name": {
                                "type": "string",
                                "description": "Name of the indicator (e.g. 'Number of volunteers', 'Volunteers')"
                            },
                            "period": {
                                "type": "string",
                                "description": "Optional period filter (e.g. '2023', 'FY2023')"
                            },
                            "min_value": {
                                "type": "number",
                                "description": "Optional. Return only rows where value >= min_value. Use for threshold queries: e.g. 10001 for 'more than 10000', 10000 for 'at least 10000'. The backend filters; you display every row returned."
                            }
                        },
                        "required": ["indicator_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "list_documents",
                    "description": "Look up which public documents exist, using the public documents catalog (metadata only: type, country, year, title). Use this for inventory questions. document_category or query selects the type: unified_plan, annual_report, midyear_report, emergency (DREF + Emergency Appeal + operations updates + situation reports), dref, emergency_appeal, operations_update, sitrep. 'emergency' matches appeal codes (MDR…) and disaster-named files such as 'Floods', not only titles that contain the word emergency. Pass country_identifier for one country and year when the user names one. Use query as a title fragment only for a specific code such as 'UPL-2026' or 'MDRSY014'. List every returned document (title, operation_kind or document_category, date, document_url) and result.total. Do not answer with only a country count. Do NOT use when you need to read document text (use search_documents).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Catalog type or title fragment. Types: emergency, dref, appeal, sitrep, unified plan, annual report. Title fragments: 'UPL-2026', 'MDRSY014'. Do not pass a full sentence."
                            },
                            "document_category": {
                                "type": "string",
                                "description": "Catalog document_type: emergency, dref, emergency_appeal, operations_update, sitrep, emergency_operation, unified_plan, annual_report, midyear_report, other."
                            },
                            "year": {
                                "type": "integer",
                                "description": "Optional calendar year. Omit to include every year."
                            },
                            "country_identifier": {
                                "type": "string",
                                "description": "Optional country filter (country name, ISO3, or ID)."
                            },
                            "status": {
                                "type": "string",
                                "description": "Optional processing status filter: pending, processing, completed, failed."
                            },
                            "file_type": {
                                "type": "string",
                                "description": "Optional file type filter: pdf, docx, xlsx, txt, md."
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Max results to return (1-500).",
                                "default": 200
                            },
                            "offset": {
                                "type": "integer",
                                "description": "Pagination offset.",
                                "default": 0
                            },
                            "include_metadata": {
                                "type": "boolean",
                                "description": "If true, include document metadata JSON. Default false to keep payload small.",
                                "default": False
                            }
                        },
                        "required": []
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "search_documents",
                    "description": "Search through uploaded documents (PDFs, reports, plans) by retrieving relevant chunks with FULL text content. The LLM must read all chunk content and decide the answer; this tool only fetches data. Use for factual questions and when user wants document evidence. For inventory/listing tasks (which documents exist), prefer list_documents instead. Do NOT use if the user asked for 'databank only'. IMPORTANT: For questions that ask which countries or which National Societies (e.g. 'which National Societies prioritise X', 'which countries mention Y in their plans'), you MUST set return_all_countries=True and fetch all batches (offset=0, then offset=limit, etc.) so results span many countries; otherwise you may get only one country's document. When return_all_countries=True you receive batches: call with offset=0 first, then offset=limit, offset=2*limit, ... until you have read all total_count chunks. Each chunk has full 'content'; you must read it to decide which countries/sources apply.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Short, focused search phrase only (e.g. 'social protection', 'PGI minimum standards', 'volunteers Syria'). Do NOT paste the full user message or concatenate unrelated terms."
                            },
                            "country_identifier": {
                                "type": "string",
                                "description": "Optional: filter by country. Ignored if return_all_countries is True."
                            },
                            "top_k": {
                                "type": "integer",
                                "description": "Number of results (1-20 normally; when return_all_countries=True the backend uses a larger list).",
                                "default": 5
                            },
                            "return_all_countries": {
                                "type": "boolean",
                                "description": "If true, search across all countries and return results in batches. You MUST call repeatedly with offset=0, then offset=limit, etc. until you have received all total_count chunks and read their content.",
                                "default": False
                            },
                            "offset": {
                                "type": "integer",
                                "description": "For pagination: skip this many chunks. Use 0 for first batch, then offset+limit for next, until offset >= total_count.",
                                "default": 0
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Max chunks per call (default set by backend). When return_all_countries=True, use limit from the previous response and keep calling with offset += limit until done."
                            },
                            "document_type": {
                                "type": "string",
                                "description": "Optional filter by file type (pdf, docx, xlsx, etc.)"
                            }
                        },
                        "required": ["query"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "compare_countries",
                    "description": "Compare indicator values across multiple countries for the same indicator and period.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifiers": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "List of country names or ISO3 codes to compare"
                            },
                            "indicator_name": {
                                "type": "string",
                                "description": "Name of the indicator to compare"
                            },
                            "period": {
                                "type": "string",
                                "description": "Optional period filter"
                            }
                        },
                        "required": ["country_identifiers", "indicator_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "validate_against_guidelines",
                    "description": "Compare an indicator value against guidelines or standards found in policy documents.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country to validate"
                            },
                            "indicator_name": {
                                "type": "string",
                                "description": "Indicator to check"
                            },
                            "guideline_query": {
                                "type": "string",
                                "description": "Query to find relevant guidelines (e.g., 'WHO volunteer standards', 'blood donation safety requirements')"
                            },
                            "period": {
                                "type": "string",
                                "description": "Optional period"
                            }
                        },
                        "required": ["country_identifier", "indicator_name", "guideline_query"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_user_assignments",
                    "description": "Get form assignments for a country, optionally filtered by status.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name or ISO3 code"
                            },
                            "status": {
                                "type": "string",
                                "description": "Optional status filter: 'pending', 'submitted', 'approved', etc."
                            }
                        },
                        "required": ["country_identifier"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_assignment_indicator_values",
                    "description": "List ALL indicator values reported in a form assignment (country + template + period). Use for 'FDRS 2024 Syria indicators', 'what did Syria report for FDRS 2024', 'list indicators in Unified Plan 2025'. period matches any assignment period containing the string: single year (2024), year range (2023-2024), fiscal (FY2024), month range (Jan 2024). For a SPECIFIC section or matrix field name (e.g. people to be reached) use get_form_field_value instead. Do NOT use search_documents for assignment/form data.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "country_identifier": {
                                "type": "string",
                                "description": "Country name (e.g. 'Syria'), ISO3 (e.g. 'SYR'), or ID"
                            },
                            "template_identifier": {
                                "type": "string",
                                "description": "Template name (e.g. 'FDRS', 'Unified Plan') or ID"
                            },
                            "period": {
                                "type": "string",
                                "description": "Optional period (e.g. 2024, 2023-2024, FY2024) — matched by substring in assignment period_name"
                            }
                        },
                        "required": ["country_identifier", "template_identifier"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "search_indicator_bank",
                    "description": (
                        "Search the Indicator Bank by semantic similarity to find the closest matching indicator(s) "
                        "for a free-text description or concept. Use when the user asks what is the closest/nearest/most "
                        "similar indicator to a statement or outcome phrase, "
                        "\"find an indicator for [concept]\", or \"which indicator best matches [text]\". "
                        "Returns ranked indicators with similarity scores. "
                        "Do NOT use for a country's reported numeric value — use get_indicator_value for that."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Free-text description or concept to match against the Indicator Bank",
                            },
                            "top_k": {
                                "type": "integer",
                                "description": "Number of top matches to return (default 5, max 10)",
                                "default": 5,
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_metadata",
                    "description": "Get detailed metadata about an indicator including definition, unit of measurement, and related sectors.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "indicator_name": {
                                "type": "string",
                                "description": "Name of the indicator"
                            }
                        },
                        "required": ["indicator_name"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_usage_stats",
                    "description": (
                        "Get how an Indicator Bank row is used: form item count, distinct templates, "
                        "and countries with submitted data. Requires Indicator Bank manager access. "
                        "Use when the user asks how many forms/templates use an indicator or how widely it is reported."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "indicator_name": {
                                "type": "string",
                                "description": "Indicator name or id",
                            }
                        },
                        "required": ["indicator_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browse_indicators",
                    "description": (
                        "Browse/filter the Indicator Bank catalog (metadata). Requires Indicator Bank manager access. "
                        "Use for unused indicators (has_no_usage=true), missing definitions (has_no_definition=true), "
                        "or lists filtered by sector/type."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "sector": {"type": "string", "description": "Optional sector name filter"},
                            "type": {"type": "string", "description": "Optional measurement type (e.g. number, percentage)"},
                            "archived": {"type": "boolean", "description": "Include archived rows when true", "default": False},
                            "has_no_usage": {"type": "boolean", "description": "Only indicators not used in any form", "default": False},
                            "has_no_definition": {"type": "boolean", "description": "Only indicators with empty definition", "default": False},
                            "search": {"type": "string", "description": "Optional name/definition substring search"},
                            "limit": {"type": "integer", "description": "Max rows (default 20, max 100)", "default": 20},
                            "offset": {"type": "integer", "description": "Pagination offset", "default": 0},
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_bank_stats",
                    "description": (
                        "High-level Indicator Bank health overview: totals, by type, top sectors, "
                        "zero-usage count, missing definitions, pending suggestions. "
                        "Requires Indicator Bank manager access."
                    ),
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_indicator_change_history",
                    "description": (
                        "Audit trail for one indicator (who changed it and when). "
                        "Requires Indicator Bank manager access."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "indicator_name": {"type": "string", "description": "Indicator name or id"},
                            "limit": {"type": "integer", "description": "Max history rows (default 10, max 50)", "default": 10},
                        },
                        "required": ["indicator_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_indicator_suggestions",
                    "description": (
                        "List indicator suggestions awaiting or after review (corrections, new indicators). "
                        "Requires indicator suggestion review access."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "status": {
                                "type": "string",
                                "description": "pending | reviewed | approved | rejected | all",
                                "default": "pending",
                            },
                            "limit": {"type": "integer", "description": "Max rows (default 20, max 100)", "default": 20},
                            "offset": {"type": "integer", "description": "Pagination offset", "default": 0},
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_workflow_docs",
                    "description": (
                        "Search platform workflow documentation for how-to guidance, navigation help, "
                        "and explanations of on-screen UI concepts. Use when the user asks how to use "
                        "the platform, what a form field/tooltip/status/label means, or how a workflow "
                        "works. Examples: 'How do I submit data?', 'Where are my assignments?', "
                        "'What does Original vs Current mean in a matrix tooltip?'. Do NOT use for "
                        "uploaded PDF/report evidence; use document search only when the user asks "
                        "about document contents."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Short platform workflow or UI-help query.",
                            },
                            "top_k": {
                                "type": "integer",
                                "description": "Number of workflow results to return (default 5, max 10).",
                                "default": 5,
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_workflow_guide",
                    "description": (
                        "Get a detailed platform workflow guide by workflow ID after workflow search "
                        "has identified the relevant guide."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "workflow_id": {
                                "type": "string",
                                "description": "Workflow identifier returned by search_workflow_docs.",
                            },
                        },
                        "required": ["workflow_id"],
                    },
                },
            },
        ]
        tool_defs.extend(UPR_TOOL_SPECS)
        tool_defs.extend(_plugin_tool_specs())
        tool_defs = _filter_indicator_bank_mgmt_tools(tool_defs)

        # Form-builder assistant: when panel context is active, NEVER expose the full catalog.
        fb_ctx = resolve_form_builder_context()
        if fb_ctx:
            fb_allowed = _form_template_allowed_tools()
            tool_defs.extend(
                _form_template_spec_for_llm(td)
                for td in FORM_TEMPLATE_TOOL_SPECS
                if openapi_function_name(td) in fb_allowed
            )
            fb_tool_names = set(fb_allowed) | {"search_indicator_bank"}
            filtered = [
                td for td in tool_defs
                if openapi_function_name(td) in fb_tool_names
            ]
            logger.info(
                "Form-builder tool filter: %d tools exposed (%s)",
                len(filtered),
                ", ".join(sorted(fb_tool_names)) or "none",
            )
            return filtered

        sources_norm = resolve_source_config()
        ib_mgmt_allowed = _indicator_bank_mgmt_allowed_tools()

        if sources_norm is None:
            return tool_defs

        docs_enabled = bool(sources_norm.get("system_documents") or sources_norm.get("upr_documents"))
        allowed: set[str] = {"search_workflow_docs", "get_workflow_guide"}

        if sources_norm.get("historical"):
            allowed.update(
                {
                    "get_indicator_value",
                    "get_indicator_timeseries",
                    "get_form_field_value",
                    "get_form_field_values_for_all_countries",
                    "get_country_information",
                    "get_indicator_values_for_all_countries",
                    "compare_countries",
                    "get_user_assignments",
                    "get_assignment_indicator_values",
                    "get_indicator_metadata",
                    "search_indicator_bank",
                }
            )

        if sources_norm.get("historical"):
            allowed.update(_plugin_tool_names())

        allowed.update(ib_mgmt_allowed)
        # NOTE: form-builder tool gating (including the "search_indicator_bank stays
        # available even when databank is disabled" carve-out) is handled entirely by
        # the `if fb_ctx:` branch above, which returns before reaching this point. This
        # branch only runs when the form-builder panel is NOT active, so there is no
        # form-template allowance to merge in here.

        if docs_enabled:
            allowed.update({"list_documents", "search_documents", "analyze_unified_plans_focus_areas"})

        if sources_norm.get("upr_documents"):
            allowed.update(UPR_KPI_TOOL_NAMES)

        # This tool requires both sources (it reads structured values and guideline documents).
        if sources_norm.get("historical") and docs_enabled:
            allowed.add("validate_against_guidelines")

        filtered = [td for td in tool_defs if (openapi_function_name(td) in allowed)]
        if not filtered:
            logger.warning(
                "SECURITY: Source filtering produced empty tool list (allowed=%s). "
                "Returning empty list instead of exposing all tools.",
                allowed,
            )
        return filtered

    def execute_tool(self, tool_name: str, **kwargs) -> Dict[str, Any]:
        """
        Execute a tool by name with given parameters.

        Args:
            tool_name: Name of the tool to execute
            **kwargs: Tool parameters

        Returns:
            Tool execution result
        """
        # Restrict to tools the active request is allowed to expose (same set as OpenAI tool list).
        tn = str(tool_name or "").strip()
        if not tn or tn.startswith("_"):
            raise ToolExecutionError(f"Unknown tool: {tool_name!r}")
        # Cheap policy gate first (anonymous allow-list); the exposed-set check below stays authoritative.
        from app.services.ai.policies.access_policy import resolve_ai_access_policy

        if not resolve_ai_access_policy().allows_tool(tn):
            raise ToolExecutionError(f"Unknown or disallowed tool for this request: {tool_name!r}")
        try:
            defs = self.get_tool_definitions_openai() or []
            exposed: Set[str] = {n for n in (openapi_function_name(td) for td in defs) if n}
        except Exception as e:
            logger.warning("execute_tool: could not resolve tool list, denying %r: %s", tool_name, e)
            exposed = set()

        if tn not in exposed:
            raise ToolExecutionError(f"Unknown or disallowed tool for this request: {tool_name!r}")

        # Get the tool method
        if not hasattr(self, tn):
            raise ToolExecutionError(f"Unknown tool: {tool_name!r}")

        tool_method = getattr(self, tn)

        # Execute the tool
        return tool_method(**kwargs)
