"""Точка входа CLI: без команды открывает TUI.

Запуск: `uv run start <команда>` (или `python -m cli`).
"""

from __future__ import annotations

import argparse
import sys

from . import completion, config, plugins, settings
from .install import Ctx
from .sections import M_ALIASES, M_TARGETS
from .submodule import add_submodule
from .up import run_up


def _cmd_up(args: argparse.Namespace) -> int:
    errors = run_up(
        dry_run=args.dry_run,
        force=args.force,
        skip_submodules=args.no_submodules,
        skip_seed=args.no_seed,
        skip_settings=args.no_settings,
        only=args.only,
    )
    return 1 if errors else 0


def _cmd_settings(args: argparse.Namespace) -> int:
    if args.remove:
        return settings.remove_managed(dry_run=args.dry_run)
    return settings.merge_into_settings(config.load_plugins(), dry_run=args.dry_run)


def _cmd_seed(args: argparse.Namespace) -> int:
    """Пересобрать plugin seed (+ merge settings), не трогая loose-symlink'и."""
    ctx = Ctx(dry_run=args.dry_run, force=False)
    res = plugins.build_seed(ctx)
    ctx.errors += settings.merge_into_settings(res.plugins, dry_run=args.dry_run)
    if ctx.errors:
        print(f"Готово с предупреждениями: {ctx.errors}.")
    return 1 if ctx.errors else 0


def _cmd_manage(args: argparse.Namespace) -> int:
    from .manage import run_manage  # Textual загружается только при открытии TUI.

    return run_manage(target=args.section)


def _cmd_add_submodule(args: argparse.Namespace) -> int:
    res = add_submodule(
        args.url,
        name=args.name,
        skills_subdir=args.skills_subdir,
        do_install=not args.no_install,
    )
    print(("✓ " if res.ok else "✗ ") + res.message)
    if res.ok and res.install_errors:
        print(f"  install с предупреждениями: {res.install_errors}")
    return 0 if res.ok else 1


def _cmd_completion(args: argparse.Namespace) -> int:
    return completion.write(check=args.check)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="start",
        description="Переносимый сетап машины: единый AI-каталог для Claude/Codex/Kimi, Files и TUI.",
    )
    sub = ap.add_subparsers(dest="cmd")
    ap.set_defaults(func=_cmd_manage, section=None)

    up = sub.add_parser(
        "up", help="синхронизация: сабмодули + плагины (seed) + symlink'и + settings"
    )
    up.add_argument(
        "--dry-run", action="store_true", help="показать план без изменений"
    )
    up.add_argument(
        "--force",
        action="store_true",
        help="перезаписать чужие файлы/симлинки (с бэкапом .bak)",
    )
    up.add_argument(
        "--no-submodules", action="store_true", help="пропустить git submodule update"
    )
    up.add_argument(
        "--no-seed", action="store_true", help="пропустить сборку plugin seed"
    )
    up.add_argument(
        "--no-settings", action="store_true", help="пропустить синхронизацию настроек"
    )
    up.add_argument(
        "--only",
        choices=["ai", "ai:claude", "ai:codex", "ai:kimi", "files"],
        default=None,
        help="гонять AI целиком, отдельный backend или files",
    )
    up.set_defaults(func=_cmd_up)

    st = sub.add_parser(
        "settings", help="merge managed-ключей в ~/.claude/settings.json (sidecar)"
    )
    st.add_argument("--dry-run", action="store_true", help="показать diff без записи")
    st.add_argument(
        "--remove",
        action="store_true",
        help="удалить managed-ключи по sidecar (чужое не трогается)",
    )
    st.set_defaults(func=_cmd_settings)

    sd = sub.add_parser(
        "seed", help="пересобрать plugin seed (.seed/) + merge settings"
    )
    sd.add_argument(
        "--dry-run", action="store_true", help="показать план без изменений"
    )
    sd.set_defaults(func=_cmd_seed)

    for section in M_TARGETS:
        if section not in M_ALIASES:
            tab = sub.add_parser(f"tab:{section}", help=f"открыть вкладку {section}")
            tab.set_defaults(func=_cmd_manage, section=section)

    addsub = sub.add_parser(
        "add-submodule",
        help="добавить git-сабмодуль в contrib/ и зарегистрировать source в config.toml",
    )
    addsub.add_argument("url", help="URL git-репозитория со скилами")
    addsub.add_argument("--name", help="имя папки в contrib/ (по умолчанию из URL)")
    addsub.add_argument(
        "--skills-subdir",
        default=None,
        help="подпапка со скилами относительно корня сабмодуля "
        "(по умолчанию автодетект; '' = корень)",
    )
    addsub.add_argument(
        "--no-install",
        action="store_true",
        help="не раскладывать symlink'и после добавления",
    )
    addsub.set_defaults(func=_cmd_add_submodule)

    comp = sub.add_parser(
        "completion",
        help="сгенерировать scripts/start-completion.bash из CLI (единый источник)",
    )
    comp.add_argument(
        "--check",
        action="store_true",
        help="не писать, только проверить актуальность (rc=1 если устарел)",
    )
    comp.set_defaults(func=_cmd_completion)

    return ap


def main() -> int:
    ap = build_parser()
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
