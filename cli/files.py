"""Установка dotfiles в $HOME симлинками или односторонней синхронизацией."""

from __future__ import annotations

import filecmp
import os
import shutil
import stat
import subprocess
import tempfile
import traceback
from pathlib import Path

from . import config
from .config import REPO_DIR
from .install import Ctx, link


def install_launcher(ctx: Ctx) -> None:
    """Симлинки в $HOME для удобного вызова `start`:

    • ~/.local/bin/start -> scripts/run.sh — вызов из любого места (run.sh резолвит REPO
      от своего реального пути сквозь симлинк, поэтому работает независимо от cwd;
      ~/.local/bin обычно уже в PATH);
    • ~/.local/share/bash-completion/completions/start -> scripts/start-completion.bash —
      bash-автодополнение подкоманд и разделов (`start <TAB>`). bash-completion@2
      подхватывает его по имени команды; без него — source файла в ~/.bashrc.

    Каталоги создаём при отсутствии.
    """
    home = Path.home()
    links = [
        (REPO_DIR / "scripts" / "run.sh", home / ".local" / "bin" / "start"),
        (
            REPO_DIR / "scripts" / "start-completion.bash",
            home / ".local" / "share" / "bash-completion" / "completions" / "start",
        ),
    ]
    for src, dst in links:
        if not ctx.dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
        link(ctx, src.resolve(), dst)


def install_files(ctx: Ctx) -> None:
    """Применить настроенный режим каждой записи, затем её posthook."""
    install_launcher(ctx)
    entries, warnings = config.load_dotfiles()
    for w in warnings:
        ctx.say(f"  ! {w}")
    if not entries:
        ctx.say("  (нет записей [[files.dotfiles]])")
        ctx.say()
        return
    for e in entries:
        src = (REPO_DIR / e["source"]).resolve()
        target = e.get("target") or ""
        dst = Path(target).expanduser() if target else None
        if dst is not None and e["mode"] == "sync":
            try:
                sync_path(ctx, src, dst)
            except (OSError, ValueError, RuntimeError):
                ctx.errors += 1
                ctx.say(traceback.format_exc())
                continue
        elif dst is not None:
            kind = "/" if src.is_dir() else ""
            if not ctx.dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)  # напр. ~/.config/nvim/
            link(ctx, src, dst, kind=kind)
        if e.get("posthook"):
            _run_posthook(ctx, e["posthook"], src, dst)
    ctx.say()


def _remove_target(ctx: Ctx, path: Path) -> None:
    ctx.say(f"  - {path}")
    if not ctx.dry_run:
        if not path.is_symlink() and path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def sync_path(ctx: Ctx, src: Path, dst: Path) -> None:
    """Зеркалировать одну запись. Устаревшие пути удаляются после копирования."""
    src = src.resolve(strict=True)
    dst = dst.parent.resolve() / dst.name
    if src.is_relative_to(dst) or dst.is_relative_to(src) or dst.name == "..":
        raise ValueError(f"Пересечение источника и назначения: {src} → {dst}")
    stale: list[Path] = []
    pending = [(src, dst, True)]
    while pending:
        source, target, inspect_target = pending.pop()
        source_mode = source.lstat().st_mode
        directory = stat.S_ISDIR(source_mode)
        if not directory and not stat.S_ISREG(source_mode):
            raise ValueError(f"Ожидался обычный файл или каталог: {source}")
        exists = inspect_target and os.path.lexists(target)
        real_dir = exists and not target.is_symlink() and target.is_dir()
        if directory:
            children = sorted(source.iterdir())
            if real_dir:
                names = {child.name for child in children}
                stale.extend(
                    child for child in target.iterdir() if child.name not in names
                )
            else:
                if exists:
                    _remove_target(ctx, target)
                ctx.say(f"  + {target}/")
                if not ctx.dry_run:
                    target.mkdir(parents=True, exist_ok=True)
            pending.extend(
                (child, target / child.name, real_dir) for child in reversed(children)
            )
            continue
        if exists and not target.is_symlink() and target.is_file():
            if stat.S_IMODE(source_mode) == stat.S_IMODE(
                target.stat().st_mode
            ) and filecmp.cmp(source, target, shallow=False):
                continue
        ctx.say(f"  + {source} → {target}")
        if ctx.dry_run:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            temporary = Path(tmp.name)
        try:
            shutil.copy2(source, temporary)
            if real_dir:
                _remove_target(ctx, target)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    for path in stale:
        _remove_target(ctx, path)


def _run_posthook(ctx: Ctx, cmd: str, src: Path, dst: Path | None) -> None:
    """Выполнить posthook записи [[files.dotfiles]].

    Команда — доверенный shell из версионного config.toml. Запускается в корне репо;
    в окружении доступны SOURCE (абсолютный путь source в репо) и TARGET (развёрнутый
    target или пустая строка). Идемпотентность — на совести команды (напр. `defaults
    write` идемпотентна). Ненулевой rc — предупреждение (не фатально), ctx.errors += 1.
    """
    if ctx.dry_run:
        ctx.say(f"  [dry-run] posthook: {cmd}")
        return
    env = {**os.environ, "SOURCE": str(src), "TARGET": str(dst) if dst else ""}
    proc = subprocess.run(
        cmd, shell=True, cwd=REPO_DIR, env=env, capture_output=True, text=True
    )
    if proc.returncode == 0:
        ctx.say(f"  + posthook: {cmd}")
    else:
        err = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
        ctx.say(f"  ! posthook не удался (rc {proc.returncode}): {cmd}")
        ctx.say(f"    {err[0]}")
        ctx.errors += 1
