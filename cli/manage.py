"""manage.py — Textual TUI для управления обоими доменами.

Три домена (как в config.toml) переключаются клавишей F2 (norton-стиль), а не
вкладкой — чтобы не было табов-над-табами:
  AI  — вкладки:
    Агенты  — агенты из [[ai.agents]], сгруппированы по источнику. Enter — source.
    Скилы   — статус/имя/источник/описание. Enter — `SKILL.md`. Space/`t` вкл/выкл скил
              (или весь источник на заголовке), `g` — глобально; правится `enabled` в
              config.toml/config.local.toml, затем install (без сабмодулей).
    Плагины — [[ai.plugins]]: `g` открывает modal global/local настроек и синхронизирует
              установленные клиенты перед закрытием.
    MCP     — [[ai.mcp]]: toggle → настройки поддерживаемых клиентов.
  Files   — dotfiles ([[files.dotfiles]]): просмотр записей (source/target/posthook).
            Тогглов нет — dotfiles не выключаются; Enter показывает детали записи.
  Команды — разовые действия ([[commands.tasks]]): r/Enter запускают команду для
            текущей ОС (с выходом из TUI, чтобы sudo мог спросить пароль).

Запуск: `uv run start`.
"""

from __future__ import annotations

import curses
import io
import json
import os
import signal
import subprocess
import sys
import traceback
from contextlib import redirect_stdout
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Footer,
    Header,
    Input,
    Markdown,
    Static,
    TabbedContent,
    TabPane,
)

from . import config
from .command_sdk import load_provider
from .command_sdk.screen import TaskTableScreen
from .sections import M_TARGETS
from .submodule import add_submodule
from .up import run_up


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _platform_label(platforms: tuple[str, ...]) -> str:
    if not platforms:
        return "[red]none[/]"
    if set(platforms) == set(config.PLATFORMS):
        return "[green]All[/]"
    return "[yellow]" + ", ".join(platform.title() for platform in platforms) + "[/]"


def _as_json_block(raw: str) -> str:
    """JSON-текст → markdown code-fence ```json (иначе Markdown схлопывает переносы).

    Дополнительно pretty-print (indent=2) — на случай минифицированного файла. Если
    не парсится как JSON — отдаём исходник в fence как есть.
    """
    try:
        pretty = json.dumps(json.loads(raw), indent=2, ensure_ascii=False)
    except (json.JSONDecodeError, ValueError):
        pretty = raw
    return f"```json\n{pretty}\n```"


def _state_cells(
    enabled: bool, enabled_base: bool, enabled_local: bool | None
) -> tuple[str, str, str]:
    """Три ячейки статуса строки: лампочка (итог) + глобально + локально.

    Лампочка 💡/○ — эффективный статус (итог с учётом оверрайда). «Гл» — значение
    из config.toml, «Лок» — из config.local.toml (— если оверрайда нет). Локальный
    оверрайд подсвечиваем cyan: именно он определяет итог, маскируя глобальное значение.
    """
    lamp = "💡" if enabled else "[dim]○[/]"
    g = "[green]on[/]" if enabled_base else "[dim]off[/]"
    if enabled_local is None:
        loc = "[dim]—[/]"
    else:
        loc = "[cyan]on[/]" if enabled_local else "[cyan]off[/]"
    return lamp, g, loc


def _clear_plugin_flag(plugin: str) -> None:
    """Best-effort снять stale active-флаг плагина при его выключении.

    Плагины вроде caveman/ponytail держат $CLAUDE_CONFIG_DIR/.<plugin>-active, пока
    активны, и по нему statusline рисует HUD-бейдж. После выключения их SessionStart-хук
    больше не запускается и флаг сам не убирается — снимаем его тут, чтобы бейдж пропал
    сразу, а не висел до перезапуска сессии (которая бы его и так не переписала).
    ponytail: имя флага — конвенция .<plugin>-active, эвристика; symlink/чужое не трогаем.
    """
    base = Path(
        os.environ.get("CLAUDE_CONFIG_DIR")
        or os.environ.get("CLAUDE_HOME")
        or Path.home() / ".claude"
    )
    flag = base / f".{plugin}-active"
    try:
        if flag.is_file() and not flag.is_symlink():
            flag.unlink()
    except OSError:
        pass


class ContentScreen(ModalScreen):
    """Модалка с содержимым .md-файла (агент или скил). Esc/q/Enter — закрыть."""

    BINDINGS = [
        Binding("escape,q,enter", "dismiss", "Close", show=True),
    ]

    def __init__(
        self, title: str, path: Path | None = None, *, text: str | None = None
    ) -> None:
        super().__init__()
        self._title = title
        self._path = path
        self._text = (
            text  # альтернатива path: показать готовый текст (напр. JSON-спека MCP)
        )

    def compose(self) -> ComposeResult:
        if self._text is not None:
            text = self._text
            subtitle = ""
        else:
            try:
                raw = self._path.read_text(errors="replace")
            except OSError as e:
                text = f"# {self._title}\n\nFailed to read `{self._path}`:\n\n```\n{e}\n```"
            else:
                # .json рендерим как code-fence (Markdown иначе схлопывает переносы);
                # .md — как есть (это и есть markdown).
                text = _as_json_block(raw) if self._path.suffix == ".json" else raw
            subtitle = str(self._path)
        with Container(id="modal-box"):
            yield Static(f"[b]{self._title}[/]  [dim]{subtitle}[/]", id="modal-title")
            with VerticalScroll(id="modal-scroll"):
                yield Markdown(text)
            yield Static(
                "[dim]Esc / q / Enter — close · ↑↓ PgUp/PgDn — scroll[/]",
                id="modal-hint",
            )

    def action_dismiss(self, result=None) -> None:
        self.dismiss()


