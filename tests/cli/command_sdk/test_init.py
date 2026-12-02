from __future__ import annotations

import asyncio
import subprocess
import sys
import unittest
from unittest.mock import patch

from cli.command_sdk import TableSnapshot, TaskContext, load_provider


class SdkTests(unittest.TestCase):
    def test_snapshot_rejects_inconsistent_rows_without_ui(self) -> None:
        with self.assertRaisesRegex(ValueError, "Количество значений"):
            TableSnapshot(("Port",), [("80", "TCP")])

    def test_loader_rejects_sync_function(self) -> None:
        with self.assertRaisesRegex(TypeError, "async"):
            load_provider("builtins:print")

    def test_configured_commands_load_without_textual(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                """
import sys
from cli.config import load_tasks
from cli.command_sdk import load_provider
tasks, warnings = load_tasks()
assert not warnings, warnings
references = {reference for task in tasks for reference in task.view.values()}
assert references
for reference in references:
    load_provider(reference)
assert 'textual' not in sys.modules
""",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_argv_is_not_interpreted_by_shell(self) -> None:
        value = "a; echo nope $(echo nope)"
        result = await TaskContext().run(
            sys.executable, "-c", "import sys; print(sys.argv[1])", value
        )
        self.assertEqual(result.strip(), value)

    async def test_nonzero_status_is_visible(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError) as error:
            await TaskContext().run(
                sys.executable,
                "-c",
                'import sys; sys.stderr.write("failure"); sys.exit(2)',
            )
        self.assertEqual(error.exception.stderr, "failure")

    async def test_cancellation_reaps_process(self) -> None:
        real_create = asyncio.create_subprocess_exec
        processes = []

        async def capture(*args, **kwargs):
            process = await real_create(*args, **kwargs)
            processes.append(process)
            return process

        with patch(
            "cli.command_sdk.asyncio.create_subprocess_exec", side_effect=capture
        ):
            task = asyncio.create_task(
                TaskContext().run(sys.executable, "-c", "import time; time.sleep(60)")
            )
            while not processes:
                await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(processes[0].returncode)
