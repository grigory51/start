from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frontmatter

from cli import config
from cli.adapters import kimi
from cli.adapters.common import AdapterError


class KimiAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.plugin_root = self.root / "source"
        self.plugin_root.mkdir()

    def source_file(self, path: str, text: str) -> Path:
        result = self.plugin_root / path
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(text)
        return result

    def plugin(self, platform: str, **overrides) -> config.Plugin:
        return config.Plugin(
            path=self.plugin_root,
            source="source",
            marketplace="personal",
            plugin="demo",
            enabled=True,
            platform_paths={platform: self.plugin_root},
            **overrides,
        )

    def test_loose_skill_keeps_its_resources_and_invocation_settings(self) -> None:
        skill = self.source_file(
            "taste/SKILL.md",
            (
                "---\nname: taste\ndescription: >-\n  One:\n  two.\n"
                "disable-model-invocation: true\narguments: [target]\n---\n"
                "Read ${CLAUDE_SKILL_DIR}/guide.md\n"
            ),
        )
        self.source_file("taste/guide.md", "reference")
        model = config.Skill("taste", skill.parent, "source", True)
        with patch.object(kimi, "data_dir", return_value=self.root / "data"):
            dry = kimi.kimi_skill(model, dry_run=True)
            self.assertFalse(dry.exists())
            directory = kimi.kimi_skill(model)
        post = frontmatter.load(directory / "SKILL.md")
        self.assertEqual(post["description"], "One: two.")
        self.assertIs(post["disableModelInvocation"], True)
        self.assertEqual(post["arguments"], ["target"])
        self.assertIn("${KIMI_SKILL_DIR}/guide.md", post.content)
        self.assertEqual((directory / "guide.md").read_text(), "reference")

    def test_agent_preserves_tool_and_delegation_restrictions(self) -> None:
        agent = self.source_file(
            "team.md",
            (
                "---\nname: team\ndescription: Delegate\ntools: Read, WebFetch, Agent(cad, pcb)\n"
                "skills: [text-to-cad:cad]\n---\nInstructions"
            ),
        )
        post = frontmatter.loads(kimi.render_kimi_agent(agent))
        self.assertEqual(post["tools"], ["Read", "FetchURL", "Agent", "Skill"])
        self.assertEqual(post["subagents"], ["cad", "pcb"])
        self.assertIn("text-to-cad:cad", post.content)
        self.assertIn("${base_prompt}", post.content)
        toml = self.source_file(
            "review.toml",
            (
                'name = "review"\ndescription = "Review"\ndeveloper_instructions = "Check code"\nsandbox_mode = "read-only"\n'
            ),
        )
        readonly = frontmatter.loads(kimi.render_kimi_agent(toml))["tools"]
        self.assertIn("Read", readonly)
        self.assertFalse(set(readonly).intersection(("Write", "Edit", "Bash", "Agent")))

    def test_plugin_packages_selected_components_and_hooks(self) -> None:
        self.source_file(
            ".claude-plugin/plugin.json",
            json.dumps(
                {"name": "demo", "skills": "./recipes/", "mcpServers": "./servers.json"}
            ),
        )
        for name in ("use", "old"):
            self.source_file(
                f"recipes/{name}/SKILL.md",
                f"---\nname: {name}\ndescription: Demo\n---\nRead references.\n",
            )
            self.source_file(f"commands/{name}.md", "# Instructions\n")
        self.source_file("recipes/use/data/demo.txt", "one")
        self.source_file(
            "agents/review.toml",
            'name="review"\ndescription="Review"\ndeveloper_instructions="Check"\n',
        )
        self.source_file(
            "servers.json",
            '{"mcpServers":{"cad":{"command":"uvx","args":["cad-mcp"]}}}',
        )
        self.source_file(
            "hooks/hooks.json",
            json.dumps(
                {
                    "hooks": {
                        "PostToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": 'cd "$CLAUDE_PROJECT_DIR" && pwd',
                                        "timeout": 12,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
        )
        plugin = self.plugin("claude", exclude_skills=("old",))
        bundle = self.root / "output" / "demo"
        kimi.kimi_plugin(plugin, destination=bundle, dry_run=True)
        self.assertFalse(bundle.exists())
        kimi.kimi_plugin(plugin, destination=bundle)
        manifest = json.loads((bundle / "kimi.plugin.json").read_text())
        self.assertEqual(manifest["skills"], ["./recipes/use"])
        self.assertEqual(manifest["commands"], ["./commands/use.md"])
        self.assertEqual(manifest["agents"], ["./.start/agents"])
        self.assertTrue((bundle / ".start/agents/agents/review.md").is_file())
        self.assertEqual(manifest["mcpServers"]["cad"]["args"], ["cad-mcp"])
        self.assertEqual(manifest["hooks"][0]["event"], "PostToolUse")
        self.assertNotIn("matcher", manifest["hooks"][0])
        self.assertTrue((bundle / ".start/hook.py").is_file())
        hook = subprocess.run(
            manifest["hooks"][0]["command"],
            shell=True,
            cwd=bundle,
            input=json.dumps({"cwd": str(self.root), "tool_name": "Edit"}),
            env={
                **os.environ,
                "KIMI_CODE_HOME": str(self.root),
                "KIMI_PLUGIN_ROOT": str(bundle),
            },
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(Path(hook.stdout.strip()).resolve(), self.root)
        self.assertEqual((bundle / "recipes/use/data/demo.txt").read_text(), "one")
        self.assertFalse((bundle / "commands/old.md").exists())
        self.assertFalse((bundle / "recipes/old").exists())
        self.assertTrue((self.plugin_root / "commands/old.md").exists())
        self.assertTrue((self.plugin_root / "recipes/old/SKILL.md").exists())
        with patch.object(
            kimi.shutil, "copytree", side_effect=AssertionError("повторное копирование")
        ):
            kimi.kimi_plugin(plugin, destination=bundle)
        self.source_file("recipes/use/data/demo.txt", "two")
        kimi.kimi_plugin(plugin, destination=bundle)
        self.assertEqual((bundle / "recipes/use/data/demo.txt").read_text(), "two")
        (bundle / "recipes/use/data/demo.txt").unlink()
        kimi.kimi_plugin(plugin, destination=bundle)
        self.assertEqual((bundle / "recipes/use/data/demo.txt").read_text(), "two")

    def test_bad_manifest_path_preserves_previous_bundle(self) -> None:
        manifest = self.source_file(
            ".kimi-plugin/plugin.json",
            '{"name":"demo","systemPrompt":"Project policy"}',
        )
        bundle = self.root / "target"
        plugin = self.plugin("kimi")
        kimi.kimi_plugin(plugin, destination=bundle)
        previous = (bundle / "kimi.plugin.json").read_text()
        self.assertEqual(json.loads(previous)["systemPrompt"], "Project policy")
        manifest.write_text('{"name":"demo","commands":"../private"}')
        with self.assertRaises(AdapterError):
            kimi.kimi_plugin(plugin, destination=bundle)
        self.assertEqual((bundle / "kimi.plugin.json").read_text(), previous)

    def test_agent_refs_follow_registered_skill_names_and_scope(self) -> None:
        loose = self.source_file(
            "taste-skill/SKILL.md",
            "---\nname: design-taste-frontend\ndescription: Design\n---\nUI",
        )
        self.source_file(".claude-plugin/plugin.json", '{"name":"demo"}')
        self.source_file(
            "skills/debug/SKILL.md",
            "---\nname: debug-ui\ndescription: Debug\n---\nLook",
        )
        agent = self.source_file(
            "designer.md",
            "---\nname: designer\ndescription: UI\nskills: [design-taste-frontend, debug]\n---\nPolish",
        )
        skills = [config.Skill("design-taste-frontend", loose.parent, "skills", True)]
        plugin = self.plugin("claude")
        names = kimi.skill_aliases(skills, [plugin])
        self.assertIn(
            "design-taste-frontend, demo:debug-ui",
            kimi.render_kimi_agent(agent, skill_names=names),
        )
        flattened = kimi.skill_aliases(
            skills, [plugin], project_plugins={plugin.source}
        )
        self.assertEqual(flattened["demo:debug-ui"], "demo-debug")
