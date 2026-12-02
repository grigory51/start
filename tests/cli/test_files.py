from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import config
from cli.files import install_files, sync_path
from cli.install import Ctx


class FilesSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source"
        self.dst = self.root / "target"
        self.ctx = Ctx(dry_run=False, force=False)

    def test_config_modes(self) -> None:
        entries = [
            {"source": "a", "target": "b"},
            {"source": "c", "posthook": "true"},
            {"source": "a", "target": "c", "mode": "sync"},
            {"source": "a", "target": "c", "mode": "other"},
            {"source": "a", "posthook": "true", "mode": "sync"},
        ]
        with patch.object(
            config, "_load_doc", return_value={"files": {"dotfiles": entries}}
        ):
            parsed, warnings = config.load_dotfiles()
        self.assertEqual(
            [entry["mode"] for entry in parsed], ["symlink", "symlink", "sync"]
        )
        self.assertEqual(len(warnings), 2)

    def test_file_sync(self) -> None:
        self.src.write_text("one")
        self.dst.symlink_to(self.src)
        sync_path(self.ctx, self.src, self.dst)
        self.assertFalse(self.dst.is_symlink())
        self.assertEqual(self.dst.read_text(), "one")
        before = self.dst.stat()
        sync_path(self.ctx, self.src, self.dst)
        self.assertEqual(self.dst.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.dst.stat().st_ino, before.st_ino)
        self.src.write_text("two")
        sync_path(self.ctx, self.src, self.dst)
        self.assertEqual(self.dst.read_text(), "two")

    def test_directory_migration_and_pruning(self) -> None:
        self.src.mkdir()
        (self.src / "nested").mkdir()
        (self.src / "nested/file").write_text("file")
        self.dst.symlink_to(self.src)
        sync_path(Ctx(True, False), self.src, self.dst)
        self.assertTrue(self.dst.is_symlink())
        sync_path(self.ctx, self.src, self.dst)
        self.assertFalse(self.dst.is_symlink())
        (self.dst / "extra").symlink_to(self.src)
        (self.src / "nested/file").unlink()
        sync_path(Ctx(True, False), self.src, self.dst)
        self.assertTrue((self.dst / "nested/file").exists())
        sync_path(self.ctx, self.src, self.dst)
        self.assertFalse((self.dst / "extra").is_symlink())
        self.assertEqual(list((self.dst / "nested").iterdir()), [])
        self.assertTrue((self.src / "nested").is_dir())

    def test_change_target_type(self) -> None:
        self.dst.mkdir()
        (self.dst / "old").touch()
        self.src.write_text("file")
        sync_path(self.ctx, self.src, self.dst)
        self.assertEqual(self.dst.read_text(), "file")
        self.src.unlink()
        self.src.mkdir()
        sync_path(self.ctx, self.src, self.dst)
        self.assertTrue(self.dst.is_dir())

    def test_reject_overlapping_paths(self) -> None:
        self.src.mkdir()
        for target in (self.src / "child", self.src, self.root):
            with self.subTest(target=target), self.assertRaises(ValueError):
                sync_path(self.ctx, self.src, target)

    def test_missing_source_preserves_target_and_skips_hook(self) -> None:
        self.dst.write_text("original")
        entry = {
            "source": str(self.src),
            "target": str(self.dst),
            "mode": "sync",
            "posthook": "hook",
        }
        with (
            patch.object(config, "load_dotfiles", return_value=([entry], [])),
            patch("cli.files.install_launcher"),
            patch("cli.files._run_posthook") as hook,
        ):
            install_files(self.ctx)
        hook.assert_not_called()
        self.assertEqual(self.ctx.errors, 1)
        self.assertEqual(self.dst.read_text(), "original")
