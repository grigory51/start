"""Адаптеры общего каталога AI; реализации разделены по клиентам."""

from __future__ import annotations

from pathlib import Path

from . import claude, codex, kimi
from .claude import claude_agent, claude_plugin, render_claude_agent
from .codex import (
    codex_agent,
    codex_plugin,
    codex_skill,
    materialize_skill,
    normalized_skill_text,
    render_codex_agent,
    validate_codex_plugin,
)
from .common import (
    PLATFORMS,
    AdapterError,
    _skill_roots,
    agent_skill_warnings,
    data_dir,
    platform_available,
    supports,
)

__all__ = [
    "PLATFORMS",
    "AdapterError",
    "_skill_roots",
    "agent_skill_warnings",
    "claude_agent",
    "claude_plugin",
    "codex_agent",
    "codex_plugin",
    "codex_skill",
    "data_dir",
    "materialize_agent",
    "materialize_skill",
    "normalized_skill_text",
    "platform_available",
    "render_claude_agent",
    "render_codex_agent",
    "supports",
    "validate_codex_plugin",
]


def materialize_agent(source: Path, platform: str, name: str | None = None) -> Path:
    adapter = {"claude": claude, "codex": codex, "kimi": kimi}[platform]
    return adapter.materialize_agent(source, name)
