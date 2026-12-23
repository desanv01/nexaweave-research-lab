"""Offline relay contracts. All subprocesses and network endpoints are synthetic."""
from __future__ import annotations

import asyncio
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release import service_relay as relay


IDS = {"postgres": "a" * 64, "neo4j": "b" * 64}


def stream(data=b""):
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def sink():
    return Mock(drain=AsyncMock(), wait_closed=AsyncMock())


class RelayContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = relay.Listeners(IDS, ["docker"], {}, Path.cwd())

    def test_fixed_commands_and_immutable_ids(self):
        for name, port in (("postgres", 5432), ("neo4j", 7687)):
            argv = relay.exec_args(name, IDS[name])
            self.assertEqual(argv[:5], ["exec", "-i", "--user", "65534:65534", IDS[name]])
            self.assertNotIn("-t", argv)
            self.assertIn(f"/dev/tcp/127.0.0.1/{port} ", argv[-1])
            self.assertIn("/usr/bin/timeout", argv)
            self.assertNotIn(IDS[name], argv[-1])
        for key, value in (("neo4j", "neo4j"), ("postgres", "b" * 63), ("sh", "a" * 64)):
            with self.assertRaises(relay.RelayError):
                relay.exec_args(key, value)
        with self.assertRaises(relay.RelayError):
            relay.Listeners(dict.fromkeys(IDS, "d" * 64), ["docker"], {}, Path.cwd())

    async def test_exclusive_ipv4_loopback(self):
        fake = Mock()
        with patch.object(relay.socket, "socket", return_value=fake), \
                patch.object(relay.asyncio, "start_server", new_callable=AsyncMock):
            for name in IDS:
                await self.server.bind(name)
        self.assertEqual(fake.bind.call_args_list, [call(("127.0.0.1", 25432)), call(("127.0.0.1", 27687))])

    async def test_duplex_preserves_binary_and_checks_exit(self):
        data = bytes(range(256)) * 257
        process = Mock(stdin=sink(), stdout=stream(data[::-1]), returncode=0, wait=AsyncMock(return_value=0))
        peer = sink()
        await relay.bridge(stream(data), peer, process, asyncio.Event())
        self.assertEqual(b"".join(c.args[0] for c in process.stdin.write.call_args_list), data)
        self.assertEqual(b"".join(c.args[0] for c in peer.write.call_args_list), data[::-1])
        process.stdin.close.assert_called_once()
        process.wait.assert_awaited_once()
        process.kill.assert_not_called()
        process.wait.return_value = 69
        process.returncode = 69
        with self.assertRaisesRegex(relay.RelayError, "exec_failed"):
            await relay.bridge(stream(), sink(), process, asyncio.Event())

    async def test_stop_closes_input_with_pending_client(self):
        self.server.stop.set()
        process = Mock(stdin=sink(), stdout=stream(), returncode=0, wait=AsyncMock(return_value=0))
        await relay.bridge(asyncio.StreamReader(), sink(), process, self.server.stop)
        process.stdin.close.assert_called_once()
        process.wait.assert_awaited_once()

    async def test_failed_exec_fails_session_and_releases_socket(self):
        client = sink()
        with patch.object(relay.asyncio, "create_subprocess_exec", side_effect=OSError):
            await self.server.session("postgres", stream(), client)
        self.assertTrue(self.server.stop.is_set())
        self.assertTrue(self.server.failed.is_set())
        client.close.assert_called_once()

    async def test_limit_refuses_without_spawning(self):
        client = sink()
        self.server.count = relay.MAX_CONNECTIONS
        self.server.accept("postgres", stream(), client)
        client.close.assert_called_once()
        self.assertTrue(self.server.failed.is_set())
        self.assertFalse(self.server.active)

    async def test_protocol_probes_and_rejection(self):
        for name, reply, request in (
            ("postgres", b"N", bytes.fromhex("0000000804d2162f")),
            ("neo4j", bytes.fromhex("00000404"), bytes.fromhex("6060b01700000404") + bytes(12)),
        ):
            client = sink()
            with patch.object(relay.asyncio, "open_connection", return_value=(stream(reply), client)) as connect:
                await relay.probe(name)
                connect.assert_awaited_once_with("127.0.0.1", relay.PORTS[name])
                client.write.assert_called_once_with(request)
                client.close.assert_called_once()
        with patch.object(relay.asyncio, "open_connection", return_value=(stream(b"X"), sink())):
            with self.assertRaisesRegex(relay.RelayError, "protocol_probe_failed"):
                await relay.probe("postgres")

    async def test_no_readiness_until_both_probes_then_eof_cleanup(self):
        for success in (False, True):
            listener = relay.Listeners(IDS, ["docker"], {}, Path.cwd())
            endpoints = [Mock(wait_closed=AsyncMock()), Mock(wait_closed=AsyncMock())]
            output = io.StringIO()
            results = [None, None if success else relay.RelayError("protocol_probe_failed")]
            with patch.object(listener, "bind", side_effect=endpoints), \
                    patch.object(relay, "probe", side_effect=results) as probe, \
                    patch.object(relay.threading, "Thread") as thread, contextlib.redirect_stdout(output):
                thread.return_value.start.side_effect = listener.stop.set
                if success:
                    await listener.serve()
                    self.assertEqual(output.getvalue(), '{"status":"relay_ready"}\n')
                else:
                    with self.assertRaises(relay.RelayError):
                        await listener.serve()
                    self.assertEqual(output.getvalue(), "")
                self.assertEqual(probe.await_args_list, [call("postgres"), call("neo4j")])
            for endpoint in endpoints:
                endpoint.close.assert_called_once()
                endpoint.wait_closed.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
