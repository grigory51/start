from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERDR = Path(__file__).resolve().parents[2] / "dotfiles" / "herdr"


class HerdrTests(unittest.TestCase):
    def test_layout_opens_space_files_to_the_right(self) -> None:
        root = json.loads((HERDR / "layouts/ozhegov.json").read_text())
        work = next(node for node in root["children"] if node["id"] == "work")
        tabs = next(node for node in work["children"] if node["id"] == "tabs")
        self.assertEqual(tabs["content"]["mod"], "ozhegov-tabs")
        self.assertTrue((HERDR / "mods/ozhegov-tabs/main.js").is_file())
        body = next(node for node in work["children"] if node["id"] == "work-body")
        self.assertEqual(body["type"], "row")
        main, panel = body["children"]
        self.assertEqual(main["id"], "main")
        self.assertEqual(panel["id"], "ozhegov-panel")
        self.assertFalse(panel.get("hidden", False))
        (stack,) = panel["children"]
        self.assertEqual(stack["id"], "ozhegov-panel-body")
        (active,) = stack["children"]
        self.assertEqual(stack["active"], active["id"])
        self.assertEqual(active["id"], "files")
        self.assertEqual(active["content"]["mod"], "space-files")
        self.assertTrue((HERDR / "mods/space-files/main.js").is_file())

    @unittest.skipUnless(shutil.which("herdr-app"), "herdr-app отсутствует в PATH")
    def test_mods_pass_herdr_check(self) -> None:
        for mod in sorted((HERDR / "mods").iterdir()):
            if mod.is_dir():
                with self.subTest(mod=mod.name), tempfile.TemporaryDirectory() as tmp:
                    # Herdr создаёт файлы типов и конфигурацию редактора рядом с main.js.
                    copied = shutil.copytree(mod, Path(tmp) / "mods" / mod.name)
                    result = subprocess.run(
                        ["herdr-app", "check", str(copied)],
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertEqual(
                        result.returncode, 0, result.stdout + result.stderr
                    )
