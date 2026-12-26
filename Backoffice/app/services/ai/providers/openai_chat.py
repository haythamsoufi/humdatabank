"""
OpenAI implementation of the chat completion provider interface.
"""

import logging
from typing import Any, Dict, List, Optional

from app.services.ai.providers.base import ChatCompletionProvider

logger = logging.getLogger(__name__)


class OpenAIChatCompletionProvider(ChatCompletionProvider):
    """OpenAI API chat completion provider."""

    def __init__(
        self,
        *,
        api_key: str,
        default_model: Optional[str] = None,
        timeout_sec: int = 60,
    ):
        if not api_key:
            raise ValueError("OPENAI_API_KEY required for OpenAI chat provider")
        from app.services.ai.ai_settings import DEFAULT_CHAT_MODEL, resolve_chat_model
        from app.services.ai.providers.openai_client import get_openai_client

        # Agent stack disables SDK retries; long multi-step flows handle fallbacks themselves.
        self._client = get_openai_client(api_key=api_key, timeout=timeout_sec, max_retries=0, cache=False)
        self._default_model = resolve_chat_model(default_model or DEFAULT_CHAT_MODEL)

    @property
    def sdk_client(self):
        """Underlying OpenAI SDK client (for call sites that still need direct access)."""
        return self._client

    def create(
        self,
        messages: List[Dict[str, Any]],
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        """Create a chat completion via OpenAI API."""
        model_name = model or self._default_model
        kwargs.setdefault("model", model_name)
        kwargs.setdefault("messages", messages)
        return self._client.chat.completions.create(**kwargs)
