# AI agent development map

Where agent behavior lives besides the orchestrator so new work lands in the right module and **`app/services/ai/agent/executor.py`** stays focused on the tool loop.

All paths below are relative to `Backoffice/` and are verified by `tests/unit/test_services/test_ai_dev_map_paths.py` (every backticked application path must exist, and every function listed in the module table must be defined in its file). Update this file in the same PR that moves or renames a module.

## Package layout (`app/services/ai/`)

| Package | Holds |
|---|---|
| `agent/` | `executor.py` (`AIAgentExecutor`: tool loop, limits, traces), circuit-breaker helpers |
| `chat/` | `engine.py` (`AIChatEngine`), `request.py` (parse / history / idempotency), `history_safety.py` (history caps + untrusted-turn handling), `dlp.py`, `inflight_turns.py`, `fastpath.py`, `integration.py`, `helpers.py` |
| `policies/` | prompt, tool-routing, response, access and usage-budget policies |
| `planning/` | query rewrite / plan / intent helpers, evidence plan, map/chart payload inference |
| `runtime/` | step UX labels, tool-observation compaction, turn digests, `chat_debug_runner.py`, runtime utils |
| `quality/` | answer verifier, grounding evaluator, reasoning traces, regression runner |
| `tools/` | tool registry, form-template tool specs, tool cache, destructive-tool confirmation |
| `providers/` | OpenAI client factory (`openai_client.py`) and chat / embedding providers |
| `ai_settings.py` | **single source of truth** for model-by-role, timeouts, retries and sampling-parameter support |

## Role of `agent/executor.py`

`app/services/ai/agent/executor.py` is primarily responsible for:

- orchestrating path selection (simple plan vs ReAct vs fallback),
- executing the tool loop with limits/timeouts/cost guards,
- coordinating traces and returning normalized result payloads,
- delegating policy, formatting, and inference to the modules below.

## Module boundaries

| Module | Responsibility | Main public functions | Typical callers |
|---|---|---|---|
| `app/services/ai/policies/prompt_policy.py` | **All** system-prompt text (agent, form-builder, greeting, focal orientation, document QA) | `build_agent_system_prompt()`, `build_document_qa_system_prompt()`, `build_document_qa_user_prompt()` | `agent/executor.py`, `chat/helpers.py`, `routes/ai_ws.py` |
| `app/services/ai/policies/tool_routing_policy.py` | Tool/source routing heuristics and doc-search dedupe | `is_redundant_document_search()`, `user_forbids_documents()`, `docs_sources_enabled()`, `docs_only_sources_enabled()` | `agent/executor.py` |
| `app/services/ai/policies/agent_routing.py` | Fast-path vs agent decision and first-turn tool choice | `decide_fast_path_plan()`, `first_turn_tool_choice()`, `turn_system_prompt_supplement()` | `agent/executor.py` |
| `app/services/ai/policies/response_policy.py` | Response-level heuristics and output sanitization | `user_expects_full_table()`, `sanitize_agent_answer()` | `agent/executor.py`, `chat/integration.py` |
| `app/services/ai/policies/access_policy.py` | One access policy per request (anonymous allow-list, data + document scope) | `build_ai_access_policy()`, `resolve_ai_access_policy()` | routes, tools, retrieval |
| `app/services/ai/policies/usage_budget.py` | Daily request / cost budgets (anonymous fails closed), untraced-spend counters | `check_daily_cost_budget()`, `record_untraced_usage()` | `routes/ai.py`, `routes/ai_ws.py` |
| `app/services/ai/planning/payload_inference.py` | Map/chart payload inference from tool outputs | `infer_payloads()`, `build_payload_from_tool_result()` | `agent/executor.py` |
| `app/services/ai/planning/query_intent_helpers.py` | Query intent helpers and reasoning-query builders | `is_assignment_form_question()`, `build_reasoning_doc_query_from_steps()`, `infer_metric_label_from_query()`, `build_per_country_values_text_response()`, `bulk_tool_call_signature()` | `agent/executor.py` |
| `app/services/ai/planning/query_rewriter.py` | Greeting / out-of-scope classification and query rewrite (small non-reasoning model) | `_effective_query_rewrite_model()` | `chat/engine.py` |
| `app/services/ai/runtime/step_ux.py` | User-facing step labels/details for progress UI | `step_display_message()`, `format_tool_args_detail()`, `format_plan_for_step()`, `document_query_for_display()` | `agent/executor.py` |
| `app/services/ai/runtime/tool_observation.py` | Compaction of large tool observations before sending back to LLM | `compact_tool_observation_for_llm()` | `agent/executor.py` |
| `app/services/ai/runtime/runtime_utils.py` | Runtime helpers not tied to orchestration | `estimate_openai_cost()`, `synthesize_partial_answer()` | `agent/executor.py` |
| `app/services/ai/runtime/turn_digest.py` | Tool digest per assistant turn, loaded only for the caller's own conversation | `build_turn_digest()`, `attach_turn_digests()` | `chat/request.py` |
| `app/services/ai/chat/fastpath.py` | Deterministic value-question fast path | `looks_like_value_question()`, `try_answer_value_question()` | `chat/engine.py` |
| `app/services/ai/quality/answer_verifier.py` | Post-answer verification (numbers, named entities, citations vs retrieved chunks) | `reconcile_citations()` | `agent/executor.py` |
| `app/services/ai/tools/registry.py` | Tool definitions + execution wrapper (cache, gating, logging) | `tool_wrapper()`, `summarize_tool_args()`, `access_fingerprint()` | `agent/executor.py` |
| `app/services/ai/tools/confirmation.py` | Server-issued confirmation tokens for destructive tools | `issue_confirmation_token()`, `verify_confirmation_token()` | `tools/registry.py` |
| `app/services/ai/providers/openai_client.py` | The only place that builds `OpenAI(...)` clients | `get_openai_client()`, `is_retryable_openai_error()` | everything that calls OpenAI |
| `app/services/ai/ai_settings.py` | Model by role, timeout, retries, sampling / completion-token kwargs | `get_model()`, `supports_sampling_params()`, `completion_token_kwargs()`, `log_fallback()` | everything that calls OpenAI |
| `app/utils/ai/ai_citation_parser.py` | Citation parsing; sources only from retrieved chunks, server-built URLs | `build_sources_array()`, `sanitize_source_url()`, `split_inline_citations()` | `chat/integration.py`, `routes/ai.py` |