class AddSubmoduleScreen(ModalScreen):
    """Модалка добавления сабмодуля. Поля: URL, имя (опц.), подпапка (опц.).

    Enter в любом поле / на кнопке-инструкции запускает добавление. Возвращает
    (через dismiss) словарь полей или None при отмене. Сам git-вызов делает
    вызывающая сторона — модалка только собирает ввод.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
    ]

    def compose(self) -> ComposeResult:
        with Container(id="modal-box"):
            yield Static("[b]Add submodule[/]", id="modal-title")
            with VerticalScroll(id="modal-scroll"):
                yield Static("Git repo URL with skills:")
                yield Input(placeholder="https://github.com/owner/repo", id="sub-url")
                yield Static("Folder name in contrib/ [dim](empty = from URL)[/]:")
                yield Input(placeholder="(auto)", id="sub-name")
                yield Static("Skills subdir [dim](empty = autodetect)[/]:")
                yield Input(placeholder="(autodetect)", id="sub-subdir")
            yield Static("[dim]Enter — add · Esc — cancel[/]", id="modal-hint")

    def on_mount(self) -> None:
        self.query_one("#sub-url", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def _submit(self) -> None:
        url = self.query_one("#sub-url", Input).value.strip()
        if not url:
            self.query_one("#modal-hint", Static).update("[yellow]URL required[/]")
            return
        name = self.query_one("#sub-name", Input).value.strip() or None
        subdir = self.query_one("#sub-subdir", Input).value.strip()
        # пусто → автодетект (None); заполнено → точное значение.
        self.dismiss(
            {"url": url, "name": name, "skills_subdir": subdir if subdir else None}
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class PluginSettingsScreen(ModalScreen[bool]):
    """Настройки plugin scope. Закрывается после полной успешной синхронизации."""

    BINDINGS = [
        Binding("escape,q", "cancel", "Cancel", show=True),
    ]

    def __init__(self, plugin: config.Plugin) -> None:
        super().__init__()
        self._plugin = plugin
        self._saving = False

    def compose(self) -> ComposeResult:
        local_enabled = (
            self._plugin.enabled_local
            if self._plugin.enabled_local is not None
            else self._plugin.enabled_base
        )
        with Container(id="plugin-settings-box"):
            yield Static(f"[b]{self._plugin.ref}[/]", id="modal-title")
            yield Checkbox(
                "Global — config.toml, all machines",
                value=self._plugin.enabled_base,
                id="plugin-global",
            )
            yield Checkbox(
                "Local — config.local.toml, this machine",
                value=local_enabled,
                id="plugin-local",
            )
            yield Static(
                "Save applies both values and synchronizes installed AI clients before closing.",
                classes="plugin-settings-help",
            )
            with VerticalScroll(id="plugin-settings-output"):
                yield Static("", id="plugin-settings-status", markup=False)
            with Horizontal(id="plugin-settings-actions"):
                yield Button("Save", variant="primary", id="plugin-settings-save")
            yield Static("[dim]Esc / q — cancel[/]", id="modal-hint")

    def on_mount(self) -> None:
        self.query_one("#plugin-settings-output", VerticalScroll).can_focus = False
        self.query_one("#plugin-global", Checkbox).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "plugin-settings-save":
            self._save()

    def _save(self) -> None:
        if self._saving:
            return
        global_enabled = self.query_one("#plugin-global", Checkbox).value
        local_enabled = self.query_one("#plugin-local", Checkbox).value
        self._set_saving(True)
        self._save_worker(global_enabled, local_enabled)

    def _set_saving(self, saving: bool) -> None:
        self._saving = saving
        self.query_one("#plugin-global", Checkbox).disabled = saving
        self.query_one("#plugin-local", Checkbox).disabled = saving
        button = self.query_one("#plugin-settings-save", Button)
        button.disabled = saving
        button.label = "Saving…" if saving else "Save"
        if saving:
            self.query_one("#plugin-settings-output", VerticalScroll).can_focus = True
            self.query_one("#plugin-settings-status", Static).update(
                "Applying configuration and synchronizing installed AI clients…"
            )

    @work(thread=True, exclusive=True)
    def _save_worker(self, global_enabled: bool, local_enabled: bool) -> None:
        output = io.StringIO()
        try:
            config.set_plugin_enabled(self._plugin.source, enabled=global_enabled)
            config.set_plugin_enabled_local(self._plugin.source, enabled=local_enabled)
            if not local_enabled:
                _clear_plugin_flag(self._plugin.plugin)
            with redirect_stdout(output):
                errors = run_up(skip_submodules=True, quiet=True)
        except Exception:
            details = output.getvalue() + traceback.format_exc()
            self.app.call_from_thread(self._save_failed, details)
            return
        self.app.call_from_thread(self._save_done, errors, output.getvalue())

    def _save_done(self, errors: int, output: str) -> None:
        if errors:
            self._set_saving(False)
            details = output.strip() or f"Synchronization returned {errors} error(s)."
            self.query_one("#plugin-settings-status", Static).update(details)
            return
        self.dismiss(True)

    def _save_failed(self, details: str) -> None:
        self._set_saving(False)
        self.query_one("#plugin-settings-status", Static).update(details)

    def action_cancel(self) -> None:
        if self._saving:
            self.query_one("#plugin-settings-status", Static).update(
                "Synchronization is still running."
            )
            return
        self.dismiss(False)


class AgentsPane(TabPane):
    """Просмотр агентов. Enter открывает модалку с телом .md."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Параллельно строкам таблицы: Agent или None для строк-разделителей.
        self._row_map: list[config.Agent | None] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="agents-table", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        table = self.query_one("#agents-table", DataTable)
        table.add_column("Agent", width=20)
        table.add_column("Platforms", width=13)
        table.add_column("Description")
        self._row_map = []
        last_source: str | None = None
        for a in config.load_agents():
            if a.source != last_source:
                # Заголовок-разделитель группы источника.
                table.add_row(f"[b]{a.source}[/]", "", "", height=1)
                self._row_map.append(None)
                last_source = a.source
            table.add_row(
                f"  {a.name}",
                _platform_label(a.platforms),
                _truncate(a.description, 100),
            )
            self._row_map.append(a)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        row = event.cursor_row
        if row is None or row >= len(self._row_map):
            return
        a = self._row_map[row]
        if a is None:  # строка-разделитель
            return
        self.app.push_screen(ContentScreen(a.name, a.path))


