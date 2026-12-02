"""claude.py — шаги домена Claude (~/.claude): agents, skills, hooks,
CLAUDE.md, rules, statusline и MCP в ~/.claude.json.

Раскладка:
  agents   — ~/.claude/agents это РЕАЛЬНАЯ папка с per-file symlink'ами.
             Источники берутся из [[agents]] в config.toml (репо + contrib).
             Per-file, чтобы смешивать агентов из разных источников в одной папке.
  skills   — ~/.claude/skills это РЕАЛЬНАЯ папка; каждый скил <name>/ — тоже
             РЕАЛЬНАЯ папка-зеркало с per-file symlink'ами на записи верхнего
             уровня source-папки скила.
  hooks    — per-file symlink в ~/.claude/hooks/ (папку не трогаем: там лежат
             сторонние хуки не из репо).
  CLAUDE.md— один symlink на repo/ai/instructions/global.md.
  rules    — per-entry зеркало repo/ai/rules/ в ~/.claude/rules/ (CC грузит
             все *.md оттуда автоматически при старте — always-on).
  statusline — symlink скрипта; settings.json пишет settings-слой.

Общая link-машинерия (Ctx, link, ensure_real_dir, …) — в install.py; здесь только
доменные шаги. Оркестрация — install.run_install.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import adapters, config, plugins
from ..config import REPO_DIR
from ..install import (
    CLAUDE_DIR,
    Ctx,
    _is_ours,
    _plural,
    _readlink,
    ensure_real_dir,
    link,
)

# CLAUDE_HOME задаёт каталог .claude, а не расположение пользовательского .claude.json.
CLAUDE_JSON = Path(
    os.environ.get("CLAUDE_AGENTS_CLAUDE_JSON", Path.home() / ".claude.json")
)


def _is_our_mirror(d) -> bool:
    """d — наше зеркало скила: реальная папка, внутри только наши symlink'и.

    Защита от сноса чужой реальной папки в ~/.claude/skills."""
    if not d.is_dir() or d.is_symlink():
        return False
    for child in d.iterdir():
        if not (child.is_symlink() and _is_ours(_readlink(child))):
            return False
    return True


def _rmtree_mirror(d) -> None:
    """Снести папку-зеркало: unlink наших symlink'ов, затем rmdir (без рекурсии)."""
    for child in d.iterdir():
        child.unlink()
    d.rmdir()


def install_agents(ctx: Ctx) -> None:
    dst_root = CLAUDE_DIR / "agents"
    ctx.say(f"Агенты -> {dst_root}/  (per-file symlink)")
    if not ctx.dry_run:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)

    # Миграция старой схемы (folder-symlink ~/.claude/agents -> repo/agents)
    # в реальную папку под per-file линки. Тот же механизм, что у скилов.
    ok, migrated = ensure_real_dir(ctx, dst_root)
    if not ok:
        ctx.say()
        return

    agents, warnings = config._discover_agents()
    for w in warnings:
        ctx.say(f"  ! {w}")
        ctx.errors += 1

    agents = [a for a in agents if adapters.supports(a, "claude")]
    skills = config.load().skills
    plugin_list, plugin_warnings = config._discover_plugins()
    for w in plugin_warnings:
        ctx.say(f"  ! {w}")
        ctx.errors += 1
    for agent in agents:
        for warning in adapters.agent_skill_warnings(
            agent, "claude", skills, plugin_list
        ):
            ctx.say(f"  ! {warning}")
    wanted = {a.name + ".md" for a in agents}

    # Убрать наши устаревшие symlink'и (агент выпал из конфига/репо).
    # Пропускаем, если папку только что освободили (мигрировали).
    if not migrated and dst_root.is_dir() and not dst_root.is_symlink():
        for entry in sorted(dst_root.iterdir()):
            if (
                entry.is_symlink()
                and _is_ours(_readlink(entry))
                and entry.name not in wanted
            ):
                ctx.say(f"  - {entry.name} больше не активен — удаляю symlink")
                ctx.do(f"rm {entry}", entry.unlink)

    changed = 0
    for a in agents:
        source = adapters.claude_agent(a)
        st = link(
            ctx, source, dst_root / (a.name + ".md"), assume_absent=migrated, quiet=True
        )
        changed += st == "linked"
    delta = f", изменено {changed}" if changed else " — без изменений"
    ag = _plural(len(agents), "агент", "агента", "агентов")
    ctx.say(f"  Итого: {ag}{delta}.")
    ctx.say()


