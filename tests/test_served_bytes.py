"""The distribution file server counts the bytes it sends to each client IP."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "python", ROOT / "dashboard"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
import server
from served_bytes import ServedBytes


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


async def get(app, path, client="10.0.0.7", range_header=None, send_hook=None):
    """Drive the ASGI app once; return (status, body bytes received)."""
    sent, received = [], False
    headers = [(b"range", range_header.encode())] if range_header else []

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        if send_hook:
            await send_hook(message)
        sent.append(message)

    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": "GET", "scheme": "http", "path": path,
               "raw_path": path.encode(), "query_string": b"", "root_path": "",
               "headers": headers, "client": (client, 1), "server": ("test", 80)},
              receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


class ServedBytesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="bopos-served-")
        self.addCleanup(self.tmp.cleanup)
        slot = Path(self.tmp.name) / "slot"
        slot.mkdir()
        (slot / "big.bin").write_bytes(b"x" * 200_000)   # > one 64 KiB chunk
        (slot / ".secret").write_text("private")
        self.clock = Clock()
        self.served = ServedBytes(clock=self.clock)
        self.app = FastAPI()
        self.app.mount("/assets", server.DistributionStaticFiles(
            directory=self.tmp.name, served=self.served))

    def test_full_get_counts_every_body_byte_under_the_client_ip(self):
        status, body = asyncio.run(get(self.app, "/assets/slot/big.bin"))
        self.assertEqual((status, len(body)), (200, 200_000))
        self.assertEqual(self.served.snapshot("10.0.0.7")["bytes"], 200_000)
        self.assertEqual(self.served.snapshot("10.0.0.8"),
                         {"bytes": 0, "last_at": None})

    def test_range_get_counts_only_the_slice_sent(self):
        status, body = asyncio.run(get(self.app, "/assets/slot/big.bin",
                                       range_header="bytes=150000-"))
        self.assertEqual((status, len(body)), (206, 50_000))
        self.assertEqual(self.served.snapshot("10.0.0.7")["bytes"], 50_000)

    def test_clients_count_apart_and_reset_forgets_one(self):
        asyncio.run(get(self.app, "/assets/slot/big.bin", client="10.0.0.7"))
        asyncio.run(get(self.app, "/assets/slot/big.bin", client="10.0.0.8",
                        range_header="bytes=0-9"))
        self.assertEqual(self.served.snapshot("10.0.0.8")["bytes"], 10)
        self.served.reset("10.0.0.7")
        self.assertEqual(self.served.snapshot("10.0.0.7"),
                         {"bytes": 0, "last_at": None})
        self.assertEqual(self.served.snapshot("10.0.0.8")["bytes"], 10)

    def test_last_activity_moves_with_each_response(self):
        self.clock.now = 100.0
        asyncio.run(get(self.app, "/assets/slot/big.bin"))
        self.assertEqual(self.served.snapshot("10.0.0.7")["last_at"], 100.0)
        self.clock.now = 130.0
        asyncio.run(get(self.app, "/assets/slot/big.bin", range_header="bytes=0-0"))
        self.assertEqual(self.served.snapshot("10.0.0.7")["last_at"], 130.0)

    def test_refused_dotfile_and_missing_file_count_nothing(self):
        for path in ("/assets/slot/.secret", "/assets/slot/nope.bin"):
            status, _ = asyncio.run(get(self.app, path))
            self.assertEqual(status, 404)
        self.assertEqual(self.served.snapshot("10.0.0.7"),
                         {"bytes": 0, "last_at": None})

    def test_unwired_static_files_still_serve(self):
        app = FastAPI()
        app.mount("/assets", server.DistributionStaticFiles(directory=self.tmp.name))
        self.assertEqual(asyncio.run(get(app, "/assets/slot/big.bin"))[0], 200)

    def test_asset_fence_aborts_backpressured_response_and_refuses_more(self):
        app = FastAPI()
        app.mount("/assets", server.DistributionStaticFiles(
            directory=self.tmp.name, served=self.served, asset_gate=True))
        # Patch downloads share counters but are outside the asset fence.
        app.mount("/patches", server.DistributionStaticFiles(
            directory=self.tmp.name, served=self.served))

        async def scenario():
            entered = asyncio.Event()

            async def blocked_send(message):
                if message["type"] == "http.response.body":
                    entered.set()
                    await asyncio.Event().wait()

            request = asyncio.create_task(get(
                app, "/assets/slot/big.bin", send_hook=blocked_send))
            await entered.wait()
            self.assertTrue(self.served.busy("10.0.0.7"))
            # A body queued behind backpressure is not served-byte progress.
            self.assertEqual(self.served.snapshot("10.0.0.7")["bytes"], 0)
            self.served.block("10.0.0.7")
            await request
            self.assertFalse(self.served.busy("10.0.0.7"))
            self.assertEqual((await get(app, "/assets/slot/big.bin"))[0], 409)
            self.assertEqual((await get(app, "/patches/slot/big.bin"))[0], 200)
            self.assertTrue(self.served.open("10.0.0.7"))
            self.assertEqual((await get(app, "/assets/slot/big.bin"))[0], 200)

        asyncio.run(scenario())


class ManifestActivityTests(unittest.TestCase):
    def test_manifest_requests_register_activity_without_bytes(self):
        with tempfile.TemporaryDirectory(prefix="bopos-served-") as tmp:
            root = Path(tmp)
            (root / "assets" / "slot").mkdir(parents=True)
            (root / "assets" / "slot" / "a.txt").write_text("hello")
            (root / "patches").mkdir()
            argv = ["server.py", "--data-dir", tmp, "--assets-dir", str(root / "assets"),
                    "--patches-dir", str(root / "patches")]
            with mock.patch.object(sys, "argv", argv):
                app = server.create_app(server.parse_args())
            served = next(r for r in app.routes if getattr(r, "path", "") == "/assets"
                          ).app.served
            status, body = asyncio.run(get(app, "/assets/slot/.manifest.json"))
            self.assertEqual(status, 200)
            snap = served.snapshot("10.0.0.7")
            self.assertEqual(snap["bytes"], 0)
            self.assertIsNotNone(snap["last_at"])
            self.assertEqual(asyncio.run(get(app, "/assets/missing/.manifest.json",
                                             client="10.0.0.9"))[0], 404)
            self.assertIsNone(served.snapshot("10.0.0.9")["last_at"])
            served.block("10.0.0.7")
            self.assertEqual(asyncio.run(get(
                app, "/assets/slot/.manifest.json"))[0], 409)
            self.assertEqual(asyncio.run(get(
                app, "/assets/slot/a.txt"))[0], 409)


if __name__ == "__main__":
    unittest.main()
