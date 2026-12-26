"""
Chat Completions compatibility for models that require the Responses API for tools.

GPT-6.1 Terra (the replacement for shut-down ``gpt-5-mini``) accepts Chat Completions
for plain text, but tool calling requires ``/v1/responses``. The agent loop and the
legacy chat helper still speak Chat Completions ``messages`` / ``tools`` /
``tool_calls``. This module translates those requests and wraps the Responses result
so existing call sites keep working.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from app.services.ai import ai_settings
from app.utils.ai.ai_utils import openai_model_supports_sampling_params

logger = logging.getLogger(__name__)

_SAMPLING_KEYS = ("temperature", "presence_penalty", "frequency_penalty", "top_p")


def wrap_openai_client(client: Any) -> Any:
    """Return ``client`` with ``chat.completions.create`` remapped and tool-aware."""
    if client is None or isinstance(client, CompatOpenAIClient):
        return client
    return CompatOpenAIClient(client)


class CompatOpenAIClient:
    """Proxy that keeps the OpenAI SDK surface and intercepts chat completions."""

    def __init__(self, inner: Any):
        self._inner = inner
        self.chat = _CompatChat(inner)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _CompatChat:
    def __init__(self, inner_client: Any):
        self._inner_client = inner_client
        self.completions = _CompatCompletions(inner_client)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner_client.chat, name)


class _CompatCompletions:
    def __init__(self, inner_client: Any):
        self._inner_client = inner_client
        self._create = inner_client.chat.completions.create

    def create(self, *args: Any, **kwargs: Any) -> Any:
        if args:
            raise TypeError("chat.completions.create wrapper expects keyword arguments")
        kwargs = _prepare_chat_kwargs(kwargs)
        if _needs_responses_api(kwargs):
            return _create_via_responses(self._inner_client, kwargs)
        return self._create(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner_client.chat.completions, name)


def _prepare_chat_kwargs(kwargs: Mapping[str, Any]) -> Dict[str, Any]:
    out = dict(kwargs)
    model = ai_settings.resolve_chat_model(out.get("model") or ai_settings.DEFAULT_CHAT_MODEL)
    out["model"] = model
    if not openai_model_supports_sampling_params(model):
        for key in _SAMPLING_KEYS:
            out.pop(key, None)
        if "max_tokens" in out and "max_completion_tokens" not in out:
            out["max_completion_tokens"] = out.pop("max_tokens")
        else:
            out.pop("max_tokens", None)
    return out


def _needs_responses_api(kwargs: Mapping[str, Any]) -> bool:
    if kwargs.get("tools"):
        return True
    return _messages_include_tools(kwargs.get("messages") or [])


def _messages_include_tools(messages: Sequence[Any]) -> bool:
    for message in messages:
        if getattr(message, "_responses_output", None):
            return True
        data = _as_mapping(message)
        role = str(data.get("role") or "")
        if role == "tool":
            return True
        if data.get("tool_calls"):
            return True
    return False


def _create_via_responses(client: Any, kwargs: Mapping[str, Any]) -> Any:
    if kwargs.get("stream"):
        raise ValueError("Streaming tool calls require a non-stream Chat Completions request")
    model = str(kwargs.get("model") or ai_settings.DEFAULT_CHAT_MODEL)
    request: Dict[str, Any] = {
        "model": model,
        "input": _messages_to_response_input(kwargs.get("messages") or []),
        "store": False,
    }
    tools = kwargs.get("tools")
    if tools:
        request["tools"] = [_chat_tool_to_responses(tool) for tool in tools]
    if "tool_choice" in kwargs and kwargs.get("tool_choice") is not None:
        request["tool_choice"] = _chat_tool_choice_to_responses(kwargs.get("tool_choice"))
    max_tokens = kwargs.get("max_completion_tokens", kwargs.get("max_tokens"))
    if max_tokens is not None:
        request["max_output_tokens"] = int(max_tokens)
    if kwargs.get("reasoning_effort"):
        request["reasoning"] = {"effort": kwargs["reasoning_effort"]}
    if kwargs.get("response_format"):
        request["text"] = {"format": kwargs["response_format"]}
    if ai_settings.is_reasoning_model(model):
        request["include"] = ["reasoning.encrypted_content"]
    logger.debug("Routing tool chat completion through Responses API: model=%s", model)
    response = client.responses.create(**request)
    return _responses_to_chat_completion(response, model)


def _chat_tool_to_responses(tool: Any) -> Dict[str, Any]:
    data = _as_mapping(tool)
    if data.get("name") and data.get("type") == "function" and "function" not in data:
        return dict(data)
    function = _as_mapping(data.get("function") or {})
    converted = {
        "type": data.get("type") or "function",
        "name": function.get("name") or data.get("name"),
        "description": function.get("description") or data.get("description") or "",
        "parameters": function.get("parameters") or data.get("parameters") or {"type": "object", "properties": {}},
    }
    if "strict" in function:
        converted["strict"] = function["strict"]
    elif "strict" in data:
        converted["strict"] = data["strict"]
    return converted


def _chat_tool_choice_to_responses(tool_choice: Any) -> Any:
    if isinstance(tool_choice, str) or tool_choice is None:
        return tool_choice
    data = _as_mapping(tool_choice)
    function = _as_mapping(data.get("function") or {})
    name = data.get("name") or function.get("name")
    if name:
        return {"type": "function", "name": name}
    return tool_choice


def _messages_to_response_input(messages: Sequence[Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for message in messages:
        replay = getattr(message, "_responses_output", None)
        if replay:
            items.extend(_output_items_to_input(replay))
            continue
        data = _as_mapping(message)
        role = str(data.get("role") or "user")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": data.get("tool_call_id") or data.get("call_id"),
                    "output": _content_to_text(data.get("content")),
                }
            )
            continue
        tool_calls = data.get("tool_calls") or []
        if role == "assistant" and tool_calls:
            content = _content_to_text(data.get("content"))
            if content:
                items.append({"role": "assistant", "content": content})
            for tool_call in tool_calls:
                items.append(_chat_tool_call_to_function_call(tool_call))
            continue
        items.append({"role": role, "content": data.get("content") if data.get("content") is not None else ""})
    return items


def _output_items_to_input(output_items: Iterable[Any]) -> List[Dict[str, Any]]:
    converted: List[Dict[str, Any]] = []
    for item in output_items:
        data = _as_mapping(item)
        item_type = data.get("type")
        if item_type == "function_call":
            converted.append(
                {
                    "type": "function_call",
                    "call_id": data.get("call_id") or data.get("id"),
                    "name": data.get("name"),
                    "arguments": data.get("arguments") or "",
                }
            )
        elif item_type == "reasoning":
            reasoning = {"type": "reasoning", "id": data.get("id")}
            if data.get("encrypted_content"):
                reasoning["encrypted_content"] = data.get("encrypted_content")
            if data.get("summary") is not None:
                reasoning["summary"] = data.get("summary")
            converted.append(reasoning)
        elif item_type == "message" or data.get("role"):
            converted.append(
                {
                    "role": data.get("role") or "assistant",
                    "content": data.get("content") if data.get("content") is not None else "",
                }
            )
    return converted


def _chat_tool_call_to_function_call(tool_call: Any) -> Dict[str, Any]:
    data = _as_mapping(tool_call)
    function = _as_mapping(data.get("function") or {})
    return {
        "type": "function_call",
        "call_id": data.get("id") or data.get("call_id"),
        "name": function.get("name") or data.get("name"),
        "arguments": function.get("arguments") or data.get("arguments") or "",
    }


def _responses_to_chat_completion(response: Any, model: str) -> Any:
    output_items = list(getattr(response, "output", None) or [])
    tool_calls = []
    text_parts: List[str] = []
    for item in output_items:
        data = _as_mapping(item)
        item_type = data.get("type")
        if item_type == "function_call":
            tool_calls.append(
                _CompatToolCall(
                    id=str(data.get("call_id") or data.get("id") or ""),
                    name=str(data.get("name") or ""),
                    arguments=str(data.get("arguments") or ""),
                )
            )
        elif item_type == "message" or data.get("role") == "assistant":
            text_parts.append(_response_message_text(item, data))
    content = "".join(text_parts) or (getattr(response, "output_text", None) or None)
    if content == "":
        content = None
    message = _CompatMessage(content=content, tool_calls=tool_calls or None, responses_output=output_items)
    usage_src = getattr(response, "usage", None)
    prompt_tokens = int(getattr(usage_src, "input_tokens", 0) or getattr(usage_src, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage_src, "output_tokens", 0) or getattr(usage_src, "completion_tokens", 0) or 0)
    status = str(getattr(response, "status", "") or "")
    finish_reason = "tool_calls" if tool_calls else ("length" if status == "incomplete" else "stop")
    return SimpleNamespace(
        id=getattr(response, "id", None),
        model=getattr(response, "model", None) or model,
        choices=[SimpleNamespace(index=0, message=message, finish_reason=finish_reason)],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def _response_message_text(item: Any, data: Mapping[str, Any]) -> str:
    content = data.get("content")
    if isinstance(content, str):
        return content
    parts: List[str] = []
    for part in content or []:
        part_data = _as_mapping(part)
        text = part_data.get("text")
        if text:
            parts.append(str(text))
    if parts:
        return "".join(parts)
    return str(getattr(item, "text", "") or "")


class _CompatToolCall:
    def __init__(self, *, id: str, name: str, arguments: str):
        self.id = id
        self.type = "function"
        self.function = SimpleNamespace(name=name, arguments=arguments)

    def model_dump(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


class _CompatMessage:
    def __init__(self, *, content: Optional[str], tool_calls: Optional[List[_CompatToolCall]], responses_output: List[Any]):
        self.role = "assistant"
        self.content = content
        self.tool_calls = tool_calls
        self._responses_output = responses_output

    def model_dump(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = [tool_call.model_dump() for tool_call in self.tool_calls]
        return payload


def _as_mapping(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        try:
            dumped = value.model_dump()
            if isinstance(dumped, Mapping):
                return dict(dumped)
        except Exception:
            pass
    data: Dict[str, Any] = {}
    for key in (
        "role",
        "content",
        "tool_calls",
        "tool_call_id",
        "call_id",
        "name",
        "arguments",
        "type",
        "function",
        "id",
        "encrypted_content",
        "summary",
        "text",
        "description",
        "parameters",
        "strict",
    ):
        if hasattr(value, key):
            data[key] = getattr(value, key)
    return data


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            else:
                parts.append(str(_as_mapping(part).get("text") or ""))
        return "".join(parts)
    return str(content)
