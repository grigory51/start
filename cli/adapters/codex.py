"""Адаптация навыков, агентов и плагинов для Codex."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import tomlkit

from .. import config
from .common import (
    AdapterError,
    _exclude_plugin_skills,
    _plugin_manifest,
    _replace_dir,
    _skill_roots,
    _source_metadata,
    _validate_internal_symlinks,
    _write_agent,
    _yaml_quote,
    data_dir,
)

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def normalized_skill_text(source: Path) -> str:
    """Return a Codex-compatible SKILL.md with only name/description metadata."""
    meta, body = _source_metadata(source)
    name = str(meta.get("name") or source.parent.name).strip()
    description = str(meta.get("description") or "").strip()
    if not _NAME_RE.fullmatch(name):
        raise AdapterError(f"{source}: некорректное имя скила {name!r}")
    if not description:
        raise AdapterError(f"{source}: в frontmatter отсутствует description")
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {_yaml_quote(description)}\n"
        "---\n\n"
        f"{body.rstrip()}\n"
    )


def materialize_skill(
    source: Path,
    destination: Path,
    *,
    allowed_root: Path | None = None,
) -> Path:
    """Copy a complete skill and normalize SKILL.md atomically."""
    _validate_internal_symlinks(source, allowed_root or source)
    staged = destination.with_name(destination.name + ".next")
    if staged.exists():
        shutil.rmtree(staged)
    shutil.copytree(source, staged)
    staged_skill = staged / "SKILL.md"
    if staged_skill.is_symlink():
        staged_skill.unlink()
    staged_skill.write_text(normalized_skill_text(source / "SKILL.md"))
    _replace_dir(staged, destination)
    return destination


def codex_skill(skill: config.Skill, *, dry_run: bool = False) -> Path:
    skill_file = skill.path / "SKILL.md"
    normalized = normalized_skill_text(skill_file)
    if skill_file.read_text(errors="replace") == normalized:
        return skill.path

    destination = data_dir() / "generated" / "codex" / "skills" / skill.name
    if dry_run:
        return destination

    staged = destination.with_name(destination.name + ".next")
    if staged.exists() or staged.is_symlink():
        if staged.is_dir() and not staged.is_symlink():
            shutil.rmtree(staged)
        else:
            staged.unlink()
    staged.mkdir(parents=True)
    (staged / "SKILL.md").write_text(normalized)
    for source in skill.path.iterdir():
        if source.name == "SKILL.md":
            continue
        (staged / source.name).symlink_to(source)
    _replace_dir(staged, destination)
    return destination


def render_codex_agent(source: Path) -> str:
    meta, body = _source_metadata(source)
    name = str(meta.get("name") or source.stem).strip()
    description = str(meta.get("description") or "").strip()
    if not name or not description or not body.strip():
        raise AdapterError(f"{source}: агенту нужны name, description и инструкции")

    instructions = body.rstrip()
    skills = meta.get("skills")
    if isinstance(skills, list) and skills:
        names = ", ".join(str(item) for item in skills)
        instructions += (
            f"\n\nПо задаче используй релевантные доступные навыки из набора: {names}."
        )

    tools = str(meta.get("tools") or "")
    is_orchestrator = "Agent(" in tools
    can_write = is_orchestrator or any(token in tools for token in ("Write", "Edit"))

    doc = tomlkit.document()
    doc["name"] = name
    doc["description"] = description
    doc["developer_instructions"] = tomlkit.string(instructions, multiline=True)
    doc["sandbox_mode"] = "workspace-write" if can_write else "read-only"
    codex_model = str(meta.get("codex_model") or "").strip()
    codex_reasoning_effort = str(meta.get("codex_reasoning_effort") or "").strip()
    if codex_model:
        doc["model"] = codex_model
    if codex_reasoning_effort:
        doc["model_reasoning_effort"] = codex_reasoning_effort
    return tomlkit.dumps(doc)


def materialize_agent(source: Path, name: str | None = None) -> Path:
    name = name or source.stem
    destination = data_dir() / "generated" / "codex" / "agents" / f"{name}.toml"
    return _write_agent(render_codex_agent(source), destination)


def codex_agent(agent: config.Agent) -> Path:
    if agent.path.suffix == ".toml":
        return agent.path
    return materialize_agent(agent.path, agent.name)


def _copy_optional(source_root: Path, destination: Path, name: str) -> None:
    source = source_root / name
    if not source.exists():
        return
    target = destination / name
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


_HOOK_ADAPTER = r"""#!/usr/bin/env python3
import json, os, re, subprocess, sys
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
commands = json.load(open(os.path.join(root, "hooks", "original-commands.json")))
payload = json.load(sys.stdin)
entry = commands[int(sys.argv[1])]
env = dict(os.environ, PLUGIN_ROOT=root, CLAUDE_PLUGIN_ROOT=root)

