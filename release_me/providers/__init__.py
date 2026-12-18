"""Provider registry."""

from __future__ import annotations

from .base import ProviderSet
from .mock import build_mock_set

_REGISTRY = {"mock": build_mock_set}


def get_provider_set(name: str) -> ProviderSet:
    try:
        return _REGISTRY[name]()
    except KeyError:
        raise ValueError(
            f"Unknown provider set '{name}'. Available: {', '.join(sorted(_REGISTRY))}"
        ) from None
