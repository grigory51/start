from __future__ import annotations

import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import adapters, config


class AdapterTests(unittest.TestCase):
    def test_plugin_exclusions_apply_to_both_platforms_and_preserve_sources(
        self,
    ) -> None:
        for layout in ("root", "nested", "inline"):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as raw:
                root = Path(raw).resolve()
                source = root / "source"
                native = source / "nested" if layout == "nested" else source
                skill_root = native / "bundle" if layout == "inline" else native
                skill_paths = []
                for name in ("keep", "hidden"):
                    skill = skill_root / "skills" / name
                    skill.mkdir(parents=True)
                    (skill / "SKILL.md").write_text(
                        f"---\nname: {name}\ndescription: Demo\n---\n\nDemo\n"
                    )
                    skill_paths.append(str(skill.relative_to(native)))
                (native / "commands").mkdir()
                (native / "commands" / "hidden.md").write_text("Hidden command\n")
                (native / ".mcp.json").write_text('{"mcpServers":{}}')
                manifest = {
                    "name": "demo",
                    "description": "Demo",
                    "skills": skill_paths,
                }
                for platform in ("claude", "codex"):
                    directory = native / f".{platform}-plugin"
                    directory.mkdir()
                    (directory / "plugin.json").write_text(json.dumps(manifest))
                marketplace_dir = source / ".claude-plugin"
                marketplace_dir.mkdir(exist_ok=True)
                entry = {
                    "name": "demo",
                    "source": "./nested" if layout == "nested" else "./",
                }
                if layout == "inline":
                    entry.update(
                        source="./bundle", skills=["./skills/keep", "./skills/hidden"]
                    )
                (marketplace_dir / "marketplace.json").write_text(
                    json.dumps(
                        {
                            "name": "demo-marketplace",
                            "plugins": [entry],
                        }
                    )
                )
                plugin = config.Plugin(
                    path=source,
                    source="source",
                    marketplace="demo-marketplace",
                    plugin="demo",
                    enabled=True,
                    exclude_skills=("hidden",),
                    platform_paths={"claude": native, "codex": native},
                )
                for platform, adapter in (
                    ("claude", adapters.claude_plugin),
                    ("codex", adapters.codex_plugin),
                ):
                    destination = root / platform / "demo"
                    generated = adapter(plugin, destination=destination)
                    bundled = (
                        generated / native.relative_to(source)
                        if platform == "claude"
                        else generated
                    )
                    self.assertEqual(
                        {
                            path.name
                            for path in adapters._skill_roots(bundled, platform)
                        },
                        {"keep"},
                    )
                    metadata = json.loads(
                        (bundled / f".{platform}-plugin" / "plugin.json").read_text()
                    )
                    self.assertEqual(len(metadata["skills"]), 1)
                    self.assertFalse(
                        (
                            bundled
                            / skill_root.relative_to(native)
                            / "skills"
                            / "hidden"
                        ).exists()
                    )
                    self.assertFalse((bundled / "commands" / "hidden.md").exists())
                    self.assertTrue((bundled / ".mcp.json").is_file())
                    if platform == "claude" and layout == "inline":
                        marketplace = json.loads(
                            (
                                generated / ".claude-plugin" / "marketplace.json"
                            ).read_text()
                        )
                        self.assertEqual(
                            marketplace["plugins"][0]["skills"], ["./skills/keep"]
                        )
                self.assertTrue(
                    (skill_root / "skills" / "hidden" / "SKILL.md").is_file()
                )
                self.assertTrue((native / "commands" / "hidden.md").is_file())
                plugin.exclude_skills = ()
                self.assertEqual(adapters.claude_plugin(plugin), source)
                generated = adapters.codex_plugin(
                    plugin, destination=root / "codex" / "demo"
                )
                self.assertEqual(
                    {path.name for path in adapters._skill_roots(generated, "codex")},
                    {"keep", "hidden"},
                )

    def test_agent_materialization_for_both_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "reviewer.md"
            original = (
                "---\nname: reviewer\ndescription: Reviews code\n---\n\nReview only.\n"
            )
            source.write_text(original)
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                codex_path = adapters.codex_agent(
                    config.Agent(name="reviewer", path=source)
                )
                self.assertEqual(
                    codex_path,
                    root / "data/start/generated/codex/agents/reviewer.toml",
                )
                self.assertEqual(
                    tomllib.loads(codex_path.read_text())["developer_instructions"],
                    "Review only.",
                )
                claude_path = adapters.claude_agent(
                    config.Agent(name="reviewer", path=codex_path)
                )
                self.assertEqual(
                    claude_path,
                    root / "data/start/generated/claude/agents/reviewer.md",
                )
                self.assertIn("model: inherit", claude_path.read_text())
                self.assertIn("Review only.", claude_path.read_text())
                for platform, native_path in (
                    ("codex", codex_path),
                    ("claude", claude_path),
                ):
                    copy = adapters.materialize_agent(native_path, platform, "copy")
                    self.assertEqual(copy.name, "copy" + native_path.suffix)
                    self.assertEqual(copy.read_text(), native_path.read_text())
                self.assertEqual(
                    adapters.codex_agent(config.Agent(name="native", path=codex_path)),
                    codex_path,
                )
                self.assertEqual(
                    adapters.claude_agent(config.Agent(name="native", path=source)),
                    source,
                )
            self.assertEqual(source.read_text(), original)
