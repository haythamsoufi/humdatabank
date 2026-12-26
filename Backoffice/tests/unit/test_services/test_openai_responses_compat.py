"""Chat Completions compatibility for GPT-6 tool calling via the Responses API."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from app.services.ai.providers.openai_responses_compat import wrap_openai_client


def _inner_client(*, chat_create=None, responses_create=None):
    chat_create = chat_create or MagicMock(return_value=SimpleNamespace(ok="chat"))
    responses_create = responses_create or MagicMock()
    return SimpleNamespace(
        timeout=25,
        max_retries=0,
        chat=SimpleNamespace(completions=SimpleNamespace(create=chat_create)),
        responses=SimpleNamespace(create=responses_create),
    )


def test_plain_chat_stays_on_chat_completions_and_remaps_shutdown_model():
    chat_create = MagicMock(return_value=SimpleNamespace(ok="chat"))
    client = wrap_openai_client(_inner_client(chat_create=chat_create))

    result = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.2,
        max_tokens=40,
    )

    assert result.ok == "chat"
    kwargs = chat_create.call_args.kwargs
    assert kwargs["model"] == "gpt-6.1-terra"
    assert "temperature" not in kwargs
    assert "max_tokens" not in kwargs
    assert kwargs["max_completion_tokens"] == 40
    assert client.timeout == 25


def test_tool_calls_use_responses_api_and_round_trip_chat_shape():
    responses_create = MagicMock(
        return_value=SimpleNamespace(
            id="resp_1",
            model="gpt-6.1-terra",
            status="completed",
            output_text="",
            output=[
                SimpleNamespace(type="reasoning", id="rs_1", encrypted_content="enc", summary=[]),
                SimpleNamespace(
                    type="function_call",
                    call_id="call_1",
                    name="ping",
                    arguments="{}",
                ),
            ],
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        )
    )
    chat_create = MagicMock()
    client = wrap_openai_client(_inner_client(chat_create=chat_create, responses_create=responses_create))

    first = client.chat.completions.create(
        model="gpt-6.1-terra",
        messages=[{"role": "user", "content": "Call ping"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "description": "Return pong",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        tool_choice="auto",
        max_completion_tokens=64,
        temperature=0.7,
    )

    chat_create.assert_not_called()
    request = responses_create.call_args.kwargs
    assert request["model"] == "gpt-6.1-terra"
    assert request["store"] is False
    assert request["tools"][0]["name"] == "ping"
    assert "temperature" not in request
    assert request["max_output_tokens"] == 64
    assert first.choices[0].message.tool_calls[0].id == "call_1"
    assert first.choices[0].message.tool_calls[0].function.name == "ping"
    assert first.usage.prompt_tokens == 11
    assert first.usage.completion_tokens == 7

    responses_create.return_value = SimpleNamespace(
        id="resp_2",
        model="gpt-6.1-terra",
        status="completed",
        output_text="pong",
        output=[
            SimpleNamespace(
                type="message",
                role="assistant",
                content=[SimpleNamespace(type="output_text", text="pong")],
            )
        ],
        usage=SimpleNamespace(input_tokens=20, output_tokens=3),
    )
    second = client.chat.completions.create(
        model="gpt-6.1-terra",
        messages=[
            {"role": "user", "content": "Call ping"},
            first.choices[0].message,
            {"role": "tool", "tool_call_id": "call_1", "content": "pong"},
        ],
        max_completion_tokens=64,
    )

    follow_up = responses_create.call_args.kwargs
    replayed_types = [item.get("type") or item.get("role") for item in follow_up["input"]]
    assert "reasoning" in replayed_types
    assert "function_call" in replayed_types
    assert any(item.get("type") == "function_call_output" for item in follow_up["input"])
    assert second.choices[0].message.content == "pong"
    assert second.choices[0].finish_reason == "stop"


def test_tool_history_from_model_dump_is_converted():
    responses_create = MagicMock(
        return_value=SimpleNamespace(
            id="resp_3",
            model="gpt-6.1-terra",
            status="completed",
            output_text="done",
            output=[
                SimpleNamespace(
                    type="message",
                    role="assistant",
                    content=[SimpleNamespace(type="output_text", text="done")],
                )
            ],
            usage=SimpleNamespace(input_tokens=4, output_tokens=1),
        )
    )
    client = wrap_openai_client(_inner_client(responses_create=responses_create))
    dumped = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_9", "type": "function", "function": {"name": "ping", "arguments": "{}"}}
        ],
    }

    client.chat.completions.create(
        model="gpt-6.1-terra",
        messages=[
            {"role": "user", "content": "Call ping"},
            dumped,
            {"role": "tool", "tool_call_id": "call_9", "content": "pong"},
        ],
    )

    types = [item.get("type") for item in responses_create.call_args.kwargs["input"]]
    assert "function_call" in types
    assert "function_call_output" in types
