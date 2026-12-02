from __future__ import annotations

import unittest

from cli.commands import network_processes
from tests.cli.commands.helpers import FakeContext

NETTOP_OUTPUT = """,interface,state,bytes_in,bytes_out
GoLand.123,en0,ESTABLISHED,120,240
tcp4 10.0.0.2:50400<->1.1.1.1:443,en0,ESTABLISHED,40,80
python.456,lo0,,30,40
"""


class NetworkProcessesTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_nettop_csv_uses_leading_identity_column_and_connection_rows(
        self,
    ) -> None:
        snapshot = network_processes.parse_nettop_csv(NETTOP_OUTPUT)
        self.assertEqual(snapshot.columns, network_processes.NETWORK_COLUMNS)
        self.assertEqual(
            snapshot.rows,
            [
                ("123", "GoLand", "en0", "", "ESTABLISHED", "120", "240"),
                (
                    "123",
                    "GoLand",
                    "en0",
                    "tcp4 10.0.0.2:50400<->1.1.1.1:443",
                    "ESTABLISHED",
                    "40",
                    "80",
                ),
                ("456", "python", "lo0", "", "", "30", "40"),
            ],
        )

    def test_parse_nettop_csv_handles_empty_and_rejects_bad_header(self) -> None:
        self.assertEqual(network_processes.parse_nettop_csv("").rows, [])
        with self.assertRaisesRegex(ValueError, "заголовок interface/state/bytes"):
            network_processes.parse_nettop_csv("not,csv\n")

    def test_connection_with_dot_port_does_not_replace_process(self) -> None:
        output = NETTOP_OUTPUT.replace("1.1.1.1:443", "1.1.1.1.443")
        row = network_processes.parse_nettop_csv(output).rows[1]
        self.assertEqual(row[:2], ("123", "GoLand"))
        self.assertIn("<->", row[3])

    async def test_network_processes_builds_single_csv_sample(self) -> None:
        context = FakeContext(NETTOP_OUTPUT)
        snapshot = await network_processes.snapshot(context, {"protocol": "udp"})
        self.assertEqual(len(snapshot.rows), 3)
        self.assertEqual(
            context.calls,
            [
                (
                    (
                        "nettop",
                        "-L",
                        "1",
                        "-n",
                        "-x",
                        "-J",
                        "interface,state,bytes_in,bytes_out",
                        "-m",
                        "udp",
                    ),
                    (0,),
                )
            ],
        )

    async def test_network_processes_omits_empty_application_and_all_mode(self) -> None:
        context = FakeContext("")
        await network_processes.snapshot(
            context, {"protocol": "all", "application": ""}
        )
        arguments, _ = context.calls[0]
        self.assertNotIn("-m", arguments)
        self.assertNotIn("-p", arguments)