def _mirror_skill(ctx: Ctx, skill: config.Skill, dst) -> tuple[int, int]:
    """Разложить per-file зеркало одного скила в dst (реальная папка).

    На каждую запись верхнего уровня source-папки скила — отдельный symlink
    (файл или папка как dir-symlink, без рекурсии внутрь).

    Вывод агрегирован: одна строка на скил (link() в quiet). Возвращает
    (total, linked) — всего элементов в зеркале, из них поставлено/обновлено.
    """
    ok, migrated = ensure_real_dir(ctx, dst)
    if not ok:
        return 0, 0

    linked = 0
    # 1) per-file зеркало записей верхнего уровня source-папки скила.
    src_entries = {p.name: p for p in sorted(skill.path.iterdir())}
    for name, src in src_entries.items():
        st = link(
            ctx,
            src,
            dst / name,
            kind="/" if src.is_dir() else "",
            assume_absent=migrated,
            quiet=True,
        )
        linked += st == "linked"

    total = len(src_entries)

    # Одна строка на скил: + если что-то менялось, иначе = (без изменений).
    items = _plural(total, "элемент", "элемента", "элементов")
    if linked:
        ctx.say(f"  + {skill.name}/ — {items} (+{linked})")
    else:
        ctx.say(f"  = {skill.name}/ — {items}")

    # 2) внутренняя чистка: наши symlink'и в зеркале без соответствия (источник
    #    удалён). Пропускаем после миграции.
    if not migrated and dst.is_dir() and not dst.is_symlink():
        wanted = set(src_entries)
        for entry in sorted(dst.iterdir()):
            if (
                entry.is_symlink()
                and _is_ours(_readlink(entry))
                and entry.name not in wanted
            ):
                ctx.say(
                    f"  - {skill.name}/{entry.name} больше не актуален — удаляю symlink"
                )
                ctx.do(f"rm {entry}", entry.unlink)

    return total, linked


def install_skills(ctx: Ctx) -> None:
    dst_root = CLAUDE_DIR / "skills"
    ctx.say(f"Навыки -> {dst_root}/  (per-skill зеркало, per-file symlink)")
    if not ctx.dry_run:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)

    # ~/.claude/skills сам по себе — реальная папка (не folder-symlink).
    ok, migrated = ensure_real_dir(ctx, dst_root)
    if not ok:
        ctx.say()
        return

    cfg = config.load()
    for w in cfg.warnings:
        ctx.say(f"  ! {w}")
        ctx.errors += 1

    skills = [s for s in cfg.enabled_skills if adapters.supports(s, "claude")]
    # Навыки Codex-only плагинов доступны Claude через тот же переключатель плагина.
    for plugin in config.load_plugins():
        if not plugin.enabled or not adapters.supports(plugin, "codex"):
            continue
        native = plugin.platform_paths.get("codex")
        if native is None or "claude" in plugin.platform_paths:
            continue
        for path in adapters._skill_roots(native, "codex"):
            if path.name in plugin.exclude_skills:
                continue
            existing = next(
                (skill for skill in skills if skill.name == path.name), None
            )
            if existing is not None:
                if existing.path.resolve() != path.resolve():
                    ctx.say(
                        f"  ! {plugin.source}: конфликт имени навыка '{path.name}' с {existing.source}"
                    )
                    ctx.errors += 1
                continue
            skills.append(
                config.Skill(
                    name=path.name,
                    path=path,
                    source=plugin.source,
                    enabled=True,
                    requirements=plugin.requirements,
                )
            )
    wanted = {s.name for s in skills}

    # (a) Чистка верхнего уровня: скил выпал из конфига/репо/выключен.
    #     Удаляем наш устаревший folder-symlink (старая схема) или зеркало целиком.
    #     Чужое не трогаем. Пропускаем, если папку только что мигрировали.
    if not migrated and dst_root.is_dir() and not dst_root.is_symlink():
        for entry in sorted(dst_root.iterdir()):
            if entry.name in wanted:
                continue
            if entry.is_symlink() and _is_ours(_readlink(entry)):
                ctx.say(f"  - {entry.name} больше не активен — удаляю symlink")
                ctx.do(f"rm {entry}", entry.unlink)
            elif _is_our_mirror(entry):
                ctx.say(f"  - {entry.name}/ больше не активен — удаляю зеркало")
                ctx.do(f"rm -rf {entry}", lambda e=entry: _rmtree_mirror(e))

    total_links = 0
    changed = 0
    for s in skills:
        t, linked = _mirror_skill(ctx, s, dst_root / s.name)
        total_links += t
        changed += linked

    # Внешние зависимости скилов ([[skills.requirements]]): напр. локальный плеер
    # для рендера/верификации. requirements одинаковы для всех скилов источника
    # (прокинуты из записи) — проверяем один раз на источник, у которого есть
    # включённый скил. Менеджер сам не ставит, только подсказывает.
    seen_req_sources: set[str] = set()
    for s in skills:
        if not s.requirements or s.source in seen_req_sources:
            continue
        seen_req_sources.add(s.source)
        plugins.check_requirements(ctx, s.source, s.requirements)

    delta = f", изменено {changed}" if changed else " — без изменений"
    sk = _plural(len(skills), "скил", "скила", "скилов")
    ln = _plural(total_links, "symlink", "symlink'а", "symlink'ов")
    ctx.say(f"  Итого: {sk}, {ln}{delta}.")
    ctx.say()


