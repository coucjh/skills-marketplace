"""Async Anthropic client wrapper with prompt caching + structured parsing."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Generic, TypeVar

from anthropic import AsyncAnthropic
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


# Per-model pricing — USD per 1M tokens. Approximate; refresh from
# platform.claude.com if billing accuracy matters.
_MODEL_PRICING: dict[str, dict[str, float]] = {
    "claude-sonnet-4-6": {
        "input": 3.00,
        "output": 15.00,
        "cache_write": 3.75,
        "cache_read": 0.30,
    },
    "claude-haiku-4-5": {
        "input": 1.00,
        "output": 5.00,
        "cache_write": 1.25,
        "cache_read": 0.10,
    },
    "claude-opus-4-7": {
        "input": 5.00,
        "output": 25.00,
        "cache_write": 6.25,
        "cache_read": 0.50,
    },
}


def _pricing_for(model: str) -> dict[str, float]:
    return _MODEL_PRICING.get(model, _MODEL_PRICING["claude-sonnet-4-6"])


# Back-compat alias used elsewhere in the codebase.
_PRICING_USD_PER_MTOK = _MODEL_PRICING["claude-sonnet-4-6"]


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "TokenUsage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens
        self.cost_usd += other.cost_usd


def _compute_cost(usage: TokenUsage, model: str) -> float:
    p = _pricing_for(model)
    return (
        usage.input_tokens * p["input"]
        + usage.output_tokens * p["output"]
        + usage.cache_creation_input_tokens * p["cache_write"]
        + usage.cache_read_input_tokens * p["cache_read"]
    ) / 1_000_000


@dataclass
class LLMCallResult(Generic[T]):
    output: T
    usage: TokenUsage


class LLMClient:
    """Thin wrapper around AsyncAnthropic for structured, cached, parsed calls."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        max_concurrent: int = 5,
        max_retries: int = 5,
    ) -> None:
        self._model = model
        # Anthropic SDK auto-reads ANTHROPIC_API_KEY if api_key is None.
        self._client = AsyncAnthropic(api_key=api_key, max_retries=max_retries)
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def parse(
        self,
        *,
        system: str,
        user: str,
        output_type: type[T],
        max_tokens: int = 4096,
        model: str | None = None,
    ) -> LLMCallResult[T]:
        """Call the model with a cached system prompt and parse into `output_type`.

        `system` is placed in a cache_control block so repeated calls with the
        same prompt hit the cache (~10x cheaper on input). Pass `model` to
        override the client's default for this single call (useful for
        routing the cheap classifier call to a smaller model).
        """
        effective_model = model or self._model
        async with self._semaphore:
            response = await self._client.messages.parse(
                model=effective_model,
                max_tokens=max_tokens,
                system=[
                    {
                        "type": "text",
                        "text": system,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": user}],
                output_format=output_type,
            )

        usage = TokenUsage(
            input_tokens=getattr(response.usage, "input_tokens", 0) or 0,
            output_tokens=getattr(response.usage, "output_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(
                response.usage, "cache_creation_input_tokens", 0
            ) or 0,
            cache_read_input_tokens=getattr(
                response.usage, "cache_read_input_tokens", 0
            ) or 0,
        )
        usage.cost_usd = _compute_cost(usage, effective_model)
        return LLMCallResult(output=response.parsed_output, usage=usage)

    async def aclose(self) -> None:
        await self._client.close()