class PluginsPane(TabPane):
    """Просмотр общих AI-плагинов. `g` открывает global/local настройки."""

    BINDINGS = [
        Binding("g", "configure", "Configure", show=True),
    ]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._row_map: list[config.Plugin] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="plugins-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="plugins-status")

    def on_mount(self) -> None:
        table = self.query_one("#plugins-table", DataTable)
        table.add_column("💡", width=3)
        table.add_column("Plugin (plugin@marketplace)", width=40)
        table.add_column("Platforms", width=13)
        table.add_column("Gl", width=5)
        table.add_column("Loc", width=5)
        table.add_column("⚠", width=3)
        table.add_column("Description")
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#plugins-table", DataTable)
        prev = table.cursor_row
        table.clear()
        self._row_map = []
        plugins = config.load_plugins()
        for p in plugins:
            lamp, g, loc = _state_cells(p.enabled, p.enabled_base, p.enabled_local)
            ref = p.ref if p.enabled else f"[dim]{p.ref}[/]"
            warn = "[yellow]⚠[/]" if p.session_start_hooks else ""
            table.add_row(
                lamp,
                ref,
                _platform_label(p.platforms),
                g,
                loc,
                warn,
                _truncate(p.description, 55),
            )
            self._row_map.append(p)
        if self._row_map:
            table.move_cursor(row=min(prev, len(self._row_map) - 1))
        if not plugins:
            self._status("No [[plugins]] sources in config.toml", warn=True)

    def _status(self, msg: str, *, warn: bool = False) -> None:
        st = self.query_one("#plugins-status", Static)
        st.update(f"[{'yellow' if warn else 'green'}]{msg}[/]")

    def _at_cursor(self) -> config.Plugin | None:
        table = self.query_one("#plugins-table", DataTable)
        row = table.cursor_row
        if row is None or row >= len(self._row_map):
            return None
        return self._row_map[row]

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        p = self._at_cursor()
        if p is not None:
            platform = next(iter(p.platform_paths), "claude")
            root = p.platform_paths.get(platform, p.path)
            self.app.push_screen(
                ContentScreen(p.ref, config.plugin_manifest_path(root, platform))
            )

    def action_configure(self) -> None:
        p = self._at_cursor()
        if p is None:
            return
        self.app.push_screen(PluginSettingsScreen(p), self._settings_done)

    def _settings_done(self, saved: bool | None) -> None:
        self._reload()
        if saved:
            self._status("Plugin settings saved ✓ AI clients updated. Restart clients.")