def install_hooks(ctx: Ctx) -> None:
    dst = CLAUDE_DIR / "hooks"
    ctx.say(f"Hooks -> {dst}/")
    if not ctx.dry_run:
        dst.mkdir(parents=True, exist_ok=True)
    entries, warnings = config.load_hooks("claude")
    for warning in warnings:
        ctx.say(f"  ! {warning}")
        ctx.errors += 1
    for entry in entries:
        source = (REPO_DIR / entry["path"]).resolve()
        link(ctx, source, dst / source.name)
    ctx.say()


def install_claude_md(ctx: Ctx) -> None:
    """Глобальный CLAUDE.md -> symlink на repo/ai/instructions/global.md.

    Грузится во всех сессиях. Управляется из репо (правь ai/instructions/global.md,
    не ~/.claude/CLAUDE.md). Чужой существующий файл бэкапится при --force.
    """
    src = REPO_DIR / "ai" / "instructions" / "global.md"
    if not src.is_file():
        return
    ctx.say(f"CLAUDE.md -> {CLAUDE_DIR / 'CLAUDE.md'}")
    if not ctx.dry_run:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    link(ctx, src, CLAUDE_DIR / "CLAUDE.md")
    ctx.say()


def install_rules(ctx: Ctx) -> None:
    """Правила -> ~/.claude/rules/ (per-entry symlink).

    Каталог ai/rules/ разбивает глобальные инструкции на тематические файлы.
    Claude Code (v2.0.64+) автоматически грузит все *.md из ~/.claude/rules/ при
    старте — как CLAUDE.md, но по темам. Источник фиксирован (репо), как у
    CLAUDE.md/hooks. Зеркало per-entry (файл или подпапка dir-symlink), чтобы не
    перетирать чужие правила в ~/.claude/rules/ и поддержать вложенные каталоги.
    Скрытые записи (напр. .gitkeep) пропускаем — CC их не грузит.
    """
    src_root = REPO_DIR / "ai" / "rules"
    if not src_root.is_dir():
        return
    entries = sorted(p for p in src_root.iterdir() if not p.name.startswith("."))
    if not entries:
        return
    dst_root = CLAUDE_DIR / "rules"
    ctx.say(f"Правила -> {dst_root}/  (per-file symlink)")
    if not ctx.dry_run:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)

    ok, migrated = ensure_real_dir(ctx, dst_root)
    if not ok:
        ctx.say()
        return

    wanted = {p.name for p in entries}

    # Чистка наших устаревших symlink'ов (правило убрали из репо). Пропускаем
    # сразу после миграции папки. Чужое не трогаем.
    if not migrated and dst_root.is_dir() and not dst_root.is_symlink():
        for entry in sorted(dst_root.iterdir()):
            if (
                entry.is_symlink()
                and _is_ours(_readlink(entry))
                and entry.name not in wanted
            ):
                ctx.say(f"  - {entry.name} больше не активно — удаляю symlink")
                ctx.do(f"rm {entry}", entry.unlink)

    changed = 0
    for src in entries:
        st = link(
            ctx,
            src,
            dst_root / src.name,
            kind="/" if src.is_dir() else "",
            assume_absent=migrated,
            quiet=True,
        )
        changed += st == "linked"
    delta = f", изменено {changed}" if changed else " — без изменений"
    rl = _plural(len(entries), "правило", "правила", "правил")
    ctx.say(f"  Итого: {rl}{delta}.")
    ctx.say()


