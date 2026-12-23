"""Concrete provider adapter registry (§12).

Endpoints and models come from gateway.yaml — no hard-coded endpoints or keys
(§10/§14). gemini is a standalone adapter with explicit capability declarations.
"""

from __future__ import annotations

from collections.abc import Callable

from ..domain.model import ConcreteModel
from .base import ProviderAdapter
from .gemini import GeminiAdapter
from .openai_compatible import OpenAiCompatibleAdapter

AdapterFactory = Callable[[str, str, list[ConcreteModel]], ProviderAdapter]

ADAPTER_FACTORIES: dict[str, AdapterFactory] = {
    "openai_compatible": OpenAiCompatibleAdapter,
    "amd": OpenAiCompatibleAdapter,
    "modelscope": OpenAiCompatibleAdapter,
    "opencode": OpenAiCompatibleAdapter,
    "gemini": GeminiAdapter,
}


def build_adapter(kind: str, provider_id: str, base_url: str, models: list[ConcreteModel]) -> ProviderAdapter:
    factory = ADAPTER_FACTORIES.get(kind)
    if factory is None:
        raise KeyError(f"unknown provider type: {kind}")
    return factory(provider_id, base_url, models)
