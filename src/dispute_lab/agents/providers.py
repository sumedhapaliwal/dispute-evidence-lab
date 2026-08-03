"""Model provider interface and the Anthropic adapter.

Live calls need the optional ``llm`` extra, a credential, an explicit model
identifier and an explicit opt-in to paid calls. Nothing here picks a model.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

MODEL_ENV = "DISPUTE_LAB_MODEL"
ALLOW_PAID_ENV = "DISPUTE_LAB_ALLOW_PAID_CALLS"
INPUT_PRICE_ENV = "DISPUTE_LAB_PRICE_INPUT_PER_MTOK"
OUTPUT_PRICE_ENV = "DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK"
_CREDENTIAL_ENVS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class ProviderError(Exception):
    pass


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict


@dataclass
class ModelTurn:
    stop_reason: str
    assistant_content: Any
    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    served_model: str | None = None


class ModelProvider(Protocol):
    name: str
    model: str

    def complete(
        self, system: str, messages: list[dict], tools: list[dict], max_tokens: int, timeout: float
    ) -> ModelTurn: ...


@dataclass(frozen=True)
class LLMStatus:
    available: bool
    model: str | None
    missing: tuple[str, ...]


def llm_status(env: Mapping[str, str] | None = None, sdk_installed: bool | None = None) -> LLMStatus:
    """Report whether a live run is possible. Never reads or returns secret values."""
    env = os.environ if env is None else env
    if sdk_installed is None:
        sdk_installed = importlib.util.find_spec("anthropic") is not None
    missing = []
    if not sdk_installed:
        missing.append("the anthropic package (install the 'llm' extra)")
    if not any(env.get(name) for name in _CREDENTIAL_ENVS):
        missing.append("a credential (ANTHROPIC_API_KEY)")
    model = env.get(MODEL_ENV) or None
    if not model:
        missing.append(f"a model identifier ({MODEL_ENV})")
    if env.get(ALLOW_PAID_ENV) != "1":
        missing.append(f"permission for paid calls ({ALLOW_PAID_ENV}=1)")
    return LLMStatus(not missing, model, tuple(missing))


def estimate_cost(
    input_tokens: int, output_tokens: int, env: Mapping[str, str] | None = None
) -> float | None:
    """Cost from user-supplied prices; ``None`` (unavailable) when prices are not set."""
    env = os.environ if env is None else env
    try:
        input_price = float(env[INPUT_PRICE_ENV])
        output_price = float(env[OUTPUT_PRICE_ENV])
    except (KeyError, ValueError):
        return None
    return round((input_tokens * input_price + output_tokens * output_price) / 1_000_000, 6)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str, client: Any | None = None) -> None:
        self.model = model
        if client is None:
            import anthropic

            client = anthropic.Anthropic(max_retries=2)
        self._client = client

    def complete(
        self, system: str, messages: list[dict], tools: list[dict], max_tokens: int, timeout: float
    ) -> ModelTurn:
        try:
            response = self._client.with_options(timeout=timeout).messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                tools=tools,
                messages=messages,
            )
        except Exception as exc:  # SDK errors carry no secrets in their class name
            status = getattr(exc, "status_code", None)
            raise ProviderError(f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "")) from exc
        calls = [
            ToolCall(block.id, block.name, dict(block.input))
            for block in response.content
            if block.type == "tool_use"
        ]
        usage = response.usage
        input_tokens = usage.input_tokens
        for extra in ("cache_creation_input_tokens", "cache_read_input_tokens"):
            input_tokens += getattr(usage, extra, None) or 0
        return ModelTurn(
            stop_reason=response.stop_reason,
            assistant_content=response.content,
            tool_calls=calls,
            text="".join(b.text for b in response.content if b.type == "text"),
            input_tokens=input_tokens,
            output_tokens=usage.output_tokens,
            served_model=response.model,
        )