class McpPane(TabPane):
    """Просмотр + toggle MCP-серверов ([[mcp]] → ~/.claude.json user-scope).

    `t`/Space — toggle ЛОКАЛЬНО (config.local.toml); `g` — ГЛОБАЛЬНО (config.toml).
    Оба мержат ~/.claude.json. Enter показывает JSON-спеку сервера. 💡 — итоговый
    статус; «Гл»/«Лок» — глобально/локально (— = локального оверрайда нет).
    """

    BINDINGS = [
        Binding("space,t", "toggle_local", "Toggle (local)", show=True),
        Binding("g", "toggle_global", "Toggle (global)", show=True),
    ]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._row_map: list[config.McpServer] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="mcp-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="mcp-status")

    def on_mount(self) -> None:
        table = self.query_one("#mcp-table", DataTable)
        table.add_column("💡", width=3)
        table.add_column("MCP", width=24)
        table.add_column("Platforms", width=13)
        table.add_column("Gl", width=5)
        table.add_column("Loc", width=5)
        table.add_column("Command / URL")
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#mcp-table", DataTable)
        prev = table.cursor_row
        table.clear()
        self._row_map = []
        mcp, _ = config.load_mcp()
        for m in mcp:
            lamp, g, loc = _state_cells(m.enabled, m.enabled_base, m.enabled_local)
            if m.local_only:
                g = "[dim]—[/]"
            name = m.name if m.enabled else f"[dim]{m.name}[/]"
            srv = m.server or {}
            desc = srv.get("command", "") and (
                srv["command"] + " " + " ".join(srv.get("args", []))
            )
            desc = desc or srv.get("url", "")
            table.add_row(
                lamp, name, _platform_label(m.platforms), g, loc, _truncate(desc, 55)
            )
            self._row_map.append(m)
        if self._row_map:
            table.move_cursor(row=min(prev, len(self._row_map) - 1))
        elif not mcp:
            self._status("No [[mcp]] sources in config.toml", warn=True)

    def _status(self, msg: str, *, warn: bool = False) -> None:
        st = self.query_one("#mcp-status", Static)
        st.update(f"[{'yellow' if warn else 'green'}]{msg}[/]")

    def _at_cursor(self) -> config.McpServer | None:
        table = self.query_one("#mcp-table", DataTable)
        row = table.cursor_row
        if row is None or row >= len(self._row_map):
            return None
        return self._row_map[row]

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        m = self._at_cursor()
        if m is not None:
            self.app.push_screen(
                ContentScreen(
                    m.name,
                    text=f"```json\n{json.dumps(m.server or {}, indent=2, ensure_ascii=False)}\n```",
                )
            )

    def action_toggle_local(self) -> None:
        self._toggle(local=True)

    def action_toggle_global(self) -> None:
        self._toggle(local=False)

    def _toggle(self, *, local: bool) -> None:
        m = self._at_cursor()
        if m is None:
            return
        if not local and m.local_only:
            self._status(f"{m.name} задан только в config.local.toml", warn=True)
            return
        if local:
            new_enabled = not m.enabled
            config.set_mcp_enabled_local(m.name, enabled=new_enabled)
        else:
            new_enabled = not m.enabled_base
            config.set_mcp_enabled(m.name, enabled=new_enabled)
        verb = "enabled" if new_enabled else "disabled"
        scope = "locally" if local else "globally"
        masked = (
            " (local override active)"
            if (not local and m.enabled_local is not None)
            else ""
        )
        self._status(f"{m.name} {verb} {scope}{masked} — updating MCP settings…")
        self._merge_worker(f"{m.name} {verb} {scope}{masked}")

    @work(thread=True, exclusive=True)
    def _merge_worker(self, what: str) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            # settings+claude.json merge нужны; seed/сабмодули — нет.
            errors = run_up(skip_submodules=True, skip_seed=True, quiet=True)
        self.app.call_from_thread(self._merge_done, what, errors)

    def _merge_done(self, what: str, errors: int) -> None:
        if errors:
            self._status(
                f"{what}, but with warnings ({errors}). Restart clients.", warn=True
            )
        else:
            self._status(f"{what} ✓ MCP settings updated. Restart clients.")
        self._reload()


