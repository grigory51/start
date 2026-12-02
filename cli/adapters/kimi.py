"""Компоненты общего каталога в нативных форматах Kimi Code CLI."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .. import config
from .common import (
    AdapterError,
    _replace_dir,
    _source_metadata,
    _validate_internal_symlinks,
    _write_agent,
    data_dir,
)

_AGENT_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_PLUGIN_NAME = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*(?:@[A-Za-z0-9_-]+)?")
_IGNORED = frozenset((".git", ".DS_Store", "__pycache__"))
_STAMP = Path(".start/bundle-stamp")
_HOOK_EVENTS = frozenset(
    (
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PermissionRequest",
        "PermissionResult",
        "SessionStart",
        "SessionEnd",
        "SessionHeartbeat",
        "SubagentStart",
        "SubagentStop",
        "Stop",
        "StopFailure",
        "UserPromptSubmit",
        "UserPromptQueued",
        "TurnStarted",
        "TaskStarted",
        "Interrupt",
        "PreCompact",
        "PostCompact",
        "Notification",
    )
)


def _markdown(meta: dict[str, object], body: str) -> str:
    fields = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in meta.items()
    )
    return f"---\n{fields}\n---\n\n{body.rstrip()}\n"


def render_kimi_skill(
    source: Path, *, name: str | None = None, plugin_root: Path | None = None
) -> str:
    meta, body = _source_metadata(source)
    directory_form = source.name == "SKILL.md"
    skill_name = name or str(
        meta.get("name") or (source.parent.name if directory_form else source.stem)
    )
    description = str(meta.get("description") or "").strip()
    if not description and not directory_form:
        description = next(
            (line.strip()[:240] for line in body.splitlines() if line.strip()), ""
        )
    if not description:
        raise AdapterError(f"{source}: в frontmatter отсутствует description")
    fields: dict[str, object] = {"name": skill_name, "description": description}
    for key in ("type", "whenToUse", "when-to-use", "when_to_use", "arguments"):
        if key in meta:
            fields[key] = meta[key]
    for key in (
        "disableModelInvocation",
        "disable-model-invocation",
        "disable_model_invocation",
    ):
        if key in meta:
            fields["disableModelInvocation"] = str(meta[key]).lower() == "true"
            break
    body = body.replace("${CLAUDE_SKILL_DIR}", "${KIMI_SKILL_DIR}")
    if plugin_root is not None:
        relative = os.path.relpath(plugin_root, source.parent)
        body = body.replace("${CLAUDE_PLUGIN_ROOT}", "${KIMI_SKILL_DIR}/" + relative)
    return _markdown(fields, body)


def kimi_skill(skill: config.Skill, *, dry_run: bool = False) -> Path:
    source = skill.path / "SKILL.md"
    text = render_kimi_skill(source)
    if source.read_text(encoding="utf-8", errors="replace") == text:
        return skill.path
    destination = data_dir() / "generated" / "kimi" / "skills" / skill.name
    if not dry_run:
        resources = {
            child.name: child.resolve()
            for child in skill.path.iterdir()
            if child != source
        }
        installed = destination / "SKILL.md"
        if (
            installed.is_file()
            and not installed.is_symlink()
            and installed.read_text() == text
            and {p.name for p in destination.iterdir()}
            == resources.keys() | {"SKILL.md"}
            and all(
                (destination / name).is_symlink()
                and (destination / name).readlink() == target
                for name, target in resources.items()
            )
        ):
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            staged = Path(tmp) / "skill"
            staged.mkdir()
            (staged / "SKILL.md").write_text(text, encoding="utf-8")
            for filename, target in resources.items():
                (staged / filename).symlink_to(target)
            _replace_dir(staged, destination)
    return destination


def render_kimi_agent(
    source: Path,
    *,
    name: str | None = None,
    skill_names: dict[str, str] | None = None,
) -> str:
    meta, body = _source_metadata(source)
    agent_name = name or str(meta.get("name") or source.stem)
    description = str(meta.get("description") or "").strip()
    if not _AGENT_NAME.fullmatch(agent_name) or not description or not body.strip():
        raise AdapterError(
            f"{source}: агенту нужны имя в kebab-case, description и инструкции"
        )
    fields: dict[str, object] = {"name": agent_name, "description": description}
    for key in ("whenToUse", "subagents", "disallowedTools"):
        if key in meta:
            fields[key] = meta[key]
    if "override" in meta:
        fields["override"] = str(meta["override"]).lower() == "true"
    if "tools" in meta:
        raw = meta["tools"]
        tools = (
            raw
            if isinstance(raw, list)
            else re.findall(r"(?:[^,()]+|\([^)]*\))+", str(raw))
        )
        allowed: list[str] = []
        for value in tools:
            tool = str(value).strip()
            delegates = re.fullmatch(r"(?:Task|Agent)\(([^)]*)\)", tool)
            if delegates:
                fields["subagents"] = [
                    n.strip() for n in delegates[1].split(",") if n.strip()
                ]
                tool = "Agent"
            if tool:
                allowed.append(
                    {
                        "WebFetch": "FetchURL",
                        "Task": "Agent",
                        "TodoWrite": "TodoList",
                    }.get(tool, tool)
                )
        fields["tools"] = allowed
    elif (
        source.suffix == ".toml"
        and meta.get("sandbox_mode", "read-only") == "read-only"
    ):
        # Произвольная команда Bash не имеет аналога read-only sandbox в Kimi.
        fields["tools"] = [
            "Read",
            "ReadMediaFile",
            "Grep",
            "Glob",
            "WebSearch",
            "FetchURL",
        ]
    skills = meta.get("skills")
    if isinstance(skills, list) and skills:
        tools = fields.get("tools")
        if isinstance(tools, list) and "Read" in tools and "Skill" not in tools:
            tools.append("Skill")
        names = skill_names or {}
        body += (
            "\n\nПо задаче используй релевантные доступные навыки: "
            + ", ".join(names.get(str(skill), str(skill)) for skill in skills)
            + "."
        )
    if "${base_prompt}" not in body and "${plugin_sections}" not in body:
        body = "${base_prompt}\n\n" + body
    return _markdown(fields, body)


def materialize_agent(
    source: Path, name: str | None = None, *, skill_names: dict[str, str] | None = None
) -> Path:
    name = name or source.stem
    if not _AGENT_NAME.fullmatch(name):
        raise AdapterError(f"{source}: некорректное имя агента {name!r}")
    destination = data_dir() / "generated" / "kimi" / "agents" / f"{name}.md"
    text = render_kimi_agent(source, skill_names=skill_names)
    if (
        destination.is_file()
        and not destination.is_symlink()
        and destination.read_text() == text
    ):
        return destination
    return _write_agent(text, destination)


@dataclass
class PluginComponents:
    root: Path
    skills: list[Path]
    agents: list[Path]
    commands: list[Path]
    mcp_servers: dict[str, dict]
    hooks: list[dict]
    manifest: dict
    excluded: set[Path]


def _paths(root: Path, declarations: object) -> list[Path]:
    values = declarations if isinstance(declarations, list) else [declarations]
    paths: list[Path] = []
    for value in values:
        if not isinstance(value, str):
            raise AdapterError(f"{root}: ожидался путь компонента, получен {value!r}")
        path = root / value
        if Path(value).is_absolute() or not path.resolve().is_relative_to(
            root.resolve()
        ):
            raise AdapterError(f"{path}: путь компонента выходит за пределы плагина")
        if not path.exists():
            raise AdapterError(f"{path}: компонент плагина отсутствует")
        paths.append(path)
    return paths


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise AdapterError(f"{path}: некорректный JSON: {error}") from error
    if not isinstance(data, dict):
        raise AdapterError(f"{path}: ожидается объект JSON")
    return data


# Kimi запускает хук плагина из каталога бандла. Хуки Claude/Codex ждут рабочее
# дерево сессии в cwd, исходный JSON в stdin и корень плагина в окружении.
_HOOK_RUNNER = r"""
import json
import os
import re
import subprocess
import sys

