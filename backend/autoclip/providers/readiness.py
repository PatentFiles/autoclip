"""Validate the selected highlight provider without generating text or switching vendors."""

import asyncio

from ..config import Settings
from . import LLMProvider, ProviderError, ProviderStatus, build_provider


async def ensure_highlight_provider(
    settings: Settings, provider: LLMProvider | None = None
) -> ProviderStatus:
    provider = provider or build_provider(settings.active_provider, settings)
    hint = (
        "Open Settings to configure this provider, or choose an installed "
        "Ollama model for local "
        "processing."
    )
    try:
        status = await asyncio.wait_for(provider.health_check(), timeout=12)
    except TimeoutError as exc:
        raise ProviderError(
            f"{provider.name} timed out during the connection check.",
            provider=provider.name,
            hint=hint,
        ) from exc
    except Exception as exc:
        raise ProviderError(
            f"Could not check {provider.name}.", provider=provider.name, hint=hint
        ) from exc
    if not status.available:
        raise ProviderError(
            f"Highlight provider {provider.name} is unavailable. {status.detail}",
            provider=provider.name,
            hint=hint,
        )
    return status