class SkillsPane(TabPane):
    """Просмотр + toggle. Enter открывает SKILL.md, Space/`t` переключает."""

    BINDINGS = [
        Binding("space,t", "toggle_local", "Toggle (local)", show=True),
        Binding("g", "toggle_global", "Toggle (global)", show=True),
        Binding("a", "add_submodule", "Add submodule", show=True),
    ]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Параллельно строкам таблицы: Skill — строка-скил; str — строка-заголовок
        # источника (хранит его path, чтобы space по заголовку toggle'ил весь источник).
        self._row_map: list[config.Skill | str] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="skills-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="skills-status")

    def on_mount(self) -> None:
        table = self.query_one("#skills-table", DataTable)
        table.add_column("◉", width=3)
        table.add_column("Skill", width=26)
        table.add_column("Platforms", width=13)
        table.add_column("Description")
        self._reload()
        table.focus()

    def _at_cursor(self) -> config.Skill | str | None:
        """Объект под курсором: Skill (строка-скил), str (заголовок источника) или None."""
        table = self.query_one("#skills-table", DataTable)
        row = table.cursor_row
        if row is None or row >= len(self._row_map):
            return None
        return self._row_map[row]

    def _reload(self) -> None:
        table = self.query_one("#skills-table", DataTable)
        prev = table.cursor_row
        table.clear()
        cfg = config.load()
        self._row_map = []

        # Сгруппировано по источнику; для заголовка считаем, все ли скилы вкл.
        by_source: dict[str, list[config.Skill]] = {}
        for s in cfg.skills:
            by_source.setdefault(s.source, []).append(s)

        last_source: str | None = None
        for s in cfg.skills:
            if s.source != last_source:
                # Заголовок-разделитель группы источника. Маркер ◉/◐/○ — все/часть/ни одного.
                group = by_source[s.source]
                on = sum(g.enabled for g in group)
                head = (
                    "[green]◉[/]"
                    if on == len(group)
                    else ("○" if on == 0 else "[yellow]◐[/]")
                )
                table.add_row(head, f"[b]{s.source}[/]", "", "", height=1)
                self._row_map.append(s.source)
                last_source = s.source
            mark = "[green]●[/]" if s.enabled else "[dim]○[/]"
            name = f"  {s.name}" if s.enabled else f"  [dim]{s.name}[/]"
            table.add_row(
                mark, name, _platform_label(s.platforms), _truncate(s.description, 80)
            )
            self._row_map.append(s)

        if self._row_map:
            # Курсор на той же строке (toggle не меняет число строк); без снапа.
            table.move_cursor(row=min(prev, len(self._row_map) - 1))
        if cfg.warnings:
            self._status("⚠ " + "; ".join(cfg.warnings[:3]), warn=True)

    def _status(self, msg: str, *, warn: bool = False) -> None:
        st = self.query_one("#skills-status", Static)
        color = "yellow" if warn else "green"
        st.update(f"[{color}]{msg}[/]")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        row = event.cursor_row
        if row is None or row >= len(self._row_map):
            return
        s = self._row_map[row]
        if not isinstance(s, config.Skill):  # заголовок источника
            return
        self.app.push_screen(ContentScreen(s.name, s.path / "SKILL.md"))

    def action_toggle_local(self) -> None:
        self._toggle(local=True)

    def action_toggle_global(self) -> None:
        self._toggle(local=False)

    def _toggle(self, *, local: bool) -> None:
        target = self._at_cursor()
        if isinstance(target, str):  # заголовок источника → toggle всему содержимому
            self._toggle_source(target, local=local)
        elif isinstance(target, config.Skill):
            self._toggle_skill(target, local=local)

    def _toggle_skill(self, skill: config.Skill, *, local: bool) -> None:
        new_enabled = not skill.enabled
        if local:
            config.set_skill_enabled_local(
                skill.source, skill.name, enabled=new_enabled
            )
        else:
            config.set_skill_enabled(skill.source, skill.name, enabled=new_enabled)
        verb = "enabled" if new_enabled else "disabled"
        scope = "locally" if local else "globally"
        self._apply_and_report(f"{skill.name} {verb} {scope}")

    def _toggle_source(self, source: str, *, local: bool) -> None:
        # Все вкл → выключить весь источник; иначе (часть/ни одного) → включить все.
        cfg = config.load()
        group = [s for s in cfg.skills if s.source == source]
        new_enabled = not (group and all(s.enabled for s in group))
        if local:
            config.set_source_enabled_local(source, enabled=new_enabled)
        else:
            config.set_source_enabled(source, enabled=new_enabled)
        verb = "enabled" if new_enabled else "disabled"
        scope = "locally" if local else "globally"
        self._apply_and_report(f"source {source} {verb} {scope} ({len(group)} skills)")

    def _apply_and_report(self, what: str) -> None:
        """install (без сабмодулей) + статус + перерисовка."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            # Toggle loose-скила: пересборка seed/merge settings не нужна — быстрый путь.
            errors = run_up(
                skip_submodules=True, skip_seed=True, skip_settings=True, quiet=True
            )
        if errors:
            self._status(f"{what}, but install had warnings ({errors})", warn=True)
        else:
            self._status(f"{what} ✓ symlinks updated")
        self._reload()

    def action_add_submodule(self) -> None:
        self.app.push_screen(AddSubmoduleScreen(), self._on_submodule_form)

    def _on_submodule_form(self, fields: dict | None) -> None:
        if not fields:  # отмена
            return
        self._status(f"adding submodule {fields['url']} …")
        # git submodule add сетевой — может занять время; выполняем в thread-воркере,
        # чтобы не блокировать UI-поток. Результат рисуем через call_from_thread.
        self._add_submodule_worker(fields)

    @work(thread=True, exclusive=True)
    def _add_submodule_worker(self, fields: dict) -> None:
        res = add_submodule(
            fields["url"],
            name=fields["name"],
            skills_subdir=fields["skills_subdir"],
            quiet=True,
        )
        self.app.call_from_thread(self._on_submodule_done, res)

    def _on_submodule_done(self, res) -> None:
        if res.ok:
            msg = res.message
            if res.install_errors:
                msg += f" (install: {res.install_errors} warnings)"
            self._status(f"✓ {msg}")
            self._reload()
        else:
            self._status(f"✗ {res.message}", warn=True)


class StatusPane(TabPane):
    """Read-only summary of the configured client status lines."""

    def compose(self) -> ComposeResult:
        yield DataTable(id="status-table", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        table = self.query_one("#status-table", DataTable)
        table.add_column("Platform", width=12)
        table.add_column("Implementation", width=24)
        table.add_column("Configuration")
        claude_status = config.load_statusline("claude")
        table.add_row(
            "Claude",
            "command renderer",
            (claude_status or {}).get("command", "[dim]disabled[/]"),
        )
        for platform in ("codex", "kimi"):
            status = config.load_statusline(platform)
            table.add_row(
                platform.title(),
                "native TUI footer",
                ", ".join((status or {}).get("items", [])) or "[dim]disabled[/]",
            )


class FilesPane(Container):
    """Домен Files ($HOME): dotfiles ([[files.dotfiles]]) — просмотр.

    Тогглов нет (dotfiles не выключаются, у них нет `enabled`), только просмотр
    записей: источник в репо, target в $HOME (— если только posthook), posthook.
    Enter — детали записи. Не TabPane (домен Files — единственная вьюха, без
    вложенных вкладок), поэтому обычный Container внутри доменной вкладки.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._row_map: list[dict] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="files-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="files-status")

    def on_mount(self) -> None:
        table = self.query_one("#files-table", DataTable)
        table.add_column("Source (repo)", width=28)
        table.add_column("→ $HOME", width=24)
        table.add_column("Mode")
        table.add_column("posthook")
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#files-table", DataTable)
        table.clear()
        self._row_map = []
        entries, warnings = config.load_dotfiles()
        for e in entries:
            target = e.get("target") or "[dim]—[/]"
            ph = e.get("posthook") or ""
            ph_cell = _truncate(ph, 60) if ph else "[dim]—[/]"
            table.add_row(
                e["source"], target, e["mode"] if e["target"] else "—", ph_cell
            )
            self._row_map.append(e)
        st = self.query_one("#files-status", Static)
        if warnings:
            st.update("[yellow]⚠ " + "; ".join(warnings[:3]) + "[/]")
        elif not entries:
            st.update("[yellow]No [[files.dotfiles]] entries in config.toml[/]")
        else:
            st.update("")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        row = event.cursor_row
        if row is None or row >= len(self._row_map):
            return
        e = self._row_map[row]
        lines = [f'source = "{e["source"]}"']
        if e.get("target"):
            lines.extend([f'target = "{e["target"]}"', f'mode = "{e["mode"]}"'])
        if e.get("posthook"):
            lines.append(f"posthook = '{e['posthook']}'")
        text = "```toml\n[[files.dotfiles]]\n" + "\n".join(lines) + "\n```"
        self.app.push_screen(ContentScreen(e["source"], text=text))


