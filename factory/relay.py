"""Bounded TLS tunnel for the trusted, network-less provider container."""
import asyncio
import base64
import ipaddress
import json
import socket
import threading
import time
from contextlib import contextmanager


# Claude gets no token endpoint: a renewed login could not be stored read-only.
HOSTS = {"codex": ("chatgpt.com:443", "auth.openai.com:443"),
         "claude": ("api.anthropic.com:443",)}
# Claude resends the whole history with each request. 64 commands of 64 KiB add up to 130 MiB.
BUDGETS = {"codex": 64 * 1024**2, "claude": 256 * 1024**2}


async def connect(target, provider="codex"):
    if target not in HOSTS[provider]:
        raise ValueError("Provider endpoint denied")
    addresses = await asyncio.get_running_loop().getaddrinfo(
        target.split(":")[0], 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
    ip = addresses[0][4][0]
    if not ipaddress.ip_address(ip).is_global:
        raise ValueError("Private provider destination")
    return await asyncio.open_connection(ip, 443)


async def serve(reader, writer, ready, provider="codex", received=lambda: None):
    peers = {}
    tasks = set()
    budget = BUDGETS[provider]

    async def send(*message):
        writer.write(json.dumps(message).encode() + b"\n")
        await writer.drain()

    async def receive(key, stream):
        nonlocal budget
        try:
            while block := await stream.read(32768):
                received()
                budget -= len(block)
                if budget < 0:
                    break
                await send(key, "data", base64.b64encode(block).decode())
        except OSError:
            pass
        finally:
            if key in peers:
                peers.pop(key).close()
                await send(key, "close")

    try:
        if await reader.readline() != b'[0,"listening"]\n':
            raise ValueError("Provider proxy unavailable")
        ready.set()
        while line := await reader.readline():
            key, op, *args = json.loads(line)
            if type(key) is not int or not 1 <= key <= 512 or budget < 0:
                raise ValueError("Tunnel limit")
            if op == "open" and key not in peers and len(peers) < 12:
                try:
                    remote, peer = await asyncio.wait_for(connect(args[0], provider), 8)
                except (ValueError, OSError):
                    await send(key, "close")
                    continue
                peers[key] = peer
                await send(key, "ready")
                task = asyncio.create_task(receive(key, remote))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            elif op == "data" and key in peers:
                data = base64.b64decode(args[0], validate=True)
                budget -= len(data)
                peers[key].write(data)
                await peers[key].drain()
            elif op == "close" and key in peers:
                peers.pop(key).close()
    finally:
        for peer in peers.values():
            peer.close()
        for task in tasks:
            task.cancel()


@contextmanager
def tunnel(cid, provider="codex"):
    """Yield a function that returns the time of the last data from the provider."""
    ready, stop = threading.Event(), threading.Event()
    last = [time.monotonic()]

    def received():
        last[0] = time.monotonic()

    async def run():
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-i", cid, "node", "/opt/relay.mjs", provider,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=131072)
        try:
            task = asyncio.create_task(serve(proc.stdout, proc.stdin, ready, provider, received))
            while not stop.is_set() and not task.done():
                await asyncio.sleep(.2)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            proc.stdin.close()
            if proc.returncode is None:
                proc.kill()
            await proc.wait()

    thread = threading.Thread(target=asyncio.run, args=(run(),), daemon=True)
    thread.start()
    try:
        if not ready.wait(10):
            raise RuntimeError("Trusted provider relay unavailable")
        yield lambda: last[0]
    finally:
        stop.set()
        thread.join(timeout=3)