def install_statusline(ctx: Ctx) -> None:
    """Statusline-скрипт -> symlink в ~/.claude/<dest>. settings.json пишет settings-слой."""
    sl = config.load_statusline()
    if not sl:
        return
    src = (REPO_DIR / sl["path"]).resolve()
    ctx.say(f"Statusline -> {CLAUDE_DIR / sl['dest']}")
    if not ctx.dry_run:
        CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    link(ctx, src, CLAUDE_DIR / sl["dest"])
    # Зависимости команды statusline (напр. node для .mjs): без них CC молча не
    # запускает статусбар — проверяем и подсказываем, как поставить.
    plugins.check_requirements(
        ctx, "config.toml [statusline]", sl.get("requirements", [])
    )
    ctx.say()


def normalize_server(server: dict) -> dict:
    """Привести inline-спеку к формату CC: stdio по умолчанию для command-серверов."""
    out = dict(server)
    if "type" not in out:
        if out.get("command"):
            out["type"] = "stdio"
        elif out.get("url"):
            out["type"] = "http"
    return out


def build_mcp_fragment() -> dict[str, dict]:
    """Включённые inline-MCP из config.toml → {name: server-spec}."""
    mcp, _ = config.load_mcp()
    return {
        m.name: normalize_server(m.server)
        for m in mcp
        if m.enabled and m.server and "claude" in m.platforms
    }


def _read() -> tuple[dict, bool]:
    """Прочитать ~/.claude.json. Возвращает (данные, ok). ok=False при ошибке парса."""
    if not CLAUDE_JSON.is_file():
        return {}, True
    try:
        return json.loads(CLAUDE_JSON.read_text()), True
    except (json.JSONDecodeError, OSError):
        return {}, False


def _atomic_write(data: dict) -> None:
    """Атомарная запись: temp в той же папке + os.replace. Бэкап *.bak до замены."""
    if CLAUDE_JSON.is_file():
        CLAUDE_JSON.with_suffix(".json.bak").write_text(CLAUDE_JSON.read_text())
    tmp = CLAUDE_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, CLAUDE_JSON)


def merge_mcp(prev_keys: list[str], *, dry_run: bool = False) -> tuple[int, list[str]]:
    """Слить наши MCP в ~/.claude.json mcpServers. Возвращает (errors, owned_keys).

    Только свои под-ключи: добавляет/обновляет из конфига, удаляет наши прошлые (prev_keys),
    выпавшие из конфига. Чужие сервера не трогает.
    """
    frag = build_mcp_fragment()
    owned = sorted(frag.keys())

    data, ok = _read()
    if not ok:
        print(
            "  ! ~/.claude.json не распарсился — MCP-merge пропущен (файл не тронут)."
        )
        return 1, prev_keys  # сохраняем прошлое владение, файл не меняем

    node = data.get("mcpServers")
    if not isinstance(node, dict):
        node = {}

    changes: list[str] = []
    for k in prev_keys:
        if k not in frag and k in node:
            del node[k]
            changes.append(f"-mcp[{k}]")
    for k, v in frag.items():
        if node.get(k) != v:
            node[k] = v
            changes.append(f"~mcp[{k}]")

    if node:
        data["mcpServers"] = node
    elif "mcpServers" in data:
        del data["mcpServers"]

    if not changes:
        return 0, owned

    print(f"MCP -> {CLAUDE_JSON} (user-scope)")
    for c in sorted(set(changes)):
        print(f"  {c}")
    if dry_run:
        print("  [dry-run] ~/.claude.json не изменён")
        return 0, owned

    _atomic_write(data)
    print(f"  записано ({len(set(changes))} изм.), бэкап .claude.json.bak.")
    return 0, owned


def remove_mcp(prev_keys: list[str], *, dry_run: bool = False) -> None:
    """Удалить наши MCP (prev_keys) из ~/.claude.json. Чужие не трогаем."""
    data, ok = _read()
    if not ok:
        return
    node = data.get("mcpServers")
    if not isinstance(node, dict):
        return
    removed = [k for k in prev_keys if k in node]
    for k in removed:
        del node[k]
    if not removed:
        return
    if node:
        data["mcpServers"] = node
    else:
        del data["mcpServers"]
    for k in removed:
        print(f"  -mcp[{k}] (~/.claude.json)")
    if not dry_run:
        _atomic_write(data)
