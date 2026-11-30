from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cli import config
from cli.frontmatter import read_frontmatter


class FrontmatterTests(unittest.TestCase):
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