def expand(value, payload):
    value = value.replace("${CLAUDE_PLUGIN_ROOT}", root).replace("${PLUGIN_ROOT}", root)
    for match in re.findall(r"\$\{((?:tool_input|tool_response)(?:\.[^}]+)+)\}", value):
        current = payload
        for part in match.split("."):
            current = current.get(part, "") if isinstance(current, dict) else ""
        value = value.replace("${" + match + "}", str(current))
    return value

payloads = [payload]
if payload.get("tool_name") == "apply_patch":
    patch = payload.get("tool_input", {}).get("command", "")
    paths = re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch, re.M)
    payloads = []
    for path in paths:
        item = dict(payload)
        item["tool_name"] = "Write"
        item["tool_input"] = {"file_path": os.path.abspath(os.path.join(payload.get("cwd", "."), path))}
        payloads.append(item)
for item in payloads:
    if isinstance(entry, str):
        command = entry
        command_env = dict(env)
        for index, match in enumerate(re.findall(r"\$\{((?:tool_input|tool_response)(?:\.[^}]+)+)\}", command)):
            variable = f"START_HOOK_VALUE_{index}"
            command_env[variable] = expand("${" + match + "}", item)
            command = command.replace("${" + match + "}", "${" + variable + "}")
        shell = True
    else:
        command = [
            expand(str(entry["command"]), item),
            *(expand(str(arg), item) for arg in entry["args"]),
        ]
        command_env = env
        shell = False
    result = subprocess.run(command, shell=shell, input=json.dumps(item), text=True, env=command_env)
    if result.returncode:
        raise SystemExit(result.returncode)
