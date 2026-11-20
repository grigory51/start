from __future__ import annotations

import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import config


class ConfigTests(unittest.TestCase):
    def test_repository_source_toggle_preserves_other_settings(self) -> None:
        text = (Path(__file__).resolve().parents[1] / "config.toml").read_text()
        expected = tomllib.loads(text)
        source = "contrib/awesome-gamedev-agent-skills/skills/unity"
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            cfg.write_text(text)
            with patch.object(config, "CONFIG", cfg):
                config.set_source_enabled(source, False)
                for entry in expected["ai"]["skills"]:
                    if entry["path"] == source:
                        entry["enabled"] = []
                        break
                else:
                    self.fail(f"Source {source} missing from repository config")
                self.assertEqual(tomllib.loads(cfg.read_text()), expected)
                config.set_source_enabled(source, True)
                entry["enabled"] = ["*"]
                self.assertEqual(tomllib.loads(cfg.read_text()), expected)

    def test_source_registration_keeps_config_editable_across_domains(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            cfg.write_text(
                '# catalog\n[[ai.plugins]]\npath = "first"\nenabled = true\n'
                '[[files.dotfiles]]\nsource = "vimrc"\ntarget = "~/.vimrc"\n'
                '# tasks\n[[commands.tasks]]\nname = "demo"\n'
                '[commands.tasks.run]\ndarwin = "echo demo"\n'
            )
            original = tomllib.loads(cfg.read_text())
            with patch.object(config, "CONFIG", cfg):
                for name in ("second", "third"):
                    self.assertTrue(config.add_source(name, section="plugins"))
                self.assertTrue(config.add_source('skills/"quoted"', exclude=["hidden"]))
                config.set_source_enabled('skills/"quoted"', False)
                config.set_plugin_enabled("third", False)
                self.assertFalse(config.add_source("second", section="plugins"))
            result = tomllib.loads(cfg.read_text())
            self.assertEqual(result["files"], original["files"])
            self.assertEqual(result["commands"], original["commands"])
            self.assertEqual(result["ai"]["skills"], [
                {"path": 'skills/"quoted"', "enabled": [], "exclude": ["hidden"]},
            ])
            self.assertEqual(result["ai"]["plugins"], [
                {"path": "first", "enabled": True},
                {"path": "second", "enabled": True},
                {"path": "third", "enabled": False},
            ])
            self.assertIn("# catalog", cfg.read_text())
            self.assertIn("# tasks", cfg.read_text())

    def test_plugin_exclusions_are_shared(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            manifest_dir = root / "plugin" / ".claude-plugin"
            manifest_dir.mkdir(parents=True)
            (manifest_dir / "plugin.json").write_text('{"name":"demo"}')
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.plugins]]\npath = "plugin"\nenabled = true\n'
                'exclude_skills = ["hidden"]\n'
            )
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", root / "local.toml"),
            ):
                plugins, warnings = config._discover_plugins()
            self.assertEqual(warnings, [])
            self.assertEqual(plugins[0].exclude_skills, ("hidden",))
            self.assertEqual(plugins[0].platforms, ("claude", "codex"))

    def test_source_registration_uses_current_enabled_formats(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            with patch.object(config, "CONFIG", cfg):
                self.assertTrue(
                    config.add_source("skills", exclude=["hidden"])
                )
                self.assertTrue(config.add_source("agents", section="agents"))
                self.assertTrue(config.add_source("plugin", section="plugins"))
                self.assertFalse(config.add_source("plugin", section="plugins"))

            ai = tomllib.loads(cfg.read_text())["ai"]
            self.assertEqual(ai["skills"][0]["enabled"], ["*"])
            self.assertEqual(ai["skills"][0]["exclude"], ["hidden"])
            self.assertEqual(ai["agents"][0]["enabled"], ["*"])
            self.assertTrue(ai["plugins"][0]["enabled"])
            self.assertEqual(config._enabled_spec({"enabled": True}), [])
            self.assertTrue(config._bool_enabled({"enabled": []}))

    def test_ai_catalog_defaults_to_both_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill = root / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Demo\n---\n\nDo it.\n"
            )
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.skills]]\npath = "skills"\nenabled = ["*"]\n'
            )
            local = root / "config.local.toml"
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                result = config.load()
            self.assertEqual(result.skills[0].platforms, ("claude", "codex"))

    def test_skill_toggle_global_and_local_preserve_comments(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            for name in ("first", "second"):
                skill = root / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text("---\nname: demo\n---\n")
            cfg = root / "config.toml"
            cfg.write_text(
                "# managed source\n[[ai.skills]]\n"
                'path = "skills"\n# enabled skills\nenabled = ["*"]\n'
            )
            local = root / "config.local.toml"
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                config.set_skill_enabled("skills", "first", False)
                config.set_skill_enabled_local("skills", "first", True)
                config.set_skill_enabled_local("skills", "second", False)

            self.assertIn("# managed source", cfg.read_text())
            self.assertIn("# enabled skills", cfg.read_text())
            self.assertEqual(
                tomllib.loads(cfg.read_text())["ai"]["skills"][0]["enabled"],
                ["second"],
            )
            self.assertEqual(
                tomllib.loads(local.read_text())["local"]["ai"]["skills"]["skills"],
                ["first"],
            )

    def test_codex_flags_keep_only_booleans(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            cfg.write_text(
                "[ai.platforms.codex.features]\napps = true\nignored = \"yes\"\n"
            )
            with patch.object(config, "CONFIG", cfg):
                flags = config.load_codex_flags("features")
            self.assertEqual(flags, {"apps": True})

    def test_platform_only_is_explicit(self) -> None:
        warnings: list[str] = []
        self.assertEqual(
            config._platforms({"platforms": ["claude"]}, "demo", warnings),
            ("claude",),
        )
        self.assertEqual(warnings, [])

    def test_legacy_claude_catalog_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            cfg = root / "config.toml"
            cfg.write_text('[[claude.skills]]\npath = "skills"\n')
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", root / "config.local.toml"),
            ):
                result = config.load()
            self.assertTrue(any("устаревшая секция" in item for item in result.warnings))
            self.assertEqual(result.skills, [])

    def test_hooks_have_platform_specific_events(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.hooks]]\npath = "ai/hooks/notify.sh"\n'
                'events = { claude = ["Stop", "Notification"], '
                'codex = ["Stop"] }\n'
            )
            with (
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", root / "config.local.toml"),
            ):
                claude, claude_warnings = config.load_hooks("claude")
                codex, codex_warnings = config.load_hooks("codex")
            self.assertEqual(claude[0]["events"], ["Stop", "Notification"])
            self.assertEqual(codex[0]["events"], ["Stop"])
            self.assertEqual(claude_warnings + codex_warnings, [])

    def test_local_mcp_extends_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.mcp]]\nname = "global"\nenabled = true\n'
                '[ai.mcp.server]\ncommand = "global"\n'
            )
            local = root / "config.local.toml"
            local.write_text(
                '[[ai.mcp]]\nname = "monium_mcp"\nenabled = true\n'
                '[ai.mcp.server]\ncommand = "ya"\n'
                '[[ai.mcp]]\nname = "yandex_messenger"\nenabled = true\n'
                '[ai.mcp.server]\nurl = "https://example.test/sse"\n'
                'headers = { Authorization = "OAuth token" }\n'
                '[local.ai.mcp]\nmonium_mcp = false\n'
            )
            with (
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                servers, warnings = config.load_mcp()

            by_name = {server.name: server for server in servers}
            self.assertEqual(set(by_name), {"global", "monium_mcp", "yandex_messenger"})
            self.assertFalse(by_name["monium_mcp"].enabled)
            self.assertTrue(by_name["monium_mcp"].local_only)
            self.assertFalse(by_name["monium_mcp"].enabled_local)
            self.assertEqual(
                by_name["yandex_messenger"].server["headers"]["Authorization"],
                "OAuth token",
            )
            self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