class CommandsPane(Container):
    """Домен «Команды»: разовые действия ([[commands.tasks]]) — запуск по требованию.

    Enter запускает команду для текущей ОС; `r` перечитывает config.toml. Запуск идёт
    с выходом из TUI (app.suspend) — команда получает реальный терминал, поэтому sudo
    может спросить пароль. cwd = корень репо, в env прокинут `REPO` (абсолютный путь) —
    чтобы команда ссылалась на скрипты репо независимо от cwd. Команда без варианта
    под текущую ОС помечена недоступной и не запускается.
    """

    BINDINGS = [
        Binding("enter", "run", "Run", show=True),
        Binding("r", "reload", "Reload", show=True),
    ]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # None — заголовок категории или разделитель недоступных команд.
        self._row_map: list[config.Task | None] = []

    def compose(self) -> ComposeResult:
        yield DataTable(id="commands-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="commands-status")

    def on_mount(self) -> None:
        table = self.query_one("#commands-table", DataTable)
        table.add_column("💡", width=3)
        table.add_column("Command", width=26)
        table.add_column("Run (this OS)")
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#commands-table", DataTable)
        prev = table.cursor_row
        table.clear()
        self._row_map = []
        tasks, warnings = config.load_tasks()

        def add_task(t: config.Task) -> None:
            cmd = t.command
            lamp = "💡" if cmd else "[dim]○[/]"
            title = t.title + (" [yellow]🔒[/]" if t.sudo else "")
            run_cell = _truncate(cmd, 70) if cmd else "[dim]— no variant for this OS[/]"
            table.add_row(lamp, title, run_cell)
            self._row_map.append(t)

        # Доступные на этой ОС — сверху; недоступные — под разделитель, чтобы не мешались.
        available = [t for t in tasks if t.command]
        unavailable = [t for t in tasks if not t.command]
        for batch in (available, unavailable):
            if batch is unavailable and unavailable:
                table.add_row("", "[dim]─── недоступные на этой ОС ───[/]", "")
                self._row_map.append(None)
            categories: dict[str, list[config.Task]] = {}
            for t in batch:
                categories.setdefault(t.category, []).append(t)
            for category, entries in categories.items():
                table.add_row("", Text(f"── {category} ──", style="bold cyan"), "")
                self._row_map.append(None)
                for t in entries:
                    add_task(t)
        if self._row_map:
            row = min(prev, len(self._row_map) - 1)
            while row < len(self._row_map) - 1 and self._row_map[row] is None:
                row += 1
            table.move_cursor(row=row)
        st = self.query_one("#commands-status", Static)
        if warnings:
            st.update("[yellow]⚠ " + "; ".join(warnings[:3]) + "[/]")
        elif not tasks:
            st.update("[yellow]No [[commands.tasks]] in config.toml[/]")
        else:
            st.update("[dim]Enter — run · r — reload[/]")

    def _status(self, msg: str, *, warn: bool = False) -> None:
        self.query_one("#commands-status", Static).update(
            f"[{'yellow' if warn else 'green'}]{msg}[/]"
        )

    def _at_cursor(self) -> config.Task | None:
        table = self.query_one("#commands-table", DataTable)
        row = table.cursor_row
        if row is None or row >= len(self._row_map):
            return None
        return self._row_map[row]

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.action_run()

    def action_reload(self) -> None:
        self._reload()
        self._status("Commands reloaded ✓")

    def action_run(self) -> None:
        t = self._at_cursor()
        if t is None:
            return
        cmd = t.command
        if cmd is None:
            self._status(
                f"{t.title}: no variant for this OS ({sys.platform})", warn=True
            )
            return
        if t.provider:
            try:
                provider = load_provider(t.provider)
                if t.sudo:
                    with self.app.suspend():
                        rc = subprocess.run(
                            ["sudo", "-v"], cwd=config.REPO_DIR
                        ).returncode
                    if rc:
                        self._status(
                            f"{t.title}: sudo отменён или недоступен", warn=True
                        )
                        return
                self.app.push_screen(TaskTableScreen(t, provider))
            except KeyboardInterrupt:
                self._status(f"{t.title}: запуск отменён", warn=True)
            except Exception:
                self.notify(traceback.format_exc(), severity="error", timeout=15)
            return
        # Выходим из TUI на время запуска: команда получает реальный терминал (sudo
        # сможет спросить пароль), после — возвращаемся и показываем результат. Запуск в
        # корне репо + env REPO (абсолютный путь) — чтобы команда ссылалась на скрипты
        # репо (напр. "$REPO/scripts/...") независимо от cwd запуска manage.
        env = {**os.environ, "REPO": str(config.REPO_DIR)}
        with self.app.suspend():
            # app.suspend() не чистит обычный буфер терминала — вывод команды лёг бы
            # поверх кадра TUI. Чистим экран + scrollback явно (ANSI): 2J экран, 3J
            # историю, H — курсор в начало.
            print("\x1b[2J\x1b[3J\x1b[H", end="", flush=True)
            print(f"$ {cmd}\n")
            # Ctrl+C должен прерывать только команду, а не сам TUI. Иначе SIGINT летит
            # всей foreground-группе, и родитель (Textual) завершается при возврате из
            # suspend. Родитель игнорирует SIGINT (ядро его отбрасывает — до Textual он
            # не доходит), а дочерний процесс сбрасывает обработчик в SIG_DFL (preexec),
            # чтобы Ctrl+C его штатно прерывал.
            prev_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN)
            try:
                rc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=config.REPO_DIR,
                    env=env,
                    preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
                ).returncode
                # Пауза перед возвратом: иначе TUI перерисуется поверх вывода и ошибку/итог
                # не успеть прочитать. Ждём Enter (Ctrl-D тоже возвращает).
                label = f"stopped by signal {-rc}" if rc < 0 else f"exit {rc}"
                try:
                    input(f"\n[{label} — press Enter to return to manager]")
                except (EOFError, KeyboardInterrupt):
                    pass
            finally:
                signal.signal(signal.SIGINT, prev_sigint)
        if rc == 0:
            self._status(f"{t.title}: done ✓")
        elif rc < 0:
            self._status(f"{t.title}: остановлена (сигнал {-rc})", warn=True)
        else:
            self._status(f"{t.title}: exited with code {rc}", warn=True)


