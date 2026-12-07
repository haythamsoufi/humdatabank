"""
OpenAI implementation of the embedding provider interface.

Retry policy (AI-5/AI-6): this class owns the *only* retry layer. The shared OpenAI client is
built with ``max_retries=0`` so the SDK does not stack its own retries on top of ours (the old
setup could issue 3 provider attempts x 3 SDK attempts per call). Transient failures are
classified by exception type / HTTP status via ``is_retryable_openai_error`` — never by
substring-matching the message.

Output contract (AI-8): ``generate_embeddings_batch`` returns exactly one vector per input text,
in input order. Blank inputs are rejected up front (callers must drop or map them) instead of
being silently skipped, which used to shift every following vector onto the wrong chunk.
"""

import logging
import random
import time
from typing import Any, List, Optional, Sequence, Tuple

from app.services.ai.providers.base import EmbeddingProvider
from app.services.ai.providers.openai_client import (
    OpenAIClientUnavailable,
    get_openai_client,
    is_retryable_openai_error,
)

logger = logging.getLogger(__name__)

_RETRY_MAX_ATTEMPTS = 3
_RETRY_BASE_DELAY_SECONDS = 1.0
_RETRY_MAX_DELAY_SECONDS = 16.0


def _is_retryable_error(exc: BaseException) -> bool:
    """Backward-compatible alias for :func:`is_retryable_openai_error` (type/status based)."""
    return is_retryable_openai_error(exc)


def blank_indices(texts: Sequence[Any]) -> List[int]:
    """Indices of inputs that are not a non-empty string."""
    return [i for i, t in enumerate(texts) if not isinstance(t, str) or not t.strip()]


def order_embeddings_by_index(items: Sequence[Any], expected: int) -> List[List[float]]:
    """Return embedding vectors in input order and verify one vector per input.

    The API tags each item with ``index``; sort by it when present so a re-ordered response can
    never attach vectors to the wrong text.
    """
    indexed = [(getattr(item, "index", None), item) for item in items]
    if indexed and all(isinstance(ix, int) for ix, _ in indexed):
        indexed.sort(key=lambda pair: pair[0])
    vectors = [item.embedding for _, item in indexed]
    if len(vectors) != int(expected):
        raise RuntimeError(f"Embedding API returned {len(vectors)} vectors for {expected} inputs")
    return vectors


class OpenAIEmbeddingProvider(EmbeddingProvider):
    """OpenAI API embedding provider with retry and cost tracking."""

    def __init__(
        self,
        *,
        model: str,
        dimensions: int,
        api_key: str,
        timeout_sec: int = 60,
        pricing: Optional[dict] = None,
        max_attempts: Optional[int] = None,
    ):
        self.model = model
        self._dimensions = dimensions
        self._timeout_sec = timeout_sec
        # Optional override; otherwise use centralized ai_pricing at call time
        self._pricing_override = pricing
        try:
            attempts = int(max_attempts) if max_attempts is not None else _RETRY_MAX_ATTEMPTS
        except (TypeError, ValueError):
            attempts = _RETRY_MAX_ATTEMPTS
        self._max_attempts = max(1, attempts)
        self._client = None
        self._init_client(api_key)

    def _init_client(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("OPENAI_API_KEY required for OpenAI embedding provider")
        try:
            # max_retries=0: the provider's _with_retry is the single retry layer.
            self._client = get_openai_client(
                role="embedding",
                timeout=self._timeout_sec,
                max_retries=0,
                api_key=api_key,
            )
            logger.debug(
                "Initialized OpenAI embedding provider: model=%s, dimensions=%s",
                self.model, self._dimensions,
            )
        except OpenAIClientUnavailable as exc:
            raise RuntimeError(f"OpenAI client unavailable: {exc}") from exc

    def get_dimensions(self) -> int:
        return self._dimensions

    def get_model_name(self) -> str:
        return self.model

    def _cost_per_token(self) -> float:
        """Cost per token (USD); uses override or centralized pricing."""
        if self._pricing_override and self.model in self._pricing_override:
            v = self._pricing_override[self.model]
            return float(v) / 1_000_000 if v > 0.001 else v
        from app.utils.ai.ai_pricing import get_embedding_pricing
        return get_embedding_pricing(self.model)

    def _truncate_text(self, text: str, max_tokens: int = 8000) -> str:
        try:
            import tiktoken
            enc = tiktoken.get_encoding("cl100k_base")
            tokens = enc.encode(text)
            if len(tokens) > max_tokens:
                return enc.decode(tokens[:max_tokens])
            return text
        except ImportError:
            max_chars = max_tokens * 4
            return text[:max_chars] if len(text) > max_chars else text

    def _with_retry(self, api_call, description: str = "embedding"):
        last_exc = None
        attempts_made = 0
        max_attempts = getattr(self, "_max_attempts", None) or _RETRY_MAX_ATTEMPTS
        for attempt in range(1, max_attempts + 1):
            attempts_made = attempt
            try:
                return api_call()
            except Exception as exc:
                last_exc = exc
                if attempt == max_attempts or not is_retryable_openai_error(exc):
                    break
                delay = min(
                    _RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
                    _RETRY_MAX_DELAY_SECONDS,
                )
                wait = delay + delay * random.random()
                logger.warning(
                    "Embedding API transient error attempt %d/%d (%s). Retry in %.1fs: %s",
                    attempt, max_attempts, description, wait, exc,
                )
                time.sleep(wait)
        raise RuntimeError(f"OpenAI {description} failed after {attempts_made} attempt(s): {last_exc}")

    def generate_embedding(self, text: str) -> Tuple[List[float], float]:
        if not text or not text.strip():
            raise ValueError("Cannot generate embedding for empty text")
        text = self._truncate_text(text, max_tokens=8000)

        def api_call():
            resp = self._client.embeddings.create(
                model=self.model,
                input=text,
                timeout=self._timeout_sec,
            )
            emb = resp.data[0].embedding
            tokens = resp.usage.total_tokens
            cost = tokens * self._cost_per_token()
            return emb, cost

        return self._with_retry(api_call, description="single embedding")

    def generate_embeddings_batch(self, texts: List[str]) -> Tuple[List[List[float]], float]:
        if not texts:
            return [], 0.0
        blanks = blank_indices(texts)
        if blanks:
            raise ValueError(f"Cannot embed empty text at index(es) {blanks[:10]}")
        truncated = [self._truncate_text(t, max_tokens=8000) for t in texts]

        def api_call():
            resp = self._client.embeddings.create(
                model=self.model,
                input=truncated,
                timeout=self._timeout_sec,
            )
            embeddings = order_embeddings_by_index(resp.data, len(truncated))
            tokens = resp.usage.total_tokens
            cost = tokens * self._cost_per_token()
            return embeddings, cost

        return self._with_retry(api_call, description="batch embedding")
