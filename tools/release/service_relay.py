"""Foreground, qualification-only bridge for the two verified Docker Desktop IDs.

Only service_profile.py supplies IDs, executable and environment. No external
commands, addresses, port numbers or shell text are read from clients. The
control pipe carries EOF only. Use separate host ACLs for caller isolation.
"""
from __future__ import annotations

import asyncio
import os
import re
import socket
import sys
import threading


LOOPBACK = "127.0.0.1"
PORTS = {"postgres": 25432, "neo4j": 27687}
MAX_ACTIVE = 16
MAX_CONNECTIONS = 4096
MAX_SECONDS = 900
# Fixed commands. Preserve fd 0 explicitly for the background writer. Reap
# both children on either EOF. timeout also bounds a detached Docker exec.
DUPLEX = r"""
exec 4<&0 || exit 70
/bin/cat <&4 >&3 &
tx=$!
/bin/cat <&3 &
rx=$!
cleanup() {
    kill "$tx" "$rx" 2>/dev/null || :
    wait "$tx" "$rx" 2>/dev/null || :
}
trap cleanup EXIT
trap 'exit 71' HUP INT TERM
wait -n
exit $?
"""
SCRIPTS = {
    "postgres": "exec 3<>/dev/tcp/127.0.0.1/5432 || exit 69\n" + DUPLEX,
    "neo4j": "exec 3<>/dev/tcp/127.0.0.1/7687 || exit 69\n" + DUPLEX,
}


class RelayError(RuntimeError):
    pass


def exec_args(name, identifier):
    if name not in SCRIPTS or not re.fullmatch("[a-f0-9]{64}", identifier):
        raise RelayError("unverified_target")
    return ["exec", "-i", "--user", "65534:65534", identifier,
            "/usr/bin/timeout", "--kill-after=3s", f"{MAX_SECONDS}s",
            "/bin/bash", "--noprofile", "--norc", "-p", "-c", SCRIPTS[name]]


async def copy(reader, writer):
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def bridge(client, peer, process, stop):
    upload = asyncio.create_task(copy(client, process.stdin))
    download = asyncio.create_task(copy(process.stdout, peer))
    stopping = asyncio.create_task(stop.wait())
    tasks = (upload, download, stopping)
    try:
        done, _ = await asyncio.wait(tasks, timeout=MAX_SECONDS + 5, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            raise RelayError("session_timeout")
        if stopping not in done:
            for task in done:
                task.result()
    finally:
        upload.cancel()
        stopping.cancel()
        process.stdin.close()
        try:
            # Closing the CLI input ends the in-container writer. Drain the
            # last output too, so waiting for the CLI cannot fill a pipe.
            async with asyncio.timeout(6):
                await download
                if await process.wait() != 0:
                    raise RelayError("exec_failed")
        finally:
            download.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 4)
                raise RelayError("exec_cleanup_failed")


async def probe(name):
    # PostgreSQL SSLRequest or Bolt 4.4 handshake only. No login or query.
    if name == "postgres":
        request, replies = bytes.fromhex("0000000804d2162f"), (b"N", b"S")
    else:
        request = bytes.fromhex("6060b01700000404") + bytes(12)
        replies = (bytes.fromhex("00000404"),)
    async with asyncio.timeout(12):
        stream, client = await asyncio.open_connection(LOOPBACK, PORTS[name])
        try:
            client.write(request)
            await client.drain()
            if await stream.readexactly(len(replies[0])) not in replies:
                raise RelayError("protocol_probe_failed")
        finally:
            client.close()
            await client.wait_closed()


def control(loop, stop, failed):
    # os.read avoids a buffered stdin lock during exceptional interpreter exit.
    try:
        if os.read(sys.stdin.fileno(), 1):
            loop.call_soon_threadsafe(failed.set)
    except (OSError, ValueError):
        loop.call_soon_threadsafe(failed.set)
    finally:
        if not loop.is_closed():
            loop.call_soon_threadsafe(stop.set)


class Listeners:
    def __init__(self, ids, command, env, cwd):
        if set(ids) != set(PORTS) or len(set(ids.values())) != len(PORTS):
            raise RelayError("unexpected_containers")
        self.commands = {key: [*command, *exec_args(key, value)] for key, value in ids.items()}
        self.cwd, self.env = cwd, env
        self.stop = asyncio.Event()
        self.failed = asyncio.Event()
        self.active = set()
        self.count = 0

    def accept(self, name, reader, writer):
        if self.stop.is_set() or len(self.active) >= MAX_ACTIVE or self.count >= MAX_CONNECTIONS:
            writer.close()
            if not self.stop.is_set():
                self.failed.set()
                self.stop.set()
            return
        self.count += 1
        task = asyncio.create_task(self.session(name, reader, writer))
        self.active.add(task)
        task.add_done_callback(self.active.discard)

    async def session(self, name, reader, writer):
        try:
            process = await asyncio.create_subprocess_exec(
                *self.commands[name], cwd=self.cwd, env=self.env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await bridge(reader, writer, process, self.stop)
        except Exception:
            self.failed.set()
            self.stop.set()
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except (OSError, TimeoutError):
                writer.transport.abort()

    async def bind(self, name):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((LOOPBACK, PORTS[name]))
            sock.setblocking(False)
            return await asyncio.start_server(lambda r, w: self.accept(name, r, w), sock=sock)
        except BaseException:
            sock.close()
            raise

    async def serve(self):
        servers = []
        try:
            for name in PORTS:
                servers.append(await self.bind(name))
            for name in PORTS:
                await probe(name)
            # Account for startup probe exits before granting readiness.
            if self.active:
                await asyncio.wait_for(asyncio.gather(*self.active), 15)
            if self.failed.is_set():
                raise RelayError("probe_exit_failed")
            print('{"status":"relay_ready"}', flush=True)
            threading.Thread(target=control, args=(asyncio.get_running_loop(), self.stop, self.failed),
                             daemon=True).start()
            while not self.stop.is_set():
                try:
                    await asyncio.wait_for(self.stop.wait(), 30)
                except TimeoutError:
                    for name in PORTS:
                        await probe(name)
        finally:
            self.stop.set()
            for server in servers:
                server.close()
            if self.active:
                await asyncio.wait_for(asyncio.gather(*self.active), 16)
            for server in servers:
                await asyncio.wait_for(server.wait_closed(), 3)
        if self.failed.is_set():
            raise RelayError("unexpected_relay_exit")


def run(ids, command, env, cwd):
    asyncio.run(Listeners(ids, command, env, cwd).serve())
