"""Адаптация агентов и плагинов для Claude Code."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .. import config
from .common import (
    AdapterError,
    _exclude_plugin_skills,
    _plugin_manifest,
    _replace_dir,
    _source_metadata,
    _validate_internal_symlinks,
    _write_agent,
    _yaml_quote,
    data_dir,
)


def render_claude_agent(source: Path) -> str:
    meta, body = _source_metadata(source)
    name = str(meta.get("name") or source.stem).strip()
    description = str(meta.get("description") or "").strip()
    if not name or not description or not body.strip():
        raise AdapterError(f"{source}: агенту нужны name, description и инструкции")
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {_yaml_quote(description)}\n"
        "model: inherit\n"
        "---\n\n"
        f"{body.rstrip()}\n"
    )


def materialize_agent(source: Path, name: str | None = None) -> Path:
    name = name or source.stem
    destination = data_dir() / "generated" / "claude" / "agents" / f"{name}.md"
    return _write_agent(render_claude_agent(source), destination)


def claude_agent(agent: config.Agent) -> Path:
    if agent.path.suffix == ".md":
        return agent.path
    return materialize_agent(agent.path, agent.name)


def claude_plugin(plugin: config.Plugin, *, destination: Path | None = None) -> Path:
    """Подготовить marketplace для Claude с общими исключениями навыков."""
    source = (
        plugin.path
        if (plugin.path / ".claude-plugin").is_dir()
        else plugin.platform_paths["claude"]
    )
    if not plugin.exclude_skills:
        return source
    destination = (
        destination or data_dir() / "generated" / "claude" / "plugins" / plugin.plugin
    )
    staged = destination.with_name(destination.name + ".next")
    if staged.exists():
        shutil.rmtree(staged)
    _validate_internal_symlinks(source, plugin.path)
    shutil.copytree(source, staged, ignore=shutil.ignore_patterns(".git"))
    native = staged / plugin.platform_paths["claude"].relative_to(source)
    manifest_path = native / ".claude-plugin" / "plugin.json"
    manifest = _plugin_manifest(native, "claude")
    marketplace_path = staged / ".claude-plugin" / "marketplace.json"
    marketplace = config._json_object(marketplace_path)
    # Marketplace может задавать собственный source и inline-список skills.
    for entry in marketplace.get("plugins", []):
        if entry.get("name") != plugin.plugin or "skills" not in entry:
            continue
        entry_source = entry.get("source", "./")
        if isinstance(entry_source, dict):
            entry_source = entry_source.get("path", "./")
        entry_root = (staged / entry_source).resolve()
        entry_root.relative_to(staged.resolve())
        _exclude_plugin_skills(entry_root, "claude", entry, plugin.exclude_skills)
    _exclude_plugin_skills(native, "claude", manifest, plugin.exclude_skills)
    if manifest_path.is_file():
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        )
    if marketplace_path.is_file():
        marketplace_path.write_text(
            json.dumps(marketplace, indent=2, ensure_ascii=False) + "\n"
        )
    _replace_dir(staged, destination)
    return destination
