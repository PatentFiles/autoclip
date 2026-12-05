"""Shared first-launch provider choice for the Windows and macOS installers."""

from __future__ import annotations

import os
import sys
from urllib.parse import urlsplit

from . import config, paths

CHOICES = {"1": "ollama", "2": "anthropic", "3": "openai", "4": "gemini"}


def choose() -> None:
    if paths.config_path().exists():
        print("Using the highlight provider saved in AutoClip settings.")
        return
    value = os.environ.get("AUTOCLIP_SETUP_PROVIDER", "")
    if value and value not in CHOICES.values():
        raise ValueError("AUTOCLIP_SETUP_PROVIDER must be ollama, anthropic, openai, or gemini.")
    if not value:
        print(
            "Choose how AutoClip will find highlights. Transcription and editing "
            "run on this computer.\n  1. Local Ollama model (default, downloads "
            "the model)\n  2. Anthropic API\n  3. OpenAI or compatible API\n  4. "
            "Google Gemini "
            "API"
        )
        while not value:
            try:
                answer = input("Enter 1, 2, 3 or 4 [1]: ").strip().lower() or "1"
            except EOFError:
                answer = "1"
            value = CHOICES.get(answer, answer if answer in CHOICES.values() else "")
    settings = config.load()
    settings.active_provider = value
    config.save(settings)
    if value != "ollama":
        print("Open Settings in AutoClip to enter your API key and select an available model.")
    else:
        print("Setting up the local highlight model.")


def local_model() -> str:
    settings = config.load()
    if settings.active_provider != "ollama":
        return ""
    provider = settings.provider("ollama")
    url = urlsplit(provider.base_url or "http://127.0.0.1:11434")
    # Custom endpoints and remote servers are managed by their owner.
    if (
        url.scheme != "http"
        or url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or url.port != 11434
    ):
        return ""
    return provider.model.strip()


def main(args) -> None:
    if args == ["choose"]:
        choose()
    elif args == ["local-model"]:
        print(local_model())
    else:
        raise SystemExit("Use choose or local-model.")


if __name__ == "__main__":
    main(sys.argv[1:])
