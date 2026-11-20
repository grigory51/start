"""Общие операции адаптеров каталога AI."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
from pathlib import Path

import tomlkit

from .. import config


PLATFORMS = ("claude", "codex")


class AdapterError(RuntimeError):
    """A source cannot be represented on the requested platform."""


def data_dir() -> Path:
    root = os.environ.get("XDG_DATA_HOME")
    return Path(root) / "start" if root else Path.home() / ".local" / "share" / "start"


def platform_available(platform: str) -> bool:
    return shutil.which(platform) is not None


def supports(component, platform: str) -> bool:
    return platform in getattr(component, "platforms", PLATFORMS)


def _split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    raw = text[4:end]
    body = text[end + 4:].lstrip("\n")
    values: dict[str, object] = {}
    current_list: str | None = None
    for line in raw.splitlines():
        item = re.match(r"^\s*-\s+(.+?)\s*$", line)
        if item and current_list:
            values.setdefault(current_list, [])
            assert isinstance(values[current_list], list)
            values[current_list].append(_scalar(item.group(1)))
            continue
        field = re.match(r"^([A-Za-z0-9_-]+):(?:\s*(.*))?$", line)
        if not field:
            current_list = None
            continue
        key, raw_value = field.group(1), field.group(2) or ""
        if not raw_value:
            values[key] = []
            current_list = key
        else:
            values[key] = _scalar(raw_value)
            current_list = None
    return values, body


def _scalar(value: str) -> object:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        try:
            return ast.literal_eval(value)
        except (SyntaxError, ValueError):
            return value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        return [part.strip().strip("\"'") for part in value[1:-1].split(",") if part.strip()]
    return value


def _yaml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _replace_dir(staged: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    old = destination.with_name(destination.name + ".old")
    if old.exists() or old.is_symlink():
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
        else:
            old.unlink()
    if destination.exists() or destination.is_symlink():
        os.replace(destination, old)
    os.replace(staged, destination)
    if old.exists() or old.is_symlink():
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
        else:
            old.unlink()


def _validate_internal_symlinks(source: Path, allowed_root: Path) -> None:
    """Не допустить копирования через symlink файлов вне plugin source."""
    allowed_root = allowed_root.resolve()
    for path in source.rglob("*"):
        if not path.is_symlink():
            continue
        try:
            target = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise AdapterError(f"{path}: symlink не разрешается: {exc}") from exc
        try:
            target.relative_to(allowed_root)
        except ValueError as exc:
            raise AdapterError(
                f"{path}: symlink выходит за пределы plugin source: {target}"
            ) from exc


def _agent_metadata(source: Path) -> tuple[dict[str, object], str]:
    if source.suffix == ".toml":
        doc = tomlkit.parse(source.read_text())
        body = str(doc.get("developer_instructions") or "")
        return dict(doc), body
    return _split_frontmatter(source.read_text(errors="replace"))


def _matching_plugin_refs(
    providers: dict[str, set[str]], qualifier: str, skill_name: str
) -> list[str]:
    """Refs плагинов, подходящих к краткой или полной записи навыка."""
    return [
        ref
        for ref, names in providers.items()
        if skill_name in names and qualifier in (ref, ref.rpartition("@")[0])
    ]


def agent_skill_warnings(
    agent: config.Agent,
    platform: str,
    skills: list[config.Skill],
    plugins: list[config.Plugin],
) -> list[str]:
    """Проверить навыки из frontmatter агента против каталога платформы.

    Обычные навыки доступны по имени. Навык плагина можно записать как
    ``plugin:skill``; короткая форма допустима, только если она однозначна.
    Предупреждения не блокируют установку агента: старый агент остаётся доступен,
    а ошибка конфигурации видна при следующем ``up``.
    """
    try:
        meta, _ = _agent_metadata(agent.path)
    except OSError as exc:
        return [f"агент '{agent.name}': не удалось прочитать skills: {exc}"]
    declared = meta.get("skills")
    if not isinstance(declared, list):
        return []

    codex_skill_flags = config.load_codex_flags("skills") if platform == "codex" else {}
    codex_plugin_flags = config.load_codex_flags("plugins") if platform == "codex" else {}
    loose_enabled = {
        skill.name
        for skill in skills
        if skill.enabled and supports(skill, platform)
        and codex_skill_flags.get(skill.name, True)
    }
    loose_disabled = {
        skill.name
        for skill in skills
        if supports(skill, platform)
        and (not skill.enabled or not codex_skill_flags.get(skill.name, True))
    }
    loose_other_platform = {
        skill.name
        for skill in skills
        if not supports(skill, platform)
    }
    plugin_enabled: dict[str, set[str]] = {}
    plugin_disabled: dict[str, set[str]] = {}
    plugin_other_platform: dict[str, set[str]] = {}
    warnings: list[str] = []
    for plugin in plugins:
        source_root = plugin.platform_paths.get(platform)
        source_platform = platform
        skill_platform_supported = supports(plugin, platform)
        if platform == "codex" and source_root is None:
            source_root = plugin.platform_paths.get("claude")
            source_platform = "claude"
        if platform == "claude" and source_root is None and supports(plugin, "codex"):
            source_root = plugin.platform_paths.get("codex")
            source_platform = "codex"
            skill_platform_supported = source_root is not None
        if source_root is None:
            continue
        try:
            names = {
                skill.name
                for skill in _skill_roots(source_root, source_platform)
                if skill.name not in plugin.exclude_skills
            }
        except (OSError, ValueError) as exc:
            warnings.append(
                f"агент '{agent.name}': не удалось прочитать навыки плагина "
                f"'{plugin.plugin}' для {platform}: {exc}"
            )
            continue
        if not names:
            continue
        target = (
            plugin_enabled
            if (
                plugin.enabled
                and skill_platform_supported
                and codex_plugin_flags.get(plugin.ref, True)
            )
            else plugin_other_platform if not skill_platform_supported
            else plugin_disabled
        )
        target[plugin.ref] = names

    for raw_name in declared:
        name = str(raw_name).strip()
        if not name:
            continue
        plugin_name, separator, skill_name = name.partition(":")
        if separator:
            enabled_refs = _matching_plugin_refs(
                plugin_enabled, plugin_name, skill_name
            )
            if len(enabled_refs) == 1:
                continue
            if len(enabled_refs) > 1:
                listed = ", ".join(f"{ref}:{skill_name}" for ref in enabled_refs)
                warnings.append(
                    f"агент '{agent.name}': навык '{name}' для {platform} "
                    f"неоднозначен: {listed}"
                )
                continue
            reason = (
                "выключен"
                if _matching_plugin_refs(plugin_disabled, plugin_name, skill_name)
                else "не поддерживает платформу"
                if _matching_plugin_refs(plugin_other_platform, plugin_name, skill_name)
                else "не найден"
            )
            warnings.append(
                f"агент '{agent.name}': навык '{name}' для {platform} {reason}"
            )
            continue

        providers = set()
        if name in loose_enabled:
            providers.add(name)
        providers.update(
            f"{plugin}:{name}"
            for plugin, names in plugin_enabled.items()
            if name in names
        )
        if len(providers) == 1:
            continue
        if len(providers) > 1:
            listed = ", ".join(sorted(providers))
            warnings.append(
                f"агент '{agent.name}': навык '{name}' для {platform} неоднозначен: {listed}"
            )
            continue
        if name in loose_disabled or any(name in names for names in plugin_disabled.values()):
            reason = "выключен"
        elif name in loose_other_platform or any(
            name in names for names in plugin_other_platform.values()
        ):
            reason = "не поддерживает платформу"
        else:
            reason = "не найден"
        warnings.append(f"агент '{agent.name}': навык '{name}' для {platform} {reason}")
    return warnings


def _plugin_manifest(plugin_root: Path, platform: str) -> dict:
    return config._json_object(plugin_root / f".{platform}-plugin" / "plugin.json")


def _skill_roots(
    plugin_root: Path, platform: str, manifest: dict | None = None,
) -> list[Path]:
    if manifest is None:
        manifest = _plugin_manifest(plugin_root, platform)
    raw = manifest.get("skills")
    candidates: list[Path] = []
    if isinstance(raw, str):
        candidates.append((plugin_root / raw).resolve())
    elif isinstance(raw, list):
        candidates.extend((plugin_root / str(item)).resolve() for item in raw)
    elif (plugin_root / "skills").is_dir():
        candidates.append(plugin_root / "skills")

    out: list[Path] = []
    for candidate in candidates:
        if (candidate / "SKILL.md").is_file():
            out.append(candidate)
        elif candidate.is_dir():
            out.extend(sorted(p for p in candidate.iterdir() if config.is_skill(p)))
    return out


def _exclude_plugin_skills(
    root: Path, platform: str, manifest: dict, excluded: tuple[str, ...],
) -> None:
    """Удалить исключённые навыки и прямые ссылки на них из runtime-копии."""
    if not excluded:
        return
    removed = {
        path.resolve() for path in _skill_roots(root, platform, manifest)
        if path.name in excluded
    }
    for path in removed:
        path.relative_to(root.resolve())
        shutil.rmtree(path)
    raw = manifest.get("skills")
    if isinstance(raw, list):
        manifest["skills"] = [
            item for item in raw
            if (root / str(item)).resolve().name not in excluded or (root / str(item)).exists()
        ]
    elif isinstance(raw, str) and (root / raw).resolve().name in excluded and not (root / raw).exists():
        manifest["skills"] = []
    # Slash-команда с тем же именем не должна возвращать исключённый навык.
    for name in excluded:
        command = root / "commands" / f"{name}.md"
        if command.is_file():
            command.resolve().relative_to(root.resolve())
            command.unlink()


def _write_agent(text: str, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_suffix(destination.suffix + ".next")
    staged.write_text(text)
    os.replace(staged, destination)
    return destination
