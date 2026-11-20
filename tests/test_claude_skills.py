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
                path=source, source="plugin", marketplace="personal",
                plugin="plugin", enabled=True, platforms=("codex",),
                platform_paths={"codex": source},
            )
            destination = root / "claude"
            with (
                patch.object(claude, "CLAUDE_DIR", destination),
                patch.object(install, "REPO_DIR", root / "repo"),
                patch.object(config, "load", return_value=SimpleNamespace(
                    enabled_skills=[], warnings=[],
                )),
                patch.object(config, "load_plugins", return_value=[plugin]),
            ):
                ctx = install.Ctx(dry_run=False, force=False)
                claude.install_skills(ctx)
                self.assertEqual(ctx.errors, 0)
                for name in ("game", "ios"):
                    installed = destination / "skills" / name / "SKILL.md"
                    self.assertEqual(
                        installed.resolve(), source / "skills" / name / "SKILL.md",
                    )
                plugin.exclude_skills = ("ios",)
                claude.install_skills(ctx)
                self.assertFalse((destination / "skills" / "ios").exists())
                self.assertTrue((destination / "skills" / "game" / "SKILL.md").is_file())
                plugin.exclude_skills = ()
                claude.install_skills(ctx)
                self.assertTrue((destination / "skills" / "ios" / "SKILL.md").is_file())
                plugin.enabled = False
                claude.install_skills(ctx)
                self.assertEqual(ctx.errors, 0)
                self.assertEqual(list((destination / "skills").iterdir()), [])
                self.assertTrue((source / "skills" / "ios" / "SKILL.md").is_file())
