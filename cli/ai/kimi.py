"""Глобальная синхронизация каталога с Kimi Code CLI."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import tomlkit
from yaml import YAMLError

from .. import adapters, config, plugins
from ..adapters import kimi as components
from ..adapters.common import global_instructions, kimi_home
from ..install import Ctx, _readlink, link


def mcp_spec(server: config.McpServer) -> dict:
    spec = dict(server.server or {})
    transport = spec.pop("type", None)
    if transport is not None:
        spec.setdefault("transport", transport)
    if spec.pop("oauth_resource", None):
        spec.setdefault("auth", "oauth")
    if not spec.get("command") and not spec.get("url"):
        raise ValueError(f"MCP '{server.name}' требует command или url")
    if not server.enabled:
        # Отключённому серверу нужен адрес для проверки схемы, но не секреты.
        spec = {
            key: spec[key] for key in ("command", "url", "transport") if key in spec
        }
        spec["enabled"] = False
    return spec


def _read(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError(f"Конфигурация является симлинком: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return tomlkit.document() if path.suffix == ".toml" else {}
    try:
        value = tomlkit.parse(text) if path.suffix == ".toml" else json.loads(text)
    except ValueError:
        raise ValueError(f"Не удалось разобрать {path}") from None
    if not isinstance(value, dict):
        raise ValueError(f"Ожидалась таблица в {path}")
    return value


def _json(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _revision(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _merge_fields(node: dict, wanted: dict, owned: dict[str, str]) -> dict[str, str]:
    ownership = {}
    for key in set(owned) | set(wanted):
        if key in node:
            if key in owned and _digest(node[key]) != owned[key]:
                raise ValueError(f"Настройка Kimi '{key}' изменена вручную")
            if key not in owned:
                if node[key] == wanted[key]:
                    continue
                raise ValueError(f"Настройка Kimi '{key}' уже задана пользователем")
        if key in wanted:
            node[key] = wanted[key]
            ownership[key] = _digest(wanted[key])
        else:
            node.pop(key, None)
    return ownership


class _Installation:
    def __init__(self, ctx: Ctx, home: Path) -> None:
        self.ctx = ctx
        self.home = home
        self.sidecar = home / ".start-managed.json"
        self.state = _read(self.sidecar)
        self.revisions: dict[Path, tuple[int, int, int] | None] = {}
        pending = self.state.pop("pending", None)
        if pending:
            # После сбоя между атомарными заменами восстанавливаем владение по записанному файлу.
            targets = {
                "mcp": "mcp.json",
                "hooks": "config.toml",
                "statusline": "tui.toml",
            }
            if (
                not isinstance(pending, dict)
                or pending.get("section") not in targets
                or not {"digest", "owned"} <= pending.keys()
            ):
                raise ValueError(f"Неизвестная незавершённая операция в {self.sidecar}")
            path = home / targets[pending["section"]]
            if (
                path.is_file()
                and hashlib.sha256(path.read_bytes()).hexdigest() == pending["digest"]
            ):
                self.state[pending["section"]] = pending["owned"]
            if not ctx.dry_run:
                _write(self.sidecar, _json(self.state))

    def read(self, path: Path) -> dict:
        self.revisions[path] = _revision(path)
        return _read(path)

    def check_revision(self, path: Path) -> None:
        if self.revisions[path] != _revision(path):
            raise ValueError(f"Файл изменился во время синхронизации: {path}")

    def document(
        self, section: str, path: Path, document: dict, owned: dict | list
    ) -> None:
        self.check_revision(path)
        original = _read(path)
        same_content = original == document
        if same_content and self.state.get(section, type(owned)()) == owned:
            return
        self.ctx.say(f"  ~ {path}")
        if self.ctx.dry_run:
            return
        if not same_content:
            text = (
                tomlkit.dumps(document) if path.suffix == ".toml" else _json(document)
            )
            pending = {
                "section": section,
                "owned": owned,
                "digest": hashlib.sha256(text.encode()).hexdigest(),
            }
            _write(self.sidecar, _json({**self.state, "pending": pending}))
            _write(path, text)
        self.state[section] = owned
        _write(self.sidecar, _json(self.state))

    def links(self, dirname: str, sources: dict[str, Path]) -> None:
        directory = self.home / dirname
        if directory.is_symlink() or directory.exists() and not directory.is_dir():
            raise ValueError(f"Для записей Kimi нужен обычный каталог: {directory}")
        prior = self.state.get(dirname, {})
        owned = {}
        if not self.ctx.dry_run:
            directory.mkdir(exist_ok=True)
        for name in sorted(set(prior) | set(sources)):
            if not name or name in (".", "..") or Path(name).name != name:
                raise ValueError(f"Некорректное имя компонента Kimi: {name!r}")
            target = directory / name
            if name not in sources:
                if target.is_symlink() and _readlink(target) == Path(prior[name]):
                    self.ctx.do(f"rm {target}", target.unlink)
                continue
            source = sources[name]
            if (
                target.is_symlink()
                and _readlink(target) != source
                and not self.ctx.force
            ):
                if str(_readlink(target)) != prior.get(name):
                    raise ValueError(f"Симлинк Kimi установлен пользователем: {target}")
            if self.ctx.dry_run and not source.exists() and not target.exists():
                self.ctx.say(f"  [dry-run] {target} -> {source}")
                continue
            status = link(self.ctx, source, target, quiet=True)
            if status in ("exists", "linked"):
                owned[name] = str(source)
            elif status == "skipped":
                self.ctx.errors += 1
        self.ctx.say(f"  {directory}: {len(sources)}")
        if not self.ctx.dry_run and owned != prior:
            self.state[dirname] = owned
            _write(self.sidecar, _json(self.state))

    def settings(self) -> None:
        servers, warnings = config.load_mcp()
        if warnings:
            raise ValueError("; ".join(warnings))
        wanted = {
            server.name: mcp_spec(server)
            for server in servers
            if server.enabled and server.server and adapters.supports(server, "kimi")
        }
        path = self.home / "mcp.json"
        document = self.read(path)
        node = document.get("mcpServers", {})
        if not isinstance(node, dict):
            raise ValueError(f"Ожидалась таблица mcpServers в {path}")
        owned = _merge_fields(node, wanted, self.state.get("mcp", {}))
        if node or "mcpServers" in document:
            document["mcpServers"] = node
        self.document("mcp", path, document, owned)

        hooks, warnings = config.load_hooks("kimi")
        if warnings:
            raise ValueError("; ".join(warnings))
        path = self.home / "config.toml"
        document = self.read(path)
        current = document.get("hooks", tomlkit.aot())
        if not isinstance(current, list):
            raise ValueError(f"Ожидался массив hooks в {path}")
        previous = self.state.get("hooks", [])
        desired = []
        for hook in hooks:
            script = (config.REPO_DIR / hook["path"]).resolve(strict=True)
            for event in hook["events"]:
                command = shlex.join(
                    [
                        "env",
                        "START_AI_PLATFORM=kimi",
                        f"START_AI_EVENT={event}",
                        str(script),
                    ]
                )
                desired.append({"event": event, "command": command, "timeout": 5})
        for idx in reversed(range(len(current))):
            if current[idx] in previous and current[idx] not in desired:
                del current[idx]
        managed = [rule for rule in desired if rule in previous or rule not in current]
        for rule in desired:
            if rule not in current:
                current.append(rule)
        if current or "hooks" in document:
            document["hooks"] = current
        self.document("hooks", path, document, managed)

        path = self.home / "tui.toml"
        document = self.read(path)
        status = config.load_statusline("kimi")
        node = document.get("status_line", {})
        if not isinstance(node, dict):
            raise ValueError(f"Ожидалась таблица status_line в {path}")
        wanted_status = {"items": status["items"]} if status else {}
        owned = _merge_fields(node, wanted_status, self.state.get("statusline", {}))
        if node:
            document["status_line"] = node
        else:
            document.pop("status_line", None)
        self.document("statusline", path, document, owned)

    def plugins(self, catalog: list[config.Plugin]) -> None:
        path = self.home / "plugins" / "installed.json"
        if path.parent.is_symlink():
            raise ValueError(f"Каталог плагинов Kimi является симлинком: {path.parent}")
        document = self.read(path)
        entries = document.get("plugins", [])
        if document.get("version", 1) != 1 or not isinstance(entries, list):
            raise ValueError(f"Неизвестный формат реестра Kimi: {path}")
        generated = adapters.data_dir() / "generated" / "kimi" / "plugins"
        enabled = [
            plugin
            for plugin in catalog
            if plugin.enabled and adapters.supports(plugin, "kimi")
        ]
        wanted = {plugin.plugin.lower(): plugin for plugin in enabled}
        if len(wanted) != len(enabled):
            raise ValueError("Обнаружены совпадающие имена плагинов Kimi")
        merged = []
        existing = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise ValueError(f"Некорректная запись в реестре Kimi: {path}")
            name = entry["id"].lower()
            if (
                entry.get("root") != str(generated / name)
                or entry.get("source") != "local-path"
            ):
                if name in wanted:
                    raise ValueError(
                        f"Плагин Kimi '{name}' уже установлен из другого источника"
                    )
                merged.append(entry)
            elif name in wanted:
                existing[name] = entry
        for name, plugin in wanted.items():
            if Path(name).name != name or name in ("", ".", ".."):
                raise ValueError(f"Некорректное имя плагина Kimi: {name!r}")
            root = components.kimi_plugin(
                plugin, destination=generated / name, dry_run=self.ctx.dry_run
            )
            plugins.check_requirements(self.ctx, plugin.plugin, plugin.requirements)
            entry = existing.get(name) or {
                "id": name,
                "root": str(root),
                "originalSource": str(root),
                "source": "local-path",
                "installedAt": datetime.now(UTC).isoformat(),
            }
            merged.append({**entry, "origin": "custom", "enabled": True})
        self.ctx.say(f"  {path}: {len(wanted)} плагинов каталога")
        if merged != entries and not self.ctx.dry_run:
            self.check_revision(path)
            _write(path, _json({**document, "version": 1, "plugins": merged}))

    def apply(self, *, skip_seed: bool, skip_settings: bool) -> None:
        if not skip_settings:
            self.settings()
        if not skip_seed:
            catalog, warnings = config._discover_plugins()
            if warnings:
                raise ValueError("; ".join(warnings))
            self.plugins(catalog)
        else:
            catalog = config.load_plugins()

        result = config.load()
        agents, warnings = config._discover_agents()
        if result.warnings or warnings:
            raise ValueError("; ".join([*result.warnings, *warnings]))
        sources = {}
        checked = set()
        for skill in result.enabled_skills:
            if not adapters.supports(skill, "kimi"):
                continue
            if skill.requirements and skill.source not in checked:
                plugins.check_requirements(self.ctx, skill.source, skill.requirements)
                checked.add(skill.source)
            sources[skill.name] = components.kimi_skill(skill, dry_run=self.ctx.dry_run)
        self.links("skills", sources)

        sources = {}
        generated = adapters.data_dir() / "generated" / "kimi"
        aliases = (
            components.skill_aliases(result.enabled_skills, catalog) if agents else {}
        )
        for agent in agents:
            if not adapters.supports(agent, "kimi"):
                continue
            if self.ctx.dry_run:
                components.render_kimi_agent(agent.path, skill_names=aliases)
                source = generated / "agents" / f"{agent.name}.md"
            else:
                source = components.materialize_agent(
                    agent.path, agent.name, skill_names=aliases
                )
            sources[f"{agent.name}.md"] = source
        self.links("agents", sources)

        text = global_instructions(config.REPO_DIR)
        source = generated / "AGENTS.md"
        if not self.ctx.dry_run and (not source.exists() or source.read_text() != text):
            _write(source, text)
        if self.ctx.dry_run and not source.exists():
            self.ctx.say(f"  [dry-run] {self.home / 'AGENTS.md'} -> {source}")
        elif link(self.ctx, source, self.home / "AGENTS.md") == "skipped":
            self.ctx.errors += 1


def install_kimi(
    ctx: Ctx, *, skip_seed: bool = False, skip_settings: bool = False
) -> None:
    home = kimi_home()
    try:
        if ctx.dry_run:
            _Installation(ctx, home).apply(
                skip_seed=skip_seed, skip_settings=skip_settings
            )
            return
        home.mkdir(parents=True, exist_ok=True)
        with (home / ".start.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            _Installation(ctx, home).apply(
                skip_seed=skip_seed, skip_settings=skip_settings
            )
    except (OSError, ValueError, YAMLError, adapters.AdapterError) as error:
        ctx.say(f"  ! Kimi: {error}")
        ctx.errors += 1
