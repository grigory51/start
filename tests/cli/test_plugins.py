from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

from cli import plugins
from cli.install import Ctx


class RequirementTests(unittest.TestCase):
    requirement = {
        "name": "engine",
        "check": "probe",
        "install": "setup",
        "hint": "install engine",
    }

    def test_installed_does_not_run_installer(self) -> None:
        with patch(
            "cli.plugins.subprocess.run",
            return_value=subprocess.CompletedProcess("probe", 0),
        ) as run:
            ctx = Ctx(False, False)
            plugins.check_requirements(ctx, "skill", [self.requirement])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(ctx.errors, 0)

    def test_missing_installs_and_rechecks(self) -> None:
        with patch(
            "cli.plugins.subprocess.run",
            side_effect=[
                subprocess.CompletedProcess("probe", 1),
                subprocess.CompletedProcess("setup", 0),
                subprocess.CompletedProcess("probe", 0),
            ],
        ) as run:
            ctx = Ctx(False, False)
            plugins.check_requirements(ctx, "skill", [self.requirement])
        self.assertEqual(
            [call.args[0] for call in run.call_args_list], ["probe", "setup", "probe"]
        )
        self.assertEqual(ctx.errors, 0)

    def test_dry_run_does_not_install(self) -> None:
        with patch(
            "cli.plugins.subprocess.run",
            return_value=subprocess.CompletedProcess("probe", 1),
        ) as run:
            ctx = Ctx(True, False)
            plugins.check_requirements(ctx, "skill", [self.requirement])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(ctx.errors, 0)

    def test_failed_install_or_verification_counts_error(self) -> None:
        for results in ([1, 1], [1, 0, 1]):
            with (
                self.subTest(results=results),
                patch(
                    "cli.plugins.subprocess.run",
                    side_effect=[
                        subprocess.CompletedProcess(
                            "command", code, "", "failure" if code else ""
                        )
                        for code in results
                    ],
                ),
            ):
                ctx = Ctx(False, False)
                plugins.check_requirements(ctx, "skill", [self.requirement])
                self.assertEqual(ctx.errors, 1)

    def test_manual_requirement_still_only_warns(self) -> None:
        req = {
            key: value for key, value in self.requirement.items() if key != "install"
        }
        with patch(
            "cli.plugins.subprocess.run",
            return_value=subprocess.CompletedProcess("probe", 1),
        ) as run:
            ctx = Ctx(False, False)
            plugins.check_requirements(ctx, "skill", [req])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(ctx.errors, 0)
