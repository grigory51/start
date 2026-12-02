from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import config, settings
from cli.ai import claude


class SettingsMcpTests(unittest.TestCase):
    def test_merge_and_remove_preserve_foreign_mcp_and_project_state(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            user_config = root / ".claude.json"
            sidecar = root / "managed.json"
            original = {
                "mcpServers": {
                    "foreign": {"command": "foreign"},
                    "old": {"command": "old"},
                },
                "projects": {
                    "/work": {"mcpServers": {"project": {"command": "project"}}}
                },
                "oauthAccount": {"accountUuid": "preserved"},
            }
            user_config.write_text(json.dumps(original))
            sidecar.write_text(json.dumps({"claudeJsonMcpServers": ["old"]}))
            server = config.McpServer("new", True, {"url": "https://example.test/mcp"})
            with (
                patch.object(settings, "SETTINGS", root / "settings.json"),
                patch.object(settings, "SIDECAR", sidecar),
                patch.object(
                    settings,
                    "build_fragment",
                    return_value={
                        "enabledPlugins": {},
                        "extraKnownMarketplaces": {},
                        "env": {},
                        "hooks": {},
                    },
                ),
                patch.object(claude, "CLAUDE_JSON", user_config),
                patch.object(config, "load_mcp", return_value=([server], [])),
            ):
                self.assertEqual(settings.merge_into_settings([]), 0)
                merged = json.loads(user_config.read_text())
                self.assertEqual(
                    merged["mcpServers"],
                    {
                        "foreign": {"command": "foreign"},
                        "new": {"url": "https://example.test/mcp", "type": "http"},
                    },
                )
                self.assertEqual(merged["projects"], original["projects"])
                self.assertEqual(merged["oauthAccount"], original["oauthAccount"])
                self.assertEqual(
                    json.loads(user_config.with_suffix(".json.bak").read_text()),
                    original,
                )
                self.assertEqual(
                    json.loads(sidecar.read_text())["claudeJsonMcpServers"], ["new"]
                )
                self.assertEqual(settings.remove_managed(), 0)
                self.assertEqual(
                    json.loads(user_config.read_text()),
                    {
                        **original,
                        "mcpServers": {"foreign": {"command": "foreign"}},
                    },
                )


class SettingsHookTests(unittest.TestCase):
    def test_claude_commands_identify_platform_and_event(self) -> None:
        entries = [
            {
                "path": "ai/hooks/notify.sh",
                "events": ["Stop", "Notification"],
            }
        ]
        with (
            tempfile.TemporaryDirectory() as raw,
            patch.object(settings, "CLAUDE_DIR", Path(raw) / ".claude"),
            patch.object(config, "load_hooks", return_value=(entries, [])),
        ):
            hooks = settings._build_hooks_fragment()
        self.assertIn("START_AI_PLATFORM=claude START_AI_EVENT=Stop", str(hooks))
        self.assertIn(
            "START_AI_PLATFORM=claude START_AI_EVENT=Notification", str(hooks)
        )
