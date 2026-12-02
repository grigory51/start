from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import install
from cli.adapters.common import kimi_executable


class ManagedPathTests(unittest.TestCase):
    def test_kimi_uses_its_install_directory_when_missing_from_path(self) -> None:
        with (
            tempfile.TemporaryDirectory() as raw,
            patch.dict(os.environ, {"KIMI_CODE_HOME": raw, "PATH": ""}),
        ):
            binary = Path(raw) / "bin" / "kimi"
            self.assertIsNone(kimi_executable())
            binary.parent.mkdir()
            binary.touch(mode=0o755)
            self.assertEqual(kimi_executable(), str(binary))

    def test_ownership_resolves_links_and_rejects_sibling_prefixes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            repo = root / "repo"
            data = root / "data"
            repo.mkdir()
            data.mkdir()
            alias = root / "alias"
            alias.symlink_to(data, target_is_directory=True)
            with (
                patch.object(install, "REPO_DIR", repo),
                patch.object(install.adapters, "data_dir", return_value=data),
            ):
                self.assertTrue(install._is_ours(repo / "skill"))
                self.assertTrue(install._is_ours(alias / "generated"))
                self.assertFalse(install._is_ours(root / "repo-other" / "skill"))
                self.assertFalse(install._is_ours(repo / ".." / "foreign"))


if __name__ == "__main__":
    unittest.main()
