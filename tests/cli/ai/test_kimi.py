from __future__ import annotations

import io
import json
import os
import tempfile
import tomllib
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import config
from cli.ai import kimi
from cli.install import Ctx


class KimiSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "Kimi Home"
        self.repo = root / "repo"
        self.repo.mkdir()
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "KIMI_CODE_HOME": str(self.home),
                    "XDG_DATA_HOME": str(root / "data"),
                },
            )
        )
        self.skills = config.ConfigResult()
        self.catalog_plugins: list[config.Plugin] = []
        self.mcps: list[config.McpServer] = []
        self.hooks: list[dict] = []
        self.status = {"items": ["cwd", "model"]}
        stack.enter_context(patch.object(config, "REPO_DIR", self.repo))
        stack.enter_context(patch.object(config, "load", return_value=self.skills))
        stack.enter_context(
            patch.object(config, "_discover_agents", return_value=([], []))
        )
        stack.enter_context(
            patch.object(
                config, "_discover_plugins", return_value=(self.catalog_plugins, [])
            )
        )
        stack.enter_context(
            patch.object(config, "load_mcp", return_value=(self.mcps, []))
        )
        stack.enter_context(
            patch.object(config, "load_hooks", return_value=(self.hooks, []))
        )
        stack.enter_context(
            patch.object(config, "load_statusline", return_value=self.status)
        )
        stack.enter_context(
            patch.object(kimi, "global_instructions", return_value="Owner rules\n")
        )

    def sync(self, *, dry_run: bool = False, **kwargs: bool) -> int:
        ctx = Ctx(dry_run, False)
        with redirect_stdout(io.StringIO()):
            kimi.install_kimi(ctx, **kwargs)
        return ctx.errors

    def test_dry_run_and_repeated_sync_preserve_foreign_settings(self) -> None:
        self.mcps.append(
            config.McpServer(
                "playwright", True, {"command": "npx", "args": ["playwright"]}
            )
        )
        (self.repo / "notify.sh").touch()
        self.hooks.append({"path": "notify.sh", "events": ["Stop"]})
        self.assertEqual(self.sync(dry_run=True), 0)
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        config_path = self.home / "config.toml"
        config_path.write_text(
            '# personal\ndefault_model = "custom"\n[[hooks]]\nevent="Stop"\ncommand="old"\n'
        )
        mcp_path = self.home / "mcp.json"
        mcp_path.write_text('{"mcpServers":{"user":{"command":"own"}}}')
        self.assertEqual(self.sync(), 0)
        self.assertEqual((self.home / "AGENTS.md").read_text(), "Owner rules\n")
        self.assertEqual(
            set(json.loads(mcp_path.read_text())["mcpServers"]), {"user", "playwright"}
        )
        cfg = tomllib.loads(config_path.read_text())
        self.assertEqual(cfg["default_model"], "custom")
        self.assertEqual(cfg["hooks"][0], {"event": "Stop", "command": "old"})
        self.assertIn("START_AI_PLATFORM=kimi", cfg["hooks"][1]["command"])
        tui = tomllib.loads((self.home / "tui.toml").read_text())
        self.assertEqual(tui["status_line"]["items"], ["cwd", "model"])
        before = {
            p: p.stat().st_mtime_ns
            for p in (config_path, mcp_path, self.home / ".start-managed.json")
        }
        self.assertEqual(self.sync(), 0)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
        self.mcps.clear()
        self.hooks.clear()
        self.assertEqual(self.sync(skip_settings=True), 0)
        self.assertIn("playwright", json.loads(mcp_path.read_text())["mcpServers"])
        self.assertEqual(self.sync(), 0)
        self.assertEqual(
            json.loads(mcp_path.read_text()),
            {"mcpServers": {"user": {"command": "own"}}},
        )
        self.assertEqual(
            tomllib.loads(config_path.read_text())["hooks"], [cfg["hooks"][0]]
        )
        self.assertIn("# personal", config_path.read_text())

    def test_malformed_and_conflicting_settings_are_preserved(self) -> None:
        self.home.mkdir()
        target = self.home / "mcp.json"
        self.mcps.append(config.McpServer("one", True, {"command": "ours"}))
        for original in ("{broken", '{"mcpServers": {"one": {"command": "manual"}}}'):
            with self.subTest(original=original):
                target.write_text(original)
                self.assertEqual(self.sync(), 1)
                self.assertEqual(target.read_text(), original)
        target.write_text("{}")
        self.assertEqual(self.sync(), 0)
        target.write_text('{"mcpServers": {"one": {"command": "edited"}}}')
        self.mcps.clear()
        self.assertEqual(self.sync(), 1)
        self.assertEqual(
            json.loads(target.read_text())["mcpServers"]["one"]["command"], "edited"
        )

    def test_retry_recovers_ownership_after_interrupted_mcp_update(self) -> None:
        self.mcps.append(
            config.McpServer(
                "one", True, {"command": "ours", "env": {"TOKEN": "secret-value"}}
            )
        )
        persist = kimi._write

        def interrupt(path: Path, text: str) -> None:
            if path.name == ".start-managed.json" and "pending" not in json.loads(text):
                raise OSError("interrupted")
            persist(path, text)

        with patch.object(kimi, "_write", side_effect=interrupt):
            self.assertEqual(self.sync(), 1)
        state = (self.home / ".start-managed.json").read_text()
        self.assertIn("pending", json.loads(state))
        self.assertNotIn("secret-value", state)
        self.mcps.clear()
        self.assertEqual(self.sync(), 0)
        self.assertEqual(
            json.loads((self.home / "mcp.json").read_text())["mcpServers"], {}
        )

    def test_plugin_registration_preserves_capabilities_and_foreign_records(
        self,
    ) -> None:
        plugin = config.Plugin(self.repo, "bundles", "test", "demo", True)
        self.catalog_plugins.append(plugin)
        registry = self.home / "plugins" / "installed.json"
        registry.parent.mkdir(parents=True)
        foreign = {
            "id": "other",
            "source": "github",
            "enabled": True,
            "root": "/vendor/other",
        }
        registry.write_text(json.dumps({"version": 1, "plugins": [foreign]}))
        with patch.object(
            kimi.components,
            "kimi_plugin",
            side_effect=lambda plugin, **kw: kw["destination"],
        ):
            self.assertEqual(self.sync(), 0)
            records = json.loads(registry.read_text())["plugins"]
            managed = next(record for record in records if record["id"] == "demo")
            self.assertEqual(managed["source"], "local-path")
            managed["capabilities"] = {"mcpServers": {"private": {"enabled": False}}}
            registry.write_text(json.dumps({"version": 1, "plugins": records}))
            self.assertEqual(self.sync(), 0)
            self.assertEqual(json.loads(registry.read_text())["plugins"], records)
            plugin.enabled = False
            self.assertEqual(self.sync(skip_seed=True), 0)
            self.assertEqual(json.loads(registry.read_text())["plugins"], records)
            self.assertEqual(self.sync(), 0)
            self.assertEqual(json.loads(registry.read_text())["plugins"], [foreign])

    def test_disabled_skill_removes_only_its_managed_link(self) -> None:
        skill_dir = self.repo / "demo"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text(
            '---\nname: demo\ndescription: "Demo"\n---\n\nBody\n'
        )
        skill = config.Skill("demo", skill_dir, "skills", True)
        self.skills.skills.append(skill)
        self.assertEqual(self.sync(), 0)
        link = self.home / "skills" / "demo"
        self.assertTrue(link.is_symlink())
        manual = self.home / "skills" / "manual"
        manual.mkdir()
        skill.enabled = False
        self.assertEqual(self.sync(), 0)
        self.assertFalse(link.is_symlink())
        self.assertTrue(manual.is_dir())

    def test_mcp_transport_oauth_and_disabled_secret(self) -> None:
        remote = config.McpServer(
            "remote",
            True,
            {
                "type": "sse",
                "url": "https://example.com",
                "oauth_resource": "https://example.com",
            },
        )
        self.assertEqual(
            kimi.mcp_spec(remote),
            {"transport": "sse", "url": "https://example.com", "auth": "oauth"},
        )
        remote.enabled = False
        remote.server["headers"] = {"X-Key": {"$file": "/private"}}
        self.assertEqual(
            kimi.mcp_spec(remote),
            {"transport": "sse", "url": "https://example.com", "enabled": False},
        )
