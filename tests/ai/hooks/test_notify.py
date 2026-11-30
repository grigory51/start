from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class NotifyHookTests(unittest.TestCase):
    @unittest.skipUnless(
        shutil.which("jq"),
        "notify hook requires jq",
    )
    def test_notify_ignores_codex_permission_requests(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            notifier = bin_dir / "terminal-notifier"
            notifier.write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$NOTIFY_CAPTURE"\n'
            )
            notifier.chmod(0o755)

            capture = root / "notifications"
            environment = dict(os.environ)
            environment.update(
                {
                    "HOME": str(root),
                    "NOTIFY_CAPTURE": str(capture),
                    "PATH": f"{bin_dir}{os.pathsep}{environment['PATH']}",
                    "START_AI_EVENT": "PermissionRequest",
                    "START_AI_PLATFORM": "codex",
                }
            )
            hook = Path(__file__).parents[3] / "ai" / "hooks" / "notify.sh"

            subprocess.run(
                ["bash", str(hook)],
                input="{}",
                text=True,
                env=environment,
                check=True,
            )
            self.assertFalse(capture.exists())

            environment["START_AI_EVENT"] = "Stop"
            subprocess.run(
                ["bash", str(hook)],
                input="{}",
                text=True,
                env=environment,
                check=True,
            )
            self.assertIn("Codex закончил ход", capture.read_text())
