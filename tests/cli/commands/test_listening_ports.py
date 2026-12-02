from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

from cli.command_sdk import TaskContext
from cli.commands import listening_ports
from tests.cli.commands.helpers import FakeContext

LSOF_OUTPUT = """p123
cPython
f7
PTCP
n127.0.0.1:8080
TST=LISTEN
f8
PUDP
n*:5353
p456
cnode
f12
PTCP
n[::1]:3000-> [::1]:52341
TST=ESTABLISHED
"""


class ListeningPortsTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_lsof_listening_keeps_tcp_listen_and_udp(self) -> None:
        snapshot = listening_ports.parse_lsof_listening(LSOF_OUTPUT)
        self.assertEqual(snapshot.columns, listening_ports.LISTENING_COLUMNS)
        self.assertEqual(
            snapshot.rows,
            [
                ("123", "Python", "TCP", "127.0.0.1", "8080"),
                ("123", "Python", "UDP", "*", "5353"),
            ],
        )

    def test_parse_lsof_listening_tolerates_empty_and_malformed_fields(self) -> None:
        self.assertEqual(listening_ports.parse_lsof_listening("").rows, [])
        self.assertEqual(
            listening_ports.parse_lsof_listening("not field output\nf").rows, []
        )

    async def test_listening_ports_builds_lsof_arguments_and_accepts_empty_result(
        self,
    ) -> None:
        context = FakeContext(LSOF_OUTPUT)
        snapshot = await listening_ports.snapshot(
            context, {"protocol": "tcp", "port": "8080"}
        )
        self.assertEqual(len(snapshot.rows), 2)
        self.assertEqual(
            context.calls,
            [
                (
                    ("lsof", "-nP", "-FpcfPnT", "-iTCP:8080", "-sTCP:LISTEN"),
                    (0, 1),
                )
            ],
        )

    async def test_listening_ports_rejects_invalid_port_before_command(self) -> None:
        context = FakeContext()
        with self.assertRaisesRegex(ValueError, "1 до 65535"):
            await listening_ports.snapshot(context, {"port": "65536"})
        self.assertEqual(context.calls, [])

    async def test_listening_ports_queries_tcp_and_udp_separately_for_all(self) -> None:
        context = FakeContext("", "")
        await listening_ports.snapshot(context, {"protocol": "all"})
        self.assertEqual(
            [arguments[3] for arguments, _ in context.calls],
            ["-iTCP", "-iUDP"],
        )


class TerminateProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_terminate_uses_selected_pid_and_sudo_context(self) -> None:
        context = TaskContext(sudo=True)
        context.run = AsyncMock(side_effect=[LSOF_OUTPUT, ""])
        row = dict(
            zip(
                listening_ports.LISTENING_COLUMNS,
                ("123", "Python", "TCP", "127.0.0.1", "8080"),
                strict=True,
            )
        )
        await listening_ports.terminate_process(context, row)
        self.assertEqual(context.run.await_count, 2)
        context.run.assert_awaited_with("kill", "-TERM", "123")
        for pid in ("0", "-1", "1", "123; echo bad"):
            with self.assertRaises(ValueError):
                await listening_ports.terminate_process(context, {"PID": pid})
        with self.assertRaises(ValueError):
            await listening_ports.terminate_process(TaskContext(), {"PID": "123"})

    async def test_changed_process_is_not_signalled(self) -> None:
        context = TaskContext(sudo=True)
        context.run = AsyncMock(return_value=LSOF_OUTPUT.replace("cPython", "cOther"))
        row = dict(
            zip(
                listening_ports.LISTENING_COLUMNS,
                ("123", "Python", "TCP", "127.0.0.1", "8080"),
                strict=True,
            )
        )
        with self.assertRaisesRegex(ValueError, "изменился"):
            await listening_ports.terminate_process(context, row)
        self.assertEqual(context.run.await_count, 1)


class ProcessDetailsTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_command_and_metrics(self) -> None:
        command = "/path with spaces/.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8765"
        context = FakeContext(
            " 99551 1 ozhegov Ss 0.0 0.1 13248 442485584 01:23:45 1:35.09 "
            + command
            + "\n"
        )
        details = await listening_ports.process_details(context, {"PID": "99551"})
        self.assertIn(command, details.text)
        self.assertIn("Пользователь: ozhegov", details.text)
        self.assertIn("RSS, КиБ: 13248", details.text)
        arguments, codes = context.calls[0]
        self.assertEqual(arguments[:4], ("ps", "-ww", "-p", "99551"))
        self.assertEqual(codes, (0, 1))

    async def test_exited_process_and_invalid_pid(self) -> None:
        details = await listening_ports.process_details(FakeContext(""), {"PID": "123"})
        self.assertIn("завершился", details.text)
        context = FakeContext()
        for pid in ("0", "-1", "123,456", "123;echo bad"):
            with self.assertRaises(ValueError):
                await listening_ports.process_details(context, {"PID": pid})
        self.assertEqual(context.calls, [])