"""


def _adapt_hooks(source: Path, destination: Path) -> None:
    if not source.is_file():
        return
    data = config._json_object(source)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return
    commands: list[str | dict[str, object]] = []
    for groups in hooks.values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            matcher = group.get("matcher")
            if isinstance(matcher, str) and "apply_patch" not in matcher:
                group["matcher"] = matcher + "|apply_patch"
            for hook in group.get("hooks", []):
                if not isinstance(hook, dict) or hook.get("type") != "command":
                    continue
                original = str(hook.get("command") or "")
                if not original:
                    continue
                index = len(commands)
                args = hook.get("args")
                commands.append(
                    {"command": original, "args": args}
                    if isinstance(args, list) and args
                    else original
                )
                hook["command"] = (
                    f'python3 "${{PLUGIN_ROOT}}/scripts/start-hook-adapter.py" {index}'
                )
                hook.pop("args", None)
    hook_dir = destination / "hooks"
    script_dir = destination / "scripts"
    if source.parent.name == "hooks":
        shutil.copytree(source.parent, hook_dir, dirs_exist_ok=True)
        copied_source = hook_dir / source.name
        if copied_source.is_file():
            copied_source.unlink()
    script_dir.mkdir(parents=True, exist_ok=True)
    (destination / "hooks.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    )
    (hook_dir / "original-commands.json").write_text(
        json.dumps(commands, indent=2, ensure_ascii=False) + "\n"
    )
    adapter = script_dir / "start-hook-adapter.py"
    adapter.write_text(_HOOK_ADAPTER)
    adapter.chmod(0o755)


def _legacy_codex_hooks(plugin_root: Path) -> Path | None:
    hooks = _plugin_manifest(plugin_root, "codex").get("hooks")
    if hooks is None:
        return None
    if not isinstance(hooks, str):
        raise AdapterError("hooks в plugin.json должен быть путём")
    source = (plugin_root / hooks).resolve()
    if not source.is_relative_to(plugin_root.resolve()) or not source.is_file():
        raise AdapterError(f"hooks в plugin.json не разрешается: {hooks}")
    return source


def _command_skill(source: Path, destination: Path) -> None:
    meta, body = _source_metadata(source)
    description = str(meta.get("description") or f"Run the {source.stem} workflow.")
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "SKILL.md").write_text(
        "---\n"
        f"name: {source.stem}\n"
        f"description: {_yaml_quote(description)}\n"
        "---\n\n"
        f"{body.rstrip()}\n"
    )


def _generate_codex_plugin(
    plugin: config.Plugin, destination: Path | None = None
) -> Path:
    """Generate a valid Codex bundle for a Claude-native plugin."""
    destination = (
        destination or data_dir() / "generated" / "codex" / "plugins" / plugin.plugin
    )
    staged = destination.with_name(destination.name + ".next")
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True)
    source_root = plugin.platform_paths.get("claude", plugin.path)
    _validate_internal_symlinks(source_root, plugin.path)
    source_manifest = _plugin_manifest(source_root, "claude")

    manifest = {
        "name": plugin.plugin,
        "version": str(source_manifest.get("version") or "0.0.0"),
        "description": str(
            source_manifest.get("description") or plugin.description or plugin.plugin
        ),
    }
    for key in ("author", "homepage", "repository", "license", "keywords"):
        if key in source_manifest:
            manifest[key] = source_manifest[key]
    author = manifest.get("author")
    if not isinstance(author, dict) or not str(author.get("name") or "").strip():
        author = {"name": "Upstream plugin author"}
        manifest["author"] = author
    display_name = plugin.plugin.replace("-", " ").title()
    inherited_interface = source_manifest.get("interface")
    if not isinstance(inherited_interface, dict):
        inherited_interface = {}
    description = manifest["description"]
    interface = {
        "displayName": display_name,
        "shortDescription": description[:120],
        "longDescription": description,
        "developerName": str(author["name"]),
        "category": "Productivity",
        "capabilities": [],
        "defaultPrompt": f"Help me use {display_name}.",
        **inherited_interface,
    }
    manifest["interface"] = interface

    skills = [
        skill
        for skill in _skill_roots(source_root, "claude")
        if skill.name not in plugin.exclude_skills
    ]
    commands_dir = source_root / "commands"
    if skills or commands_dir.is_dir():
        manifest["skills"] = "./skills/"
        for skill in skills:
            materialize_skill(
                skill,
                staged / "skills" / skill.name,
                allowed_root=plugin.path,
            )
        if commands_dir.is_dir():
            for command in sorted(commands_dir.glob("*.md")):
                if command.stem in plugin.exclude_skills:
                    continue
                _command_skill(command, staged / "skills" / command.stem)

    for name in ("scripts", "assets", "references", ".mcp.json", ".app.json"):
        _copy_optional(source_root, staged, name)
    if (staged / ".mcp.json").is_file():
        manifest["mcpServers"] = "./.mcp.json"
    if (staged / ".app.json").is_file():
        manifest["apps"] = "./.app.json"
    _adapt_hooks(source_root / "hooks" / "hooks.json", staged)

    manifest_dir = staged / ".codex-plugin"
    manifest_dir.mkdir()
    (manifest_dir / "plugin.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    )
    errors = validate_codex_plugin(staged, plugin.plugin)
    if errors:
        raise AdapterError("; ".join(errors))
    _replace_dir(staged, destination)
    return destination


def codex_plugin(
    plugin: config.Plugin, *, dry_run: bool = False, destination: Path | None = None
) -> Path:
    """Проверить или собрать автономный Codex bundle для plugin source."""
    native = plugin.platform_paths.get("codex")
    if dry_run:
        source_root = native or plugin.platform_paths.get("claude", plugin.path)
        _validate_internal_symlinks(source_root, plugin.path)
        if native:
            hooks = _legacy_codex_hooks(native)
            errors = validate_codex_plugin(
                native,
                plugin.plugin,
                allow_legacy_hooks=hooks is not None,
            )
            if errors:
                raise AdapterError("; ".join(errors))
            return native
        for skill in _skill_roots(source_root, "claude"):
            if skill.name in plugin.exclude_skills:
                continue
            normalized_skill_text(skill / "SKILL.md")
        return (
            destination
            or data_dir() / "generated" / "codex" / "plugins" / plugin.plugin
        )

    if not native:
        return _generate_codex_plugin(plugin, destination)

    skills = _skill_roots(native, "codex")
    declared = {(skill / "SKILL.md").resolve() for skill in skills}
    invalid_undeclared: list[Path] = []
    for skill_file in native.rglob("SKILL.md"):
        if skill_file.resolve() in declared:
            continue
        try:
            normalized_skill_text(skill_file)
        except AdapterError:
            invalid_undeclared.append(skill_file)

    destination = (
        destination or data_dir() / "generated" / "codex" / "plugins" / plugin.plugin
    )
    staged = destination.with_name(destination.name + ".next")
    if staged.exists():
        shutil.rmtree(staged)
    _validate_internal_symlinks(native, plugin.path)
    shutil.copytree(native, staged)
    manifest_path = staged / ".codex-plugin" / "plugin.json"
    manifest = config._json_object(manifest_path)
    _exclude_plugin_skills(staged, "codex", manifest, plugin.exclude_skills)
    hooks = _legacy_codex_hooks(native)
    if hooks:
        manifest.pop("hooks")
        _adapt_hooks(hooks, staged)
    if hooks or plugin.exclude_skills:
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        )
    for skill_file in invalid_undeclared:
        (staged / skill_file.relative_to(native)).unlink(missing_ok=True)
    errors = validate_codex_plugin(staged, plugin.plugin)
    if errors:
        raise AdapterError("; ".join(errors))
    _replace_dir(staged, destination)
    return destination


def validate_codex_plugin(
    path: Path,
    expected_name: str | None = None,
    *,
    allow_legacy_hooks: bool = False,
) -> list[str]:
    errors: list[str] = []
    manifest = config._json_object(path / ".codex-plugin" / "plugin.json")
    name = str(manifest.get("name") or "")
    if not _NAME_RE.fullmatch(name) or (expected_name or path.name) != name:
        errors.append("plugin name должен совпадать с папкой и быть в hyphen-case")
    if not str(manifest.get("description") or "").strip():
        errors.append("plugin manifest требует description")
    if "hooks" in manifest and not allow_legacy_hooks:
        errors.append("hooks не должны объявляться в plugin.json")
    return errors
