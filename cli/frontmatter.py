"""Чтение YAML frontmatter из Markdown-файлов каталога."""

from __future__ import annotations

import json
from pathlib import Path

from frontmatter.default_handlers import YAMLHandler
from yaml.scanner import ScannerError

try:
    from yaml import CBaseLoader as BaseLoader
except ImportError:
    from yaml import BaseLoader


_YAML = YAMLHandler()


def read_frontmatter(source: Path) -> tuple[dict[str, object], str]:
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    if not _YAML.detect(text):
        return {}, text
    try:
        header, body = _YAML.split(text)
    except (
        ValueError
    ):  # Начальный разделитель без закрывающего остаётся частью Markdown.
        return {}, text

    # Поля каталога текстовые: например, имя «on» не должно превращаться в bool.
    try:
        metadata = _YAML.load(header, Loader=BaseLoader)
    except ScannerError as error:
        # У старых источников встречается description с незакавыченным «: ».
        mark = error.problem_mark
        if mark is None or header[mark.index : mark.index + 1] != ":":
            raise
        lines = header.split("\n")
        key, _, value = lines[mark.line].partition(":")
        value = value.strip()
        if (
            key != "description"
            or mark.column <= len(key)
            or value.startswith(('"', "'", "[", "{", "|", ">"))
        ):
            raise
        lines[mark.line] = "description: " + json.dumps(value, ensure_ascii=False)
        metadata = _YAML.load("\n".join(lines), Loader=BaseLoader)
    return metadata if isinstance(metadata, dict) else {}, body.lstrip("\n")
