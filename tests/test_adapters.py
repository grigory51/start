from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tomllib

from cli import adapters, config
from cli.adapters import common
from cli.frontmatter import read_frontmatter


class AdapterTests(unittest.TestCase):
    def test_plugin_exclusions_apply_to_both_platforms_and_preserve_sources(self) -> None:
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
                manifest = {"name": "demo", "description": "Demo", "skills": skill_paths}
                for platform in ("claude", "codex"):
                    directory = native / f".{platform}-plugin"
                    directory.mkdir()
                    (directory / "plugin.json").write_text(json.dumps(manifest))
                marketplace_dir = source / ".claude-plugin"
                marketplace_dir.mkdir(exist_ok=True)
                entry = {
                    "name": "demo", "source": "./nested" if layout == "nested" else "./",
                }
                if layout == "inline":
                    entry.update(source="./bundle", skills=["./skills/keep", "./skills/hidden"])
                (marketplace_dir / "marketplace.json").write_text(json.dumps({
                    "name": "demo-marketplace", "plugins": [entry],
                }))
                plugin = config.Plugin(
                    path=source, source="source", marketplace="demo-marketplace",
                    plugin="demo", enabled=True, exclude_skills=("hidden",),
                    platform_paths={"claude": native, "codex": native},
                )
                for platform, adapter in (("claude", adapters.claude_plugin), ("codex", adapters.codex_plugin)):
                    destination = root / platform / "demo"
                    generated = adapter(plugin, destination=destination)
                    bundled = generated / native.relative_to(source) if platform == "claude" else generated
                    self.assertEqual(
                        {path.name for path in adapters._skill_roots(bundled, platform)}, {"keep"},
                    )
                    metadata = json.loads((bundled / f".{platform}-plugin" / "plugin.json").read_text())
                    self.assertEqual(len(metadata["skills"]), 1)
                    self.assertFalse((bundled / skill_root.relative_to(native) / "skills" / "hidden").exists())
                    self.assertFalse((bundled / "commands" / "hidden.md").exists())
                    self.assertTrue((bundled / ".mcp.json").is_file())
                    if platform == "claude" and layout == "inline":
                        marketplace = json.loads((generated / ".claude-plugin" / "marketplace.json").read_text())
                        self.assertEqual(marketplace["plugins"][0]["skills"], ["./skills/keep"])
                self.assertTrue((skill_root / "skills" / "hidden" / "SKILL.md").is_file())
                self.assertTrue((native / "commands" / "hidden.md").is_file())
                plugin.exclude_skills = ()
                self.assertEqual(adapters.claude_plugin(plugin), source)
                generated = adapters.codex_plugin(plugin, destination=root / "codex" / "demo")
                self.assertEqual(
                    {path.name for path in adapters._skill_roots(generated, "codex")}, {"keep", "hidden"},
                )

    def test_skill_frontmatter_is_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            skill = Path(raw) / "demo"
            skill.mkdir()
            source = skill / "SKILL.md"
            source.write_text(
                "---\n"
                "name: demo\n"
                "description: Has a colon: and remains valid\n"
                "argument-hint: ignored\n"
                "compatibility: claude\n"
                "---\n\n"
                "# Demo\n"
            )
            rendered = adapters.normalized_skill_text(source)
            self.assertIn('description: "Has a colon: and remains valid"', rendered)
            self.assertNotIn("argument-hint", rendered)
            self.assertNotIn("compatibility", rendered)

    def test_multiline_skill_description_in_catalog_and_codex(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "SKILL.md"
            for indicator, expected in ((">-", "Первая строка: детали.\nВторой абзац."),
                                        ("|", "Первая строка:\nдетали.\n\nВторой абзац.")):
                with self.subTest(indicator=indicator):
                    source.write_text(
                        f"---\nname: demo\ndescription: {indicator}\n"
                        "  Первая строка:\n  детали.\n\n  Второй абзац.\n"
                        "license: MIT\n---\n\n# Demo\n"
                    )
                    self.assertEqual(config._read_description(source), expected)
                    rendered = adapters.normalized_skill_text(source)
                    self.assertIn(f"description: {json.dumps(expected, ensure_ascii=False)}\n", rendered)
                    self.assertTrue(rendered.endswith("# Demo\n"))

    def test_yaml_collections_and_indented_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "SKILL.md"
            source.write_text(
                "---\nname: on\n"
                "description: 'A # or : in text' # comment\n"
                'metadata: {labels: ["UI, UX", CAD]}\n'
                "---\n\n    example()\n"
            )
            metadata, body = read_frontmatter(source)
            self.assertEqual(metadata["name"], "on")
            self.assertEqual(metadata["metadata"], {"labels": ["UI, UX", "CAD"]})
            self.assertEqual(config._read_description(source), "A # or : in text")
            self.assertEqual(body, "    example()\n")

    def test_malformed_yaml_reports_the_source(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "SKILL.md"
            for field in ('description: "unterminated', "other: invalid: value"):
                with self.subTest(field=field):
                    source.write_text(f"---\nname: demo\n{field}\n---\nBody\n")
                    self.assertEqual(config._read_description(source), "")
                    with self.assertRaises(adapters.AdapterError) as caught:
                        adapters.normalized_skill_text(source)
                    self.assertIn(str(source), str(caught.exception))

    def test_symlinked_skill_frontmatter_becomes_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            rules = root / "rules"
            rules.mkdir()
            (rules / "demo.md").write_text(
                "---\nname: demo\ndescription: Demo\n---\n\nDo it.\n"
            )
            skill = root / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").symlink_to("../../rules/demo.md")
            rendered = adapters.materialize_skill(
                skill,
                root / "generated" / "demo",
                allowed_root=root,
            )
            self.assertFalse((rendered / "SKILL.md").is_symlink())
            self.assertIn("description: \"Demo\"", (rendered / "SKILL.md").read_text())

    def test_codex_skill_links_contents_to_source(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill_root = root / "skills" / "demo"
            references = skill_root / "references"
            references.mkdir(parents=True)
            (skill_root / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Demo\nargument-hint: ignored\n---\n\nDo it.\n"
            )
            (references / "guide.md").write_text("Original\n")
            skill = config.Skill(
                name="demo",
                path=skill_root,
                source="skills",
                enabled=True,
            )

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                rendered = adapters.codex_skill(skill)

            self.assertFalse((rendered / "SKILL.md").is_symlink())
            self.assertNotIn("argument-hint", (rendered / "SKILL.md").read_text())
            self.assertTrue((rendered / "references").is_symlink())
            (rendered / "references" / "guide.md").write_text("Changed\n")
            self.assertEqual((references / "guide.md").read_text(), "Changed\n")

    def test_codex_skill_uses_compatible_source_directly(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill_root = root / "skills" / "demo"
            skill_root.mkdir(parents=True)
            source = skill_root / "SKILL.md"
            source.write_text('---\nname: demo\ndescription: "Demo"\n---\n\nOriginal\n')
            skill = config.Skill(
                name="demo",
                path=skill_root,
                source="skills",
                enabled=True,
            )

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                rendered = adapters.codex_skill(skill)

            self.assertEqual(rendered, skill_root)
            self.assertFalse((rendered / "SKILL.md").is_symlink())
            self.assertEqual((rendered / "SKILL.md").read_text(), source.read_text())

    def test_codex_skill_normalizes_invalid_plain_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill_root = root / "skills" / "demo"
            skill_root.mkdir(parents=True)
            (skill_root / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Has a colon: and remains valid\n---\n\nDo it.\n"
            )
            skill = config.Skill(
                name="demo",
                path=skill_root,
                source="skills",
                enabled=True,
            )

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                rendered = adapters.codex_skill(skill)

            self.assertFalse((rendered / "SKILL.md").is_symlink())
            self.assertIn(
                'description: "Has a colon: and remains valid"',
                (rendered / "SKILL.md").read_text(),
            )

    def test_markdown_agent_becomes_codex_toml(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "programmer.md"
            source.write_text(
                "---\n"
                "name: programmer\n"
                "description: Writes code\n"
                "tools: Read, Write, Edit\n"
                "model: sonnet\n"
                "codex_model: gpt-5.6-terra\n"
                "codex_reasoning_effort: medium\n"
                "skills:\n"
                "  - my-principles\n"
                "---\n\n"
                "Implement the task.\n"
            )
            rendered = tomllib.loads(adapters.render_codex_agent(source))
            self.assertEqual(rendered["name"], "programmer")
            self.assertEqual(rendered["sandbox_mode"], "workspace-write")
            self.assertIn("my-principles", rendered["developer_instructions"])
            self.assertEqual(rendered["model"], "gpt-5.6-terra")
            self.assertEqual(rendered["model_reasoning_effort"], "medium")

    def test_read_only_agent_stays_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "reviewer.md"
            source.write_text(
                "---\nname: reviewer\ndescription: Reviews code\n"
                "tools: Read, Grep, Bash\n---\n\nReview only.\n"
            )
            rendered = tomllib.loads(adapters.render_codex_agent(source))
            self.assertEqual(rendered["sandbox_mode"], "read-only")

    def test_agent_materialization_for_both_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "reviewer.md"
            original = "---\nname: reviewer\ndescription: Reviews code\n---\n\nReview only.\n"
            source.write_text(original)
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                codex_path = adapters.codex_agent(config.Agent(name="reviewer", path=source))
                self.assertEqual(
                    codex_path, root / "data/start/generated/codex/agents/reviewer.toml",
                )
                self.assertEqual(
                    tomllib.loads(codex_path.read_text())["developer_instructions"], "Review only.",
                )
                claude_path = adapters.claude_agent(config.Agent(name="reviewer", path=codex_path))
                self.assertEqual(
                    claude_path, root / "data/start/generated/claude/agents/reviewer.md",
                )
                self.assertIn("model: inherit", claude_path.read_text())
                self.assertIn("Review only.", claude_path.read_text())
                for platform, native_path in (("codex", codex_path), ("claude", claude_path)):
                    copy = adapters.materialize_agent(native_path, platform, "copy")
                    self.assertEqual(copy.name, "copy" + native_path.suffix)
                    self.assertEqual(copy.read_text(), native_path.read_text())
                self.assertEqual(
                    adapters.codex_agent(config.Agent(name="native", path=codex_path)), codex_path,
                )
                self.assertEqual(
                    adapters.claude_agent(config.Agent(name="native", path=source)), source,
                )
            self.assertEqual(source.read_text(), original)

    def test_agent_skill_warnings_accept_enabled_and_qualified_plugin_skills(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "agent.md"
            source.write_text(
                "---\nname: demo\ndescription: Demo\nskills:\n"
                "  - loose\n  - game-studio:game-ui\n---\n\nDo it.\n"
            )
            loose_root = root / "loose"
            loose_root.mkdir()
            (loose_root / "SKILL.md").write_text("# Loose\n")
            plugin_root = root / "game-studio"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                '{"skills":"./skills"}'
            )
            (plugin_root / "skills" / "game-ui").mkdir(parents=True)
            (plugin_root / "skills" / "game-ui" / "SKILL.md").write_text("# UI\n")
            agent = config.Agent(name="demo", path=source)
            skill = config.Skill(
                name="loose", path=loose_root, source="loose", enabled=True
            )
            plugin = config.Plugin(
                path=plugin_root,
                source="game-studio",
                marketplace="personal",
                plugin="game-studio",
                enabled=True,
                platforms=("codex",),
                platform_paths={"codex": plugin_root},
            )
            self.assertEqual(
                adapters.agent_skill_warnings(agent, "codex", [skill], [plugin]), []
            )

    def test_agent_skill_warnings_report_disabled_and_ambiguous_skills(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "agent.md"
            source.write_text(
                "---\nname: demo\ndescription: Demo\nskills:\n"
                "  - disabled\n  - duplicate\n  - missing\n---\n\nDo it.\n"
            )
            agent = config.Agent(name="demo", path=source)
            disabled = config.Skill(
                name="disabled", path=root, source="skills", enabled=False
            )
            duplicate = config.Skill(
                name="duplicate", path=root, source="skills", enabled=True
            )
            plugin_root = root / "plugin"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                '{"skills":"./skills"}'
            )
            (plugin_root / "skills" / "duplicate").mkdir(parents=True)
            (plugin_root / "skills" / "duplicate" / "SKILL.md").write_text("# Duplicate\n")
            plugin = config.Plugin(
                path=plugin_root,
                source="plugin",
                marketplace="personal",
                plugin="plugin",
                enabled=True,
                platforms=("codex",),
                platform_paths={"codex": plugin_root},
            )
            warnings = adapters.agent_skill_warnings(
                agent, "codex", [disabled, duplicate], [plugin]
            )
            self.assertEqual(
                warnings,
                [
                    "агент 'demo': навык 'disabled' для codex выключен",
                    "агент 'demo': навык 'duplicate' для codex неоднозначен: "
                    "duplicate, plugin@personal:duplicate",
                    "агент 'demo': навык 'missing' для codex не найден",
                ],
            )

    def test_agent_skill_warnings_use_local_skill_override(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill_root = root / "skills" / "demo"
            skill_root.mkdir(parents=True)
            (skill_root / "SKILL.md").write_text("# Demo\n")
            source = root / "agent.md"
            source.write_text(
                "---\nname: agent\ndescription: Agent\nskills:\n"
                "  - demo\n---\n\nDo it.\n"
            )
            cfg = root / "config.toml"
            cfg.write_text('[[ai.skills]]\npath = "skills"\nenabled = ["*"]\n')
            local = root / "config.local.toml"
            local.write_text('[local.ai.skills]\nskills = []\n')
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                skills = config.load().skills
            warnings = adapters.agent_skill_warnings(
                config.Agent(name="agent", path=source), "codex", skills, []
            )
            self.assertEqual(
                warnings, ["агент 'agent': навык 'demo' для codex выключен"]
            )

    def test_agent_skill_warnings_use_codex_skill_and_plugin_flags(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "agent.md"
            source.write_text(
                "---\nname: agent\ndescription: Agent\nskills:\n"
                "  - demo\n  - plugin:plugin-skill\n---\n\nDo it.\n"
            )
            skill_root = root / "demo"
            skill_root.mkdir()
            (skill_root / "SKILL.md").write_text("# Demo\n")
            plugin_root = root / "plugin"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                '{"skills":"./skills"}'
            )
            plugin_skill = plugin_root / "skills" / "plugin-skill"
            plugin_skill.mkdir(parents=True)
            (plugin_skill / "SKILL.md").write_text("# Plugin\n")
            plugin = config.Plugin(
                path=plugin_root,
                source="plugin",
                marketplace="personal",
                plugin="plugin",
                enabled=True,
                platforms=("codex",),
                platform_paths={"codex": plugin_root},
            )
            with patch.object(
                config,
                "load_codex_flags",
                side_effect=lambda section: (
                    {"demo": False} if section == "skills" else {"plugin@personal": False}
                ),
            ):
                warnings = adapters.agent_skill_warnings(
                    config.Agent(name="agent", path=source),
                    "codex",
                    [config.Skill(name="demo", path=skill_root, source="skills", enabled=True)],
                    [plugin],
                )
            self.assertEqual(
                warnings,
                [
                    "агент 'agent': навык 'demo' для codex выключен",
                    "агент 'agent': навык 'plugin:plugin-skill' для codex выключен",
                ],
            )

    def test_agent_skill_warnings_do_not_fail_on_unreadable_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "agent.md"
            source.write_text(
                "---\nname: agent\ndescription: Agent\nskills:\n"
                "  - plugin:demo\n---\n\nDo it.\n"
            )
            plugin = config.Plugin(
                path=Path(raw),
                source="plugin",
                marketplace="personal",
                plugin="plugin",
                enabled=True,
                platforms=("codex",),
                platform_paths={"codex": Path(raw)},
            )
            with patch.object(common, "_skill_roots", side_effect=OSError("gone")):
                warnings = adapters.agent_skill_warnings(
                    config.Agent(name="agent", path=source), "codex", [], [plugin]
                )
            self.assertEqual(
                warnings,
                [
                    "агент 'agent': не удалось прочитать навыки плагина "
                    "'plugin' для codex: gone",
                    "агент 'agent': навык 'plugin:demo' для codex не найден",
                ],
            )

    def test_agent_skill_warnings_keep_plugin_marketplaces_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "agent.md"
            source.write_text(
                "---\nname: agent\ndescription: Agent\nskills:\n"
                "  - plugin:demo\n  - plugin@first:demo\n---\n\nDo it.\n"
            )
            plugins = []
            for marketplace in ("first", "second"):
                plugin_root = root / marketplace
                (plugin_root / ".codex-plugin").mkdir(parents=True)
                (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                    '{"skills":"./skills"}'
                )
                skill = plugin_root / "skills" / "demo"
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text("# Demo\n")
                plugins.append(
                    config.Plugin(
                        path=plugin_root,
                        source=marketplace,
                        marketplace=marketplace,
                        plugin="plugin",
                        enabled=True,
                        platforms=("codex",),
                        platform_paths={"codex": plugin_root},
                    )
                )
            warnings = adapters.agent_skill_warnings(
                config.Agent(name="agent", path=source), "codex", [], plugins
            )
            self.assertEqual(
                warnings,
                [
                    "агент 'agent': навык 'plugin:demo' для codex неоднозначен: "
                    "plugin@first:demo, plugin@second:demo",
                ],
            )

    def test_agent_skill_warnings_respect_plugin_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "agent.md"
            source.write_text(
                "---\nname: demo\ndescription: Demo\nskills:\n"
                "  - plugin:excluded\n  - plugin:other\n---\n\nDo it.\n"
            )
            plugin_root = root / "plugin"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                '{"skills":"./skills"}'
            )
            for name in ("excluded", "other"):
                path = plugin_root / "skills" / name
                path.mkdir(parents=True)
                (path / "SKILL.md").write_text(f"# {name}\n")
            agent = config.Agent(name="demo", path=source)
            plugin = config.Plugin(
                path=plugin_root,
                source="plugin",
                marketplace="personal",
                plugin="plugin",
                enabled=True,
                platforms=("claude",),
                platform_paths={"codex": plugin_root},
            )
            self.assertEqual(
                adapters.agent_skill_warnings(agent, "codex", [], [plugin]),
                [
                    "агент 'demo': навык 'plugin:excluded' для codex не поддерживает платформу",
                    "агент 'demo': навык 'plugin:other' для codex не поддерживает платформу",
                ],
            )
            plugin.platforms = ("codex",)
            for platform in ("claude", "codex"):
                self.assertEqual(
                    adapters.agent_skill_warnings(agent, platform, [], [plugin]), []
                )
            plugin.exclude_skills = ("excluded",)
            for platform in ("claude", "codex"):
                warnings = adapters.agent_skill_warnings(agent, platform, [], [plugin])
                self.assertEqual(len(warnings), 1)
                self.assertIn("plugin:excluded", warnings[0])

    def test_claude_plugin_generates_codex_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plugin_root = root / "demo-plugin"
            (plugin_root / ".claude-plugin").mkdir(parents=True)
            (plugin_root / ".claude-plugin" / "plugin.json").write_text(
                json.dumps(
                    {
                        "name": "demo-plugin",
                        "version": "1.2.3",
                        "description": "Demo",
                        "skills": "./skills/",
                    }
                )
            )
            skill = plugin_root / "skills" / "demo-skill"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: Demo skill\n"
                "argument-hint: x\n---\n\nDo it.\n"
            )
            printer_skill = plugin_root / "skills" / "bambu-labs"
            printer_skill.mkdir()
            (printer_skill / "SKILL.md").write_text(
                "---\nname: bambu-labs\ndescription: Printer\n---\n\n# Printer\n"
            )
            shared = plugin_root / "shared"
            shared.mkdir()
            (shared / "reference.md").write_text("Reference\n")
            (skill / "reference.md").symlink_to("../../shared/reference.md")
            hooks = plugin_root / "hooks"
            hooks.mkdir()
            (hooks / "hook-helper.py").write_text(
                "import sys\nprint(sys.argv[1])\n"
            )
            (hooks / "helper.py").symlink_to("hook-helper.py")
            (hooks / "hooks.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "PreToolUse": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": sys.executable,
                                            "args": [
                                                "${CLAUDE_PLUGIN_ROOT}/hooks/helper.py",
                                                "${tool_input.file_path}",
                                            ],
                                        },
                                        {
                                            "type": "command",
                                            "command": (
                                                f'{sys.executable} '
                                                '"${CLAUDE_PLUGIN_ROOT}/hooks/helper.py" '
                                                '"${tool_input.file_path}"'
                                            ),
                                        },
                                    ]
                                }
                            ]
                        }
                    }
                )
            )
            plugin = config.Plugin(
                path=plugin_root,
                source="demo-plugin",
                marketplace="demo",
                plugin="demo-plugin",
                enabled=True,
                description="Demo",
                platform_paths={"claude": plugin_root},
                exclude_skills=("bambu-labs",),
            )
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                generated = adapters.codex_plugin(plugin)
            manifest = json.loads(
                (generated / ".codex-plugin" / "plugin.json").read_text()
            )
            self.assertEqual(manifest["name"], "demo-plugin")
            self.assertEqual(manifest["author"]["name"], "Upstream plugin author")
            self.assertIsInstance(manifest["interface"], dict)
            self.assertNotIn("hooks", manifest)
            self.assertEqual(
                {path.name for path in (generated / "skills").iterdir()},
                {"demo-skill"},
            )
            normalized = (generated / "skills" / "demo-skill" / "SKILL.md").read_text()
            self.assertNotIn("argument-hint", normalized)
            self.assertFalse(
                (generated / "skills" / "demo-skill" / "reference.md").is_symlink()
            )
            self.assertEqual(
                (generated / "skills" / "demo-skill" / "reference.md").read_text(),
                "Reference\n",
            )
            generated_hooks = json.loads((generated / "hooks.json").read_text())
            command = generated_hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertIn("${PLUGIN_ROOT}/scripts/start-hook-adapter.py", command)
            self.assertFalse((generated / "hooks" / "helper.py").is_symlink())
            result = subprocess.run(
                [sys.executable, generated / "scripts" / "start-hook-adapter.py", "0"],
                input=json.dumps({"tool_input": {"file_path": "/tmp/demo.py"}}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "/tmp/demo.py")
            result = subprocess.run(
                [sys.executable, generated / "scripts" / "start-hook-adapter.py", "1"],
                input=json.dumps(
                    {"tool_input": {"file_path": "/tmp/$(printf INJECTED)"}}
                ),
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "/tmp/$(printf INJECTED)")
            self.assertEqual(adapters.validate_codex_plugin(generated), [])

    def test_native_codex_plugin_normalizes_legacy_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plugin_root = root / "ponytail"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps(
                    {
                        "name": "ponytail",
                        "description": "Ponytail",
                        "hooks": "./hooks/claude-codex-hooks.json",
                    }
                )
            )
            hooks = plugin_root / "hooks"
            hooks.mkdir()
            (hooks / "claude-codex-hooks.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "SessionStart": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "true",
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                )
            )
            plugin = config.Plugin(
                path=plugin_root,
                source="ponytail",
                marketplace="personal",
                plugin="ponytail",
                enabled=True,
                description="Ponytail",
                platform_paths={"codex": plugin_root},
            )

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                generated = adapters.codex_plugin(plugin)

            manifest = json.loads(
                (generated / ".codex-plugin" / "plugin.json").read_text()
            )
            self.assertNotIn("hooks", manifest)
            generated_hooks = json.loads((generated / "hooks.json").read_text())
            command = generated_hooks["hooks"]["SessionStart"][0]["hooks"][0][
                "command"
            ]
            self.assertIn("${PLUGIN_ROOT}/scripts/start-hook-adapter.py", command)
            self.assertFalse(
                (generated / "hooks" / "claude-codex-hooks.json").exists()
            )
            self.assertEqual(adapters.validate_codex_plugin(generated), [])

    def test_native_codex_plugin_excludes_invalid_undeclared_skill(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plugin_root = root / "cad"
            (plugin_root / ".codex-plugin").mkdir(parents=True)
            (plugin_root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps(
                    {
                        "name": "cad",
                        "description": "CAD",
                        "skills": "./skills/",
                    }
                )
            )
            declared = plugin_root / "skills" / "cad"
            declared.mkdir(parents=True)
            (declared / "SKILL.md").write_text(
                "---\nname: cad\ndescription: CAD\n---\n\n# CAD\n"
            )
            excluded = plugin_root / "skills" / "bambu-labs"
            excluded.mkdir(parents=True)
            (excluded / "SKILL.md").write_text(
                "---\nname: bambu-labs\ndescription: Printer\n---\n\n# Printer\n"
            )
            cadgen = plugin_root / "packages" / "cadgen"
            cadgen.mkdir(parents=True)
            (cadgen / "runtime.py").write_text("RUNTIME = True\n")
            packages = declared / "scripts" / "packages"
            packages.mkdir(parents=True)
            (packages / "cadgen").symlink_to("../../../../packages/cadgen")
            undeclared = plugin_root / "viewer" / "skills" / "smui"
            undeclared.mkdir(parents=True)
            (undeclared / "SKILL.md").write_text("# smui\n")
            plugin = config.Plugin(
                path=plugin_root,
                source="cad",
                marketplace="personal",
                plugin="cad",
                enabled=True,
                description="CAD",
                platform_paths={"codex": plugin_root},
                exclude_skills=("bambu-labs",),
            )

            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                generated = adapters.codex_plugin(plugin)

            self.assertTrue((generated / "skills" / "cad" / "SKILL.md").is_file())
            self.assertFalse((generated / "skills" / "bambu-labs").exists())
            bundled_cadgen = (
                generated / "skills" / "cad" / "scripts" / "packages" / "cadgen"
            )
            self.assertTrue(bundled_cadgen.is_dir())
            self.assertFalse(bundled_cadgen.is_symlink())
            self.assertEqual(
                (bundled_cadgen / "runtime.py").read_text(),
                "RUNTIME = True\n",
            )
            self.assertFalse(
                (generated / "viewer" / "skills" / "smui" / "SKILL.md").exists()
            )
            self.assertTrue((undeclared / "SKILL.md").is_file())

    def test_codex_plugin_rejects_external_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plugin_root = root / "demo"
            plugin_root.mkdir()
            (root / "outside.txt").write_text("private\n")
            (plugin_root / "outside.txt").symlink_to("../outside.txt")
            plugin = config.Plugin(
                path=plugin_root,
                source="demo",
                marketplace="personal",
                plugin="demo",
                enabled=True,
                platform_paths={"codex": plugin_root},
            )

            with self.assertRaisesRegex(adapters.AdapterError, "выходит за пределы"):
                adapters.codex_plugin(plugin, dry_run=True)


if __name__ == "__main__":
    unittest.main()
