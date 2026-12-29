"""Versioned system prompt.

Implements: T-109, T-125, FR-ASK-01
"""

from __future__ import annotations

from pathlib import Path

from merchandising_assistant.domain.errors import ConfigError

PROMPT_VERSION = "v3"


def system_prompt(config_dir: Path) -> str:
    path = config_dir / "prompts" / f"system_{PROMPT_VERSION}.txt"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read prompt {path.name}") from exc