event = json.load(sys.stdin)
root = os.environ["KIMI_PLUGIN_ROOT"]
cwd = event["cwd"]
env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root, PLUGIN_ROOT=root, CLAUDE_PROJECT_DIR=cwd,
           CLAUDE_CONFIG_DIR=os.environ["KIMI_CODE_HOME"])
args = event.get("tool_input")
if isinstance(args, dict) and "path" in args and "file_path" not in args:
    args["file_path"] = args["path"]
command = json.loads(sys.argv[1])
if isinstance(command, list):
    def expand(match):
        key = match[1]
        if key in env:
            return env[key]
        value = event
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return match[0]
            value = value[part]
        return str(value)
    command = [re.sub(r"\$\{([^}]+)\}", expand, arg) for arg in command]
result = subprocess.run(command, shell=isinstance(command, str), input=json.dumps(event),
                        text=True, cwd=cwd, env=env)
sys.exit(result.returncode)
"""


def _converted_hooks(root: Path, declared: object) -> list[dict]:
    result: list[dict] = []
    for item in declared if isinstance(declared, list) else [declared]:
        groups = item if isinstance(item, dict) else _json(_paths(root, item)[0])
        for event, rules in groups.get("hooks", groups).items():
            if event not in _HOOK_EVENTS:
                continue
            for rule in rules:
                for hook in rule.get("hooks", []):
                    if hook.get("type") != "command" or not isinstance(
                        hook.get("command"), str
                    ):
                        continue
                    command = (
                        [hook["command"], *hook["args"]]
                        if "args" in hook
                        else hook["command"]
                    )
                    record = {
                        "event": event,
                        "command": 'python3 "$KIMI_PLUGIN_ROOT/.start/hook.py" '
                        + shlex.quote(json.dumps(command)),
                    }
                    if rule.get("matcher") not in (None, "", "*"):
                        record["matcher"] = rule["matcher"]
                    if "timeout" in hook:
                        record["timeout"] = hook["timeout"]
                    result.append(record)
    return result


def plugin_components(plugin: config.Plugin) -> PluginComponents:
    if not _PLUGIN_NAME.fullmatch(plugin.plugin):
        raise AdapterError(
            f"{plugin.source}: некорректный id плагина {plugin.plugin!r}"
        )
    platform = next(
        (p for p in ("kimi", "claude", "codex") if p in plugin.platform_paths), None
    )
    if platform is None:
        raise AdapterError(f"{plugin.source}: у плагина нет поддерживаемого манифеста")
    root = plugin.platform_paths[platform].resolve()
    if not root.is_relative_to(plugin.path.resolve()):
        raise AdapterError(f"{root}: корень плагина выходит за пределы {plugin.path}")
    raw = _json(config.plugin_manifest_path(root, platform))
    if platform == "claude":
        marketplace = plugin.path / ".claude-plugin" / "marketplace.json"
        if marketplace.is_file():
            for entry in _json(marketplace).get("plugins", []):
                if entry.get("name") == plugin.plugin:
                    raw = {**entry, **raw}
                    break
    manifest = (
        dict(raw)
        if platform == "kimi"
        else {
            key: raw[key]
            for key in (
                "description",
                "version",
                "author",
                "keywords",
                "homepage",
                "license",
            )
            if key in raw
        }
    )
    manifest["name"] = plugin.plugin
    excluded = set(plugin.exclude_skills)
    skills: list[Path] = []
    declared_skills = raw.get("skills")
    if declared_skills is None:
        if (root / "SKILL.md").is_file():
            declared_skills = ["."]
        else:
            declared_skills = ["skills"] if (root / "skills").is_dir() else []
    for candidate in _paths(root, declared_skills):
        if config.is_skill(candidate):
            skills.append(candidate)
        elif candidate.is_dir():
            skills.extend(sorted(p for p in candidate.iterdir() if config.is_skill(p)))
    excluded_paths = {p for p in skills if p.name in excluded}
    skills = list(dict.fromkeys(p for p in skills if p not in excluded_paths))
    agents: list[Path] = []
    commands: list[Path] = []
    for key, selected in (("commands", commands), ("agents", agents)):
        default = [key] if (root / key).is_dir() else []
        for path in _paths(root, raw.get(key, default)):
            for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
                if file.is_file() and (
                    file.suffix == ".md" or (key == "agents" and file.suffix == ".toml")
                ):
                    if key == "commands" and file.stem in excluded:
                        excluded_paths.add(file)
                    elif file not in selected:
                        selected.append(file)

    servers: dict[str, dict] = {}
    mcp = raw.get("mcpServers")
    if mcp is None and (root / ".mcp.json").is_file():
        mcp = "./.mcp.json"
    if (
        mcp is None
        and platform == "claude"
        and plugin.platform_paths.get("codex") == root
    ):
        mcp = _json(root / ".codex-plugin" / "plugin.json").get("mcpServers")
    if mcp is not None:
        for item in mcp if isinstance(mcp, list) else [mcp]:
            data = item if isinstance(item, dict) else _json(_paths(root, item)[0])
            for name, server in data.get("mcpServers", data).items():
                if not isinstance(server, dict):
                    raise AdapterError(f"{root}: некорректное объявление MCP {name!r}")
                servers[name] = dict(server)
                if platform != "kimi":
                    # Параметры ожидания Codex не входят в схему Kimi MCP.
                    for key in ("startup_timeout_sec", "tool_timeout_sec"):
                        servers[name].pop(key, None)

    if platform == "kimi":
        hooks = raw.get("hooks", [])
    else:
        declared_hooks = raw.get("hooks", [])
        if not declared_hooks:
            for filename in ("hooks/hooks.json", "hooks.json"):
                if (root / filename).is_file():
                    declared_hooks = [filename]
                    break
        hooks = _converted_hooks(root, declared_hooks)
    manifest["skills"] = ["./" + p.relative_to(root).as_posix() for p in skills]
    if commands or "commands" in manifest:
        manifest["commands"] = ["./" + p.relative_to(root).as_posix() for p in commands]
    if agents or "agents" in manifest:
        # Kimi принимает здесь только каталоги и рекурсивно читает все *.md.
        manifest["agents"] = ["./.start/agents"] if agents else []
    if servers:
        manifest["mcpServers"] = servers
    if hooks:
        manifest["hooks"] = hooks
    return PluginComponents(
        root, skills, agents, commands, servers, hooks, manifest, excluded_paths
    )


def skill_aliases(
    skills: list[config.Skill],
    plugins: list[config.Plugin],
    *,
    project_plugins: set[str] | None = None,
) -> dict[str, str]:
    """Связать ссылки каталога с именами, под которыми Kimi зарегистрирует навыки."""
    matches: dict[str, set[str]] = defaultdict(set)
    for skill in skills:
        if skill.enabled and "kimi" in skill.platforms:
            meta, _ = _source_metadata(skill.path / "SKILL.md")
            name = str(meta.get("name") or skill.name)
            matches[skill.name].add(name)
            matches[name].add(name)
    for plugin in plugins:
        if not plugin.enabled or "kimi" not in plugin.platforms:
            continue
        for directory in plugin_components(plugin).skills:
            meta, _ = _source_metadata(directory / "SKILL.md")
            name = str(meta.get("name") or directory.name)
            target = f"{plugin.plugin.lower()}:{name}"
            if project_plugins and plugin.source in project_plugins:
                target = f"{project_plugin_prefix(plugin)}-{directory.name}"
            for alias in (name, directory.name):
                for reference in (
                    alias,
                    f"{plugin.plugin}:{alias}",
                    f"{plugin.ref}:{alias}",
                ):
                    matches[reference].add(target)
    return {
        reference: next(iter(names))
        for reference, names in matches.items()
        if len(names) == 1
    }


def project_plugin_prefix(plugin: config.Plugin) -> str:
    return re.sub(r"[^a-z0-9]+", "-", plugin.plugin.lower()).strip("-")


def _tree_stamp(root: Path) -> str:
    digest = hashlib.sha256()
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(set(dirs) - _IGNORED)
        for name in [*dirs, *sorted(set(files) - _IGNORED)]:
            path = Path(directory) / name
            relative = path.relative_to(root)
            if relative == _STAMP:
                continue
            status = path.lstat()
            # Rename бандла меняет ctime самого каталога. Значимы состав, права
            # и метки файлов, в том числе незакоммиченных исходников и ресурсов.
            flags = [status.st_mode]
            if not path.is_dir() or path.is_symlink():
                flags.extend((status.st_size, status.st_mtime_ns, status.st_ctime_ns))
            digest.update(os.fsencode(relative) + b"\0" + repr(flags).encode() + b"\0")
    return digest.hexdigest()


def kimi_plugin(
    plugin: config.Plugin,
    *,
    destination: Path | None = None,
    dry_run: bool = False,
) -> Path:
    parts = plugin_components(plugin)
    destination = (
        destination or data_dir() / "generated" / "kimi" / "plugins" / plugin.plugin
    )
    _validate_internal_symlinks(parts.root, parts.root)
    contents: dict[Path, str] = {}
    for skill in parts.skills:
        source = skill / "SKILL.md"
        contents[source.relative_to(parts.root)] = render_kimi_skill(
            source, plugin_root=parts.root
        )
    for agent in parts.agents:
        path = Path(".start/agents") / agent.relative_to(parts.root).with_suffix(".md")
        if path in contents or (parts.root / ".start/agents").exists():
            raise AdapterError(f"{agent}: коллизия файлов при конвертации {path}")
        contents[path] = render_kimi_agent(agent)
    for command in parts.commands:
        meta, body = _source_metadata(command)
        fields = {k: meta[k] for k in ("name", "description") if k in meta}
        contents[command.relative_to(parts.root)] = (
            _markdown(fields, body) if fields else body
        )
    if parts.hooks and "kimi" not in plugin.platform_paths:
        if (parts.root / ".start/hook.py").exists():
            raise AdapterError(f"{parts.root}: файл .start/hook.py занят")
        contents[Path(".start/hook.py")] = _HOOK_RUNNER
    contents[Path("kimi.plugin.json")] = (
        json.dumps(parts.manifest, ensure_ascii=False, indent=2) + "\n"
    )
    if dry_run:
        return destination
    if (parts.root / _STAMP).exists():
        raise AdapterError(f"{parts.root / _STAMP}: путь метки сборки занят")
    recipe = hashlib.sha256(Path(__file__).read_bytes())
    recipe.update(_tree_stamp(parts.root).encode())
    for path, content in sorted(contents.items()):
        recipe.update(os.fsencode(path) + b"\0" + content.encode() + b"\0")
    signature = recipe.hexdigest()
    stamp = destination / _STAMP
    if stamp.is_file() and stamp.read_text().splitlines() == [
        signature,
        _tree_stamp(destination),
    ]:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Скиллы и команды могут ссылаться на файлы за пределами своих каталогов.
    # Автономный бандл сохраняет их относительные пути после установки клиентом.
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "plugin"
        shutil.copytree(parts.root, staged, ignore=shutil.ignore_patterns(*_IGNORED))
        for path in parts.excluded:
            target = staged / path.relative_to(parts.root)
            if target == staged:
                (staged / "SKILL.md").unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        for path, content in contents.items():
            out = staged / path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(content, encoding="utf-8")
        stamp = staged / _STAMP
        stamp.parent.mkdir(exist_ok=True)
        stamp.write_text(f"{signature}\n{_tree_stamp(staged)}\n")
        _replace_dir(staged, destination)
    return destination
