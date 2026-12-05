from __future__ import annotations

import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import config


class ConfigTests(unittest.TestCase):
    def test_repository_source_toggle_preserves_other_settings(self) -> None:
        text = (Path(__file__).resolve().parents[2] / "config.toml").read_text()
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
                self.assertTrue(
                    config.add_source('skills/"quoted"', exclude=["hidden"])
                )
                config.set_source_enabled('skills/"quoted"', False)
                config.set_plugin_enabled("third", False)
                self.assertFalse(config.add_source("second", section="plugins"))
            result = tomllib.loads(cfg.read_text())
            self.assertEqual(result["files"], original["files"])
            self.assertEqual(result["commands"], original["commands"])
            self.assertEqual(
                result["ai"]["skills"],
                [
                    {"path": 'skills/"quoted"', "enabled": [], "exclude": ["hidden"]},
                ],
            )
            self.assertEqual(
                result["ai"]["plugins"],
                [
                    {"path": "first", "enabled": True},
                    {"path": "second", "enabled": True},
                    {"path": "third", "enabled": False},
                ],
            )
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
            self.assertEqual(plugins[0].platforms, ("claude", "codex", "kimi"))

    def test_source_registration_uses_current_enabled_formats(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            with patch.object(config, "CONFIG", cfg):
                self.assertTrue(config.add_source("skills", exclude=["hidden"]))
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

    def test_ai_catalog_defaults_to_all_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            skill = root / "skills" / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Demo\n---\n\nDo it.\n"
            )
            cfg = root / "config.toml"
            cfg.write_text('[[ai.skills]]\npath = "skills"\nenabled = ["*"]\n')
            local = root / "config.local.toml"
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                result = config.load()
            self.assertEqual(result.skills[0].platforms, ("claude", "codex", "kimi"))

    def test_individual_skill_sources_can_limit_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            for name in ("frontend-skill", "shared"):
                skill = root / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.skills]]\npath = "skills/frontend-skill"\n'
                'enabled = ["frontend-skill"]\nplatforms = ["codex"]\n'
                '[[ai.skills]]\npath = "skills/shared"\nenabled = ["shared"]\n'
            )
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", root / "config.local.toml"),
            ):
                result = config.load()
            self.assertEqual(result.warnings, [])
            platforms = {skill.name: skill.platforms for skill in result.enabled_skills}
            self.assertEqual(platforms["frontend-skill"], ("codex",))
            self.assertEqual(platforms["shared"], ("claude", "codex", "kimi"))

    def test_skill_toggle_global_and_local_preserve_comments(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            for name in ("first", "second"):
                skill = root / "skills" / name
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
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

    def test_skill_name_comes_from_frontmatter_with_directory_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            frontmatter = {
                "taste-skill": "name: design-taste-frontend\n",
                "plain": "description: Without name\n",
                "hidden": "name: hidden-skill\n",
                "zz-copy": "name: design-taste-frontend\n",
                "export": "name: blender-export\n",
            }
            for directory, meta in frontmatter.items():
                skill = root / "skills" / directory
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text(f"---\n{meta}---\n")
            cfg = root / "config.toml"
            cfg.write_text(
                '[[ai.skills]]\npath = "skills"\n'
                'enabled = ["taste-skill", "plain"]\nexclude = ["hidden"]\n'
            )
            local = root / "config.local.toml"
            local.write_text(
                '[local.ai.skills]\n"skills" = ["taste-skill", "plain", "export"]\n'
            )
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", local),
            ):
                result = config.load()
                config.set_skill_enabled("skills", "plain", False)

            # Каталоги обходятся по алфавиту: "taste-skill" занимает имя раньше "zz-copy".
            self.assertEqual(len(result.warnings), 1)
            self.assertIn(
                "дубль имени скила 'design-taste-frontend'", result.warnings[0]
            )
            skills = {skill.name: skill for skill in result.skills}
            self.assertEqual(
                set(skills), {"blender-export", "design-taste-frontend", "plain"}
            )
            self.assertEqual(skills["design-taste-frontend"].path.name, "taste-skill")
            self.assertEqual(
                {skill.name for skill in result.enabled_skills},
                {"blender-export", "design-taste-frontend", "plain"},
            )
            # Сохранение переписывает старое имя каталога в имя скила.
            self.assertEqual(
                tomllib.loads(cfg.read_text())["ai"]["skills"][0]["enabled"],
                ["design-taste-frontend"],
            )

    def test_codex_flags_keep_only_booleans(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            cfg = Path(raw) / "config.toml"
            cfg.write_text(
                '[ai.platforms.codex.features]\napps = true\nignored = "yes"\n'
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

    def test_kimi_native_plugin_and_platform_filter(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            plugin = root / "demo"
            plugin.mkdir()
            (plugin / "kimi.plugin.json").write_text(
                '{"name": "kimi-demo", "description": "Demo"}'
            )
            cfg = root / "config.toml"
            cfg.write_text('[[ai.plugins]]\npath="demo"\nenabled=true\n')
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", cfg),
                patch.object(config, "CONFIG_LOCAL", root / "absent.toml"),
            ):
                plugins, warnings = config._discover_plugins()
            self.assertEqual(warnings, [])
            self.assertEqual(plugins[0].plugin, "kimi-demo")
            self.assertEqual(plugins[0].platforms, ("kimi",))
            self.assertEqual(plugins[0].platform_paths, {"kimi": plugin.resolve()})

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
            self.assertTrue(
                any("устаревшая секция" in item for item in result.warnings)
            )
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
                self.assertEqual(config.load_hooks("kimi"), ([], []))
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
                "[local.ai.mcp]\nmonium_mcp = false\n"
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


class ProjectConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.global_root = self.root / "start"
        self.project = self.root / "project"
        self.global_root.mkdir()
        self.project.mkdir()
        self.base = self.global_root / "config.toml"
        self.local = self.global_root / "config.local.toml"
        self.path = self.project / "start.toml"
        for name, value in (
            ("REPO_DIR", self.global_root),
            ("CONFIG", self.base),
            ("CONFIG_LOCAL", self.local),
        ):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_mcp_project_enables_global_disabled_server_and_merges_fields(self) -> None:
        self.base.write_text("""[[ai.mcp]]
name = "grafana"
enabled = false
[ai.mcp.server]
command = "grafana"
args = ["old"]
[ai.mcp.server.env]
TOKEN = "private"
HOST = "old"
""")
        self.local.write_text("[local.ai.mcp]\ngrafana = false\n")
        self.path.write_text("""[[ai.mcp]]
name = "grafana"
enabled = true
[ai.mcp.server]
args = ["new"]
[ai.mcp.server.env]
HOST = "new"
""")
        context = config.load_project(self.path)
        servers, warnings = config.load_mcp(context)
        self.assertFalse(warnings)
        self.assertEqual(len(servers), 1)
        self.assertTrue(servers[0].enabled)
        self.assertEqual(
            servers[0].server,
            {
                "command": "grafana",
                "args": ["new"],
                "env": {"TOKEN": "private", "HOST": "new"},
            },
        )
        self.assertEqual(context.project_keys, {"mcp": {"grafana"}})
        self.assertFalse(config.load_mcp(config.global_context())[0][0].enabled)

    def test_local_only_mcp_and_project_local_has_last_word(self) -> None:
        self.local.write_text("""[[ai.mcp]]
name = "grafana"
enabled = false
[ai.mcp.server]
url = "https://example.test"
""")
        self.path.write_text("""[[ai.mcp]]
name = "grafana"
enabled = false
[local.ai.mcp]
grafana = true
""")
        context = config.load_project(self.path)
        self.assertTrue(config.load_mcp(context)[0][0].enabled)
        self.assertEqual(context.project_keys["mcp"], {"grafana"})

    def test_source_paths_keep_origin_and_discovery_reuses_context(self) -> None:
        for root, source, skill in (
            (self.global_root, "skills", "global"),
            (self.project, "extra", "project"),
        ):
            folder = root / source / skill
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(f"---\ndescription: {skill}\n---\n")
        self.base.write_text("""[[ai.skills]]
path = "skills"
enabled = ["*"]
""")
        self.path.write_text("""[[ai.skills]]
path = "extra"
[local.ai.skills]
skills = []
""")
        context = config.load_project(self.path)
        result = config.load(context)
        self.assertFalse(result.warnings)
        self.assertEqual(
            [(s.name, s.enabled) for s in result.skills],
            [("global", False), ("project", True)],
        )
        self.assertEqual(result.skills[0].path, self.global_root / "skills/global")
        self.assertEqual(result.skills[1].path, self.project / "extra/project")
        self.assertEqual(
            context.project_keys["skills"],
            {str(self.global_root / "skills"), str(self.project / "extra")},
        )

    def test_same_source_merges_and_arrays_replace(self) -> None:
        self.base.write_text("""[[ai.skills]]
path = "skills"
enabled = ["a", "b"]
exclude = ["hidden"]
""")
        self.path.write_text("""[[ai.skills]]
path = "skills"
enabled = ["c"]
""")
        entries = config.load_project(self.path).document["ai"]["skills"]
        self.assertEqual(
            entries,
            [
                {
                    "path": str(self.global_root / "skills"),
                    "enabled": ["c"],
                    "exclude": ["hidden"],
                }
            ],
        )

    def test_hooks_and_platform_settings(self) -> None:
        self.base.write_text("""[[ai.hooks]]
path = "hook.py"
events = ["SessionStart"]
[ai.platforms.codex.features]
a = true
b = true
""")
        self.path.write_text("""[[ai.hooks]]
path = "hook.py"
enabled = false
[ai.platforms.codex.features]
a = false
[ai.platforms.codex.config]
model = "example"
""")
        context = config.load_project(self.path)
        self.assertEqual(config.load_hooks("codex", context), ([], []))
        self.assertEqual(
            config.load_codex_flags("features", context), {"a": False, "b": True}
        )
        self.assertEqual(context.project_keys["platforms"], {"codex"})

    def test_invalid_project_is_rejected_before_discovery(self) -> None:
        cases = [
            "not toml",
            "[files]\na = true",
            '[ai.statusline]\ncommand = "x"',
            "[local.ai.mcp]\nmissing = true",
            '[[ai.mcp]]\nname = "missing"\nenabled = true',
            '[[ai.skills]]\npath = "x"\n[[ai.skills]]\npath = "x"',
            '[ai]\nmcp = "bad"',
            '[[ai.plugins]]\npath = "x"\nenabled = []',
            '[[ai.skills]]\npath = "x"\nenabled = true',
            '[ai.platforms.codex]\nconfig = "bad"',
            "[ai.platforms.codex]\nunknown = {}",
        ]
        for text in cases:
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(ValueError):
                    config.load_project(self.path)

    def test_alias_duplicate_is_rejected(self) -> None:
        self.path.write_text('[[ai.skills]]\npath = "x"\n[[ai.skills]]\npath = "./x"')
        with self.assertRaisesRegex(ValueError, "Дубль"):
            config.load_project(self.path)


class TaskConfigTests(unittest.TestCase):
    def load(self, source: str):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(source)
            with patch.object(config, "CONFIG", path):
                return config.load_tasks()

    def test_old_shell_task_and_live_task(self) -> None:
        tasks, warnings = self.load("""
[[commands.tasks]]
name = "old"
[commands.tasks.run]
darwin = "echo hi"
[[commands.tasks]]
name = "live"
category = "Сеть"
sudo = true
refresh = 1
[commands.tasks.view]
darwin = "custom.tasks:snapshot"
[[commands.tasks.filters]]
name = "protocol"
label = "Protocol"
default = "tcp"
options = ["tcp", "udp"]
""")
        self.assertFalse(warnings)
        with patch.object(config.sys, "platform", "darwin"):
            self.assertEqual(tasks[0].command, "echo hi")
            self.assertIsNone(tasks[0].provider)
            self.assertEqual(tasks[1].provider, "custom.tasks:snapshot")
        with patch.object(config.sys, "platform", "linux"):
            self.assertIsNone(tasks[1].command)
        self.assertEqual(tasks[1].filters[0].default, "tcp")
        self.assertTrue(tasks[1].sudo)
        self.assertEqual(tasks[0].category, "Общее")
        self.assertEqual(tasks[1].category, "Сеть")

    def test_invalid_task_does_not_hide_following_tasks(self) -> None:
        for fragment in (
            "refresh = 0",
            "refresh = nan",
            'filters = "broken"',
            'filters = [{name="bad name"}]',
            'filters = [{name="x", default="udp", options=["tcp"]}]',
        ):
            with self.subTest(fragment=fragment):
                tasks, warnings = self.load(f"""
[[commands.tasks]]
name = "bad"
{fragment}
[commands.tasks.view]
darwin = "custom:snapshot"
[[commands.tasks]]
name = "good"
[commands.tasks.run]
darwin = "echo good"
""")
                self.assertEqual([task.name for task in tasks], ["good"])
                self.assertTrue(warnings)

    def test_ambiguous_launch_and_invalid_provider_rejected(self) -> None:
        for definition in (
            '[commands.tasks.view]\ndarwin="bad command"',
            '[commands.tasks.view]\ndarwin="custom:run"\n[commands.tasks.run]\ndarwin="echo hi"',
        ):
            tasks, warnings = self.load('[[commands.tasks]]\nname="bad"\n' + definition)
            self.assertFalse(tasks)
            self.assertTrue(warnings)


class RequirementTests(unittest.TestCase):
    requirement = {
        "name": "engine",
        "check": "probe",
        "install": "setup",
        "hint": "install engine",
    }

    def test_parser_keeps_install_and_rejects_wrong_type(self) -> None:
        warnings: list[str] = []
        self.assertEqual(
            config._parse_requirements(
                {"requirements": [self.requirement]}, "skill", warnings
            ),
            [self.requirement],
        )
        self.assertEqual(warnings, [])
        self.assertEqual(
            config._parse_requirements(
                {"requirements": [{**self.requirement, "install": []}]},
                "skill",
                warnings,
            ),
            [],
        )
        self.assertEqual(len(warnings), 1)


class FileValuesTests(unittest.TestCase):
    def test_nested_values_and_terminal_newline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "token").write_text(" secret\ninside \n")
            value = {"env": {"TOKEN": {"$file": "token"}}, "args": ["plain"]}
            self.assertEqual(
                config._file_values(value, root, read=True),
                {"env": {"TOKEN": " secret\ninside "}, "args": ["plain"]},
            )
            self.assertEqual(value["env"]["TOKEN"], {"$file": "token"})

    def test_invalid_missing_empty_and_non_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for value in (
                {"$file": ""},
                {"$file": 4},
                {"$file": "token", "extra": True},
            ):
                with (
                    self.subTest(value=value),
                    self.assertRaises(config.FileValueError),
                ):
                    config._file_values(value, root, read=True)
            for data in (None, b"", b" \n", b"\xffSECRET"):
                if data is not None:
                    (root / "token").write_bytes(data)
                with (
                    self.subTest(data=data),
                    self.assertRaises(config.FileValueError) as error,
                ):
                    config._file_values({"$file": "token"}, root, read=True)
                self.assertNotIn("SECRET", str(error.exception))

    def test_global_origin_survives_project_override(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (root / "token").write_text("global")
            (project / "token").write_text("project")
            base = root / "config.toml"
            base.write_text(
                '[[ai.mcp]]\nname="grafana"\nenabled=false\n'
                '[ai.mcp.server.env]\nTOKEN={"$file"="token"}\n'
            )
            path = project / "start.toml"
            path.write_text('[[ai.mcp]]\nname="grafana"\nenabled=true\n')
            with (
                patch.object(config, "REPO_DIR", root),
                patch.object(config, "CONFIG", base),
                patch.object(config, "CONFIG_LOCAL", root / "absent.toml"),
            ):
                context = config.load_project(path)
                self.assertEqual(
                    config.load_mcp(context)[0][0].server["env"]["TOKEN"], "global"
                )
                path.write_text(
                    path.read_text() + '[ai.mcp.server.env]\nTOKEN={"$file"="token"}\n'
                )
                self.assertEqual(
                    config.load_mcp(config.load_project(path))[0][0].server["env"][
                        "TOKEN"
                    ],
                    "project",
                )
                (root / "token").unlink()
                self.assertFalse(config.load_mcp()[0][0].enabled)

    def test_reference_is_atomic_and_home_expands(self) -> None:
        merged = config._merge_tables(
            {"token": {"$file": "old"}}, {"token": {"$file": "new"}}
        )
        self.assertEqual(merged, {"token": {"$file": "new"}})
        self.assertEqual(
            config._file_values({"$file": "~/token"}, Path("/unused")),
            {"$file": str(Path.home() / "token")},
        )
