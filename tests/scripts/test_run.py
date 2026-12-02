from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class LauncherTests(unittest.TestCase):
    def test_launcher_preserves_invocation_directory(self) -> None:
        launcher = Path(__file__).resolve().parents[2] / "scripts/run.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            binary = root / "uv"
            binary.write_text(
                '#!/bin/bash\nprintf "%s\\n%s\\n" "$START_INVOKE_DIR" "$PWD"\n'
            )
            binary.chmod(0o755)
            environment = dict(
                os.environ, PATH=f"{root}:/usr/bin:/bin", START_INVOKE_DIR="/stale"
            )
            result = subprocess.run(
                ["bash", str(launcher), "up"],
                cwd=root,
                env=environment,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(
                result.stdout.splitlines(), [str(root), str(launcher.parents[1])]
            )