## Where to put new behavior

Use this routing rule when extending the agent:

- prompt/instruction text changes → `policies/prompt_policy.py` (do not inline prompts in routes, engine or executor)
- tool/source selection changes → `policies/tool_routing_policy.py`
- response text hygiene / table-intent heuristics → `policies/response_policy.py`
- map/chart shaping → `planning/payload_inference.py`
- progress-step wording → `runtime/step_ux.py`
- LLM observation size/shape → `runtime/tool_observation.py`
- model names, timeouts, retries, `temperature` / `max_completion_tokens` handling → `ai_settings.py` + `providers/openai_client.py` (never `OpenAI(...)` or `startswith("gpt-5")` in a call site)
- destructive tool → require `tools/confirmation.py` tokens
- fast-path specialization → `chat/fastpath.py` / `chat/fastpaths/`
- orchestration / loop / lifecycle only → `agent/executor.py`

## PR guardrails

- Avoid dumping large regex or prompt blocks into `agent/executor.py`; add helpers in the owning module and import them.
- Prefer module-level units (policy, inference, fast path) so changes stay testable before wiring into the executor.
- Every LLM call goes through `get_openai_client(role=...)`; every model name comes from `ai_settings.get_model(role)`.

## Deferred structural splits (DEFERRED-P3, workstream WS8)

Splitting the very large files is **not** part of the current remediation and is tracked as Phase 3 (WS8):

- `agent/executor.py` (`AIAgentExecutor`) into loop / fast-path / finalisation modules,
- `tools/registry.py` into per-domain tool modules,
- `routes/ai.py` and `routes/ai_ws.py` into smaller route modules.

Until then, add new behavior to the owning policy/helper modules above rather than growing these files.

## Local prompt debugging

Use the Flask CLI (same agent path as the UI; no browser needed):

```bash
# Single prompt
flask ai-chat ask "Volunteers in Syria over time"

# Multi-turn (repeat -m)
flask ai-chat convo -m "Volunteers in Syria over time" -m "what documents did you check"

# Scenario file
flask ai-chat scenario scripts/ai/scenarios/syria-volunteers.json --json-out /tmp/syria.json

# REPL
flask ai-chat interactive --user admin

# Inspect a stored reasoning trace
flask ai-chat show-trace 597
```

`--user` accepts `admin` / `sys` / `focal`, an email, or a local-part. Progress steps stream to stderr; the answer and tool digest go to stdout.

## Regression scoring (`flask ai-regression`)

Scores the real chat engine (via `app/services/ai/runtime/chat_debug_runner.py`, as a seeded test user) against committed fixtures in `app/services/ai/quality/fixtures/golden_regression.json` (positive, negative, prompt-injection and cross-role cases) and, optionally, reviewed golden pairs from the database. Purged (`[purged]`) rows are skipped; pass/fail is decided by expected tools, numbers, phrases, citations and leak checks, not lexical overlap alone.

```bash
# Schema check only: no database, no LLM calls (safe for CI)
flask ai-regression validate-fixtures

# Live run (needs a seeded dev database and OPENAI_API_KEY)
flask ai-regression run --suite fixtures
flask ai-regression run --suite all --output report.json
```

Exit codes: `0` ran with pass rate >= `--min-pass-rate` (default 1.0), `1` pass rate below it, `2` errors or nothing ran. Logic lives in `app/services/ai/quality/regression_test.py` and is unit-tested with a fake engine in `tests/unit/test_services/test_ai_regression_runner.py`.