# Домены верхнего уровня: (id контента, подпись). Порядок = порядок цикла по F2.
_DOMAINS = [
    ("dom-ai", "AI"),
    ("dom-files", "Files"),
    ("dom-commands", "Commands"),
]


class ManagerApp(App):
    """Корневое приложение: домены Claude (Агенты/Скилы/Плагины/MCP), Files (dotfiles),
    Команды (разовые действия). Переключение доменов — F2 (norton-стиль)."""

    TITLE = "start — manager (AI · Files · Commands)"

    CSS = """
    Screen { layout: vertical; }
    DataTable { height: 1fr; }
    #skills-status { height: 1; padding: 0 1; }
    #plugins-status { height: 1; padding: 0 1; }
    #mcp-status { height: 1; padding: 0 1; }
    #files-status { height: 1; padding: 0 1; }
    #commands-status { height: 1; padding: 0 1; }
    #domain-bar { height: 1; padding: 0 1; background: $boost; }

    ContentScreen { align: center middle; }
    #modal-box {
        width: 90%;
        height: 90%;
        border: round $accent;
        background: $surface;
        padding: 0 1;
    }
    #modal-title { height: 1; padding: 0 1; background: $boost; }
    #modal-scroll { height: 1fr; padding: 0 1; }
    #modal-hint { height: 1; padding: 0 1; color: $text-muted; }
    PluginSettingsScreen { align: center middle; }
    #plugin-settings-box {
        width: 68;
        height: 24;
        border: round $accent;
        background: $surface;
        padding: 0 1;
    }
    #plugin-settings-box Checkbox { width: 1fr; }
    .plugin-settings-help { height: 2; color: $text-muted; padding: 0 1; }
    #plugin-settings-output { height: 1fr; padding: 0 1; }
    #plugin-settings-actions { height: 3; align-horizontal: right; }
    """

    BINDINGS = [
        Binding("q,escape", "quit", "Quit", show=True),
        Binding("f2", "toggle_domain", "Domain ⇄", show=True),
    ]

    def __init__(
        self, initial_domain: str = "dom-ai", initial_tab: str | None = None
    ) -> None:
        super().__init__()
        self._initial_domain = initial_domain
        self._initial_tab = initial_tab

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Container():
            # Домены переключаются F2 (norton-стиль), а не вкладкой — чтобы не было
            # табов-над-табами. Виден только один ряд вкладок (Claude); Files/Команды —
            # отдельные вьюхи без вкладок. ContentSwitcher показывает домен по id.
            yield Static(self._domain_bar_text(self._initial_domain), id="domain-bar")
            with ContentSwitcher(initial=self._initial_domain, id="domains"):
                with TabbedContent(
                    id="dom-ai", initial=self._initial_tab or "tab-agents"
                ):
                    yield AgentsPane("Agents", id="tab-agents")
                    yield SkillsPane("Skills", id="tab-skills")
                    yield PluginsPane("Plugins", id="tab-plugins")
                    yield McpPane("MCP", id="tab-mcp")
                    yield StatusPane("Status", id="tab-status")
                yield FilesPane(id="dom-files")
                yield CommandsPane(id="dom-commands")
        yield Footer()

    def on_mount(self) -> None:
        # Открылись сразу на домене-вьюхе (Files/Команды) — сфокусировать её таблицу.
        tbl = {"dom-files": "#files-table", "dom-commands": "#commands-table"}.get(
            self._initial_domain
        )
        if tbl:
            self.call_after_refresh(lambda: self._focus_table(tbl))

    def _focus_table(self, selector: str) -> None:
        try:
            self.query_one(selector, DataTable).focus()
        except Exception:
            pass

    @staticmethod
    def _domain_bar_text(current: str) -> str:
        """Плашка доменов: активный — инверсией, прочие — тускло. Биндинг F2 виден в футере."""
        return "".join(
            f"[b reverse] {label} [/]" if dom == current else f"[dim] {label} [/]"
            for dom, label in _DOMAINS
        )

    def action_toggle_domain(self) -> None:
        if any(isinstance(screen, TaskTableScreen) for screen in self.screen_stack):
            return
        cs = self.query_one("#domains", ContentSwitcher)
        ids = [dom for dom, _ in _DOMAINS]
        cs.current = ids[(ids.index(cs.current) + 1) % len(ids)]
        self.query_one("#domain-bar", Static).update(self._domain_bar_text(cs.current))
        # У доменов-вьюх (Files/Команды) — одна таблица; сразу под курсор.
        tbl = {"dom-files": "#files-table", "dom-commands": "#commands-table"}.get(
            cs.current
        )
        if tbl:
            try:
                self.query_one(tbl, DataTable).focus()
            except Exception:
                pass


