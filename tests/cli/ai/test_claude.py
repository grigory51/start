from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cli import config, install
from cli.ai import claude


class ClaudePluginSkillTests(unittest.TestCase):
    def test_codex_plugin_skills_follow_shared_enable_state(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            source = root / "repo" / "plugin"
            manifest = source / ".codex-plugin" / "plugin.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"skills":"./skills/"}')
            for name in ("game", "ios"):
                skill = source / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: Demo\n---\n\nDemo\n"
                )
            plugin = config.Plugin(
                path=source,
                source="plugin",
                marketplace="personal",
                plugin="plugin",
                enabled=True,
                platforms=("codex",),
                platform_paths={"codex": source},
            )
            destination = root / "claude"
            with (
                patch.object(claude, "CLAUDE_DIR", destination),
                patch.object(install, "REPO_DIR", root / "repo"),
                patch.object(
                    config,
                    "load",
                    return_value=SimpleNamespace(
                        enabled_skills=[],
                        warnings=[],
                    ),
                ),
                patch.object(config, "load_plugins", return_value=[plugin]),
            ):
                ctx = install.Ctx(dry_run=False, force=False)
                claude.install_skills(ctx)
                self.assertEqual(ctx.errors, 0)
                for name in ("game", "ios"):
                    installed = destination / "skills" / name / "SKILL.md"
                    self.assertEqual(
                        installed.resolve(),
                        source / "skills" / name / "SKILL.md",
                    )
                plugin.exclude_skills = ("ios",)
                claude.install_skills(ctx)
                self.assertFalse((destination / "skills" / "ios").exists())
                self.assertTrue(
                    (destination / "skills" / "game" / "SKILL.md").is_file()
                )
                plugin.exclude_skills = ()
                claude.install_skills(ctx)
                self.assertTrue((destination / "skills" / "ios" / "SKILL.md").is_file())
                plugin.enabled = False
                claude.install_skills(ctx)
                self.assertEqual(ctx.errors, 0)
                self.assertEqual(list((destination / "skills").iterdir()), [])
                self.assertTrue((source / "skills" / "ios" / "SKILL.md").is_file())


class ClaudeMcpTests(unittest.TestCase):
    def test_claude_mcp_only_includes_servers_enabled_for_claude(self) -> None:
        shared = config.McpServer("shared", True, {"command": "shared"})
        kimi = config.McpServer(
            "personal", True, {"command": "personal"}, platforms=("kimi",)
        )
        with patch.object(config, "load_mcp", return_value=([shared, kimi], [])):
            self.assertEqual(
                claude.build_mcp_fragment(),
                {"shared": {"command": "shared", "type": "stdio"}},
            )

    def test_merge_dry_run_preserves_document_and_does_not_create_backup(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / ".claude.json"
            original = '{"mcpServers":{"old":{"command":"old"}},"projects":{}}\n'
            path.write_text(original)
            server = config.McpServer("new", True, {"command": "new"})
            with (
                patch.object(claude, "CLAUDE_JSON", path),
                patch.object(config, "load_mcp", return_value=([server], [])),
            ):
                self.assertEqual(claude.merge_mcp(["old"], dry_run=True), (0, ["new"]))
            self.assertEqual(path.read_text(), original)
            self.assertFalse(path.with_suffix(".json.bak").exists())

    def test_invalid_json_preserves_content_and_previous_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / ".claude.json"
            path.write_text("{invalid")
            with (
                patch.object(claude, "CLAUDE_JSON", path),
                patch.object(config, "load_mcp", return_value=([], [])),
            ):
                self.assertEqual(claude.merge_mcp(["old"]), (1, ["old"]))
                claude.remove_mcp(["old"])
            self.assertEqual(path.read_text(), "{invalid")
            self.assertFalse(path.with_suffix(".json.bak").exists())