def _clear_if_no_altscreen() -> None:
    """На терминалах без alternate screen (Linux-консоль tty) textual не восстанавливает
    экран при выходе — кадр TUI остаётся. Чистим вручную. На терминалах с alt-screen
    (iTerm/xterm/tmux) восстановление уже сработало — не вмешиваемся (по terminfo rmcup)."""
    if not sys.stdout.isatty():
        return
    try:
        curses.setupterm()
        has_altscreen = bool(curses.tigetstr("rmcup"))
    except Exception:
        has_altscreen = True  # не смогли определить — не трогаем
    if not has_altscreen:
        sys.stdout.write("\x1b[2J\x1b[H")  # очистить экран + курсор в начало
        sys.stdout.flush()


def run_manage(target: str | None = None) -> int:
    """Запустить TUI. target — дружественное имя раздела (см. M_TARGETS): открыть
    сразу на нём. None — обычный старт (домен Claude)."""
    if target and target not in M_TARGETS:
        print(
            f"Неизвестный раздел: {target!r}. Доступны: {', '.join(M_TARGETS)}",
            file=sys.stderr,
        )
        return 1
    domain, tab = M_TARGETS.get(target or "", ("dom-ai", None))
    ManagerApp(domain, tab).run()
    _clear_if_no_altscreen()
    return 0
