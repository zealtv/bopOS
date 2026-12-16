"""Controlled-time asset transfers through the real OSC bridge and HTTP fence."""
import asyncio
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "python", ROOT / "dashboard", ROOT / "tests"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
from test_asset_queue import Clock, device, ITEM, SLOT, FP
from asset_queue import AssetQueue
from served_bytes import ServedBytes
import osc_bridge
from osc_bridge import OSCBridge


class AssetLivenessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = Clock()
        self.time_patch = mock.patch.object(
            osc_bridge, "time", SimpleNamespace(monotonic=self.clock, time=time.time))
        self.time_patch.start()
        self.addCleanup(self.time_patch.stop)
        self.state = SimpleNamespace(devices={f"u{n}": device(n) for n in (1, 2)},
                                     data={}, save_debounced=mock.Mock())
        self.bridge = OSCBridge(self.state, mock.Mock(), 0, 0, "192.0.2.255")
        self.bridge._send_to = mock.Mock()
        self.bridge.request_assets = mock.Mock()
        self.addCleanup(self.bridge.close)
        self.served = ServedBytes(self.clock)
        self.queue = AssetQueue(self.state, self.bridge, self.served,
                                mock.AsyncMock(), lambda uid: None, clock=self.clock)
        self.queue.enqueue(["u1", "u2"], ITEM, {u: "http://host" for u in ("u1", "u2")})
        await self.queue.tick()
        self.record = self.bridge.fetch_pending[SLOT][0]
        self.ip = self.state.devices["u1"]["ip"]

    def phases(self):
        return [j["state"] for j in self.queue.jobs]

    def reply(self, phase):
        self.bridge._handle_fetch_progress([SLOT, phase], self.ip)

    async def test_bytes_keep_generation_and_capacity_beyond_1800_even_offline(self):
        self.reply("fetching")
        for step in range(40):
            self.clock.now += 60
            self.served.add(self.ip, 100)
            self.bridge._expire_fetch(SLOT, self.record)
            self.assertTrue(self.bridge.fetch_matches("u1", SLOT, FP))
            if step == 10:
                self.state.devices["u1"]["fetch"][SLOT] = "timeout"
            self.state.devices["u1"]["online"] = False
            self.bridge.strand_device_fetches("u1")
            await self.queue.tick()
            self.assertEqual(self.phases(), ["running", "waiting"])
            self.assertEqual(self.record["phase"], "fetching")
        self.bridge._handle_fetched([SLOT, "ok"], self.ip)
        await self.queue.tick()
        self.assertEqual(self.phases(), ["done", "running"])
        self.assertEqual(self.state.devices["u1"]["distribution"][SLOT], FP)

    async def test_six_gb_checking_gets_sixty_seconds_per_gb_then_expires(self):
        self.queue.jobs[0]["slot_bytes"] = 6_000_000_000
        self.clock.now += 400  # slow checking exceeds the old 270 s allowance
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        self.clock.now += 80
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        self.clock.now += 1
        await self.queue.tick()
        self.assertEqual(self.phases(), ["failed", "running"])

    async def test_certified_receipt_immediately_drains_lingering_response(self):
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_send():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                await release.wait()

        response = asyncio.create_task(self.served.transfer(self.ip, slow_send))

        async def cleanup():
            release.set()
            self.served.block(self.ip)
            await response

        self.addAsyncCleanup(cleanup)
        await entered.wait()
        self.bridge._handle_fetched([SLOT, "ok"], self.ip)
        await self.queue.tick()  # no fake-time advance: do not wait the allowance
        self.assertFalse(self.served.allowed(self.ip))
        await cancelled.wait()
        self.assertEqual(self.phases(), ["running", "waiting"])
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        release.set()
        await response
        await self.queue.tick()
        self.assertEqual(self.phases(), ["done", "running"])
        self.assertIsNone(self.queue.jobs[0]["error"])

    async def test_silent_node_is_fenced_and_queue_advances_with_barrier(self):
        self.clock.now += 200
        await self.queue.tick()
        self.assertEqual(self.phases(), ["failed", "running"])
        self.assertFalse(self.served.allowed(self.ip))
        self.assertEqual(self.record["phase"], "expired")
        self.assertFalse(self.bridge.fetch("u1", "http://host", SLOT, "new"))
        self.assertFalse(self.bridge.fetch("u1", "http://host", "other", "new"))
        self.reply("fetching")
        self.assertEqual(self.record["phase"], "expired")

    async def test_stall_drains_http_before_releasing_capacity(self):
        self.assertTrue(hasattr(self.served, "transfer"))
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_send():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
                await release.wait()

        response = asyncio.create_task(self.served.transfer(self.ip, slow_send))
        await entered.wait()
        self.served.add(self.ip, 1)
        self.clock.now += 139
        await self.queue.tick()
        await cancelled.wait()
        self.assertEqual(self.phases(), ["running", "waiting"])
        self.assertFalse(self.served.allowed(self.ip))
        self.assertTrue(self.served.busy(self.ip))
        self.assertFalse(self.served.open(self.ip))
        await self.queue.tick()  # repeated ticks must not interrupt cleanup
        self.assertEqual(self.phases(), ["running", "waiting"])
        release.set()
        await response
        await self.queue.tick()
        self.assertEqual(self.phases(), ["failed", "running"])

    async def test_late_terminal_is_attributed_but_old_inventory_cannot_finish_job(self):
        d = self.state.devices["u1"]
        d["assets"] = [{"name": SLOT, "fingerprint": FP}]
        self.clock.now += 200
        await self.queue.tick()
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertNotIn(SLOT, d.get("distribution", {}))
        self.bridge._expire_fetch(SLOT, self.record)
        self.bridge._handle_fetched([SLOT, "ok"], self.ip)
        self.bridge.request_assets.assert_called_with("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "done")
        self.assertEqual(d["distribution"][SLOT], FP)

    async def test_retry_cannot_reopen_http_until_old_terminal(self):
        self.queue.cancel_remaining()
        self.clock.now += 200
        await self.queue.tick()
        self.queue.cancel_remaining()
        self.assertTrue(self.queue.retry(self.queue.jobs[0]["id"]))
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertFalse(self.served.allowed(self.ip))
        self.bridge._handle_fetched([SLOT, "err"], self.ip)
        self.assertTrue(self.queue.retry(self.queue.jobs[0]["id"]))
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")
        self.assertTrue(self.served.allowed(self.ip))
        self.bridge._handle_fetched([SLOT, "ok"], self.ip)
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "done")

    async def test_ok_with_wrong_fingerprint_or_generation_is_not_success(self):
        d = self.state.devices["u1"]
        d["fetch"][SLOT] = "ok"
        d["distribution"] = {SLOT: "old"}
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        d["distribution"][SLOT] = FP
        d["fetch_serial"] = {SLOT: self.record["serial"] - 1}
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])

    async def test_initial_hashing_allowance_and_manifest_contact_are_bounded(self):
        job = self.queue.jobs[0]
        job["slot_bytes"] = 6_000_000_000
        self.reply("fetching")
        await self.queue.tick()
        self.clock.now += 250
        self.served.touch(self.ip)
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        self.clock.now += 481
        await self.queue.tick()
        self.assertEqual(self.phases(), ["failed", "running"])
        self.assertEqual(self.record["phase"], "expired")

    async def test_file_checking_after_bytes_has_the_same_bounded_allowance(self):
        self.queue.jobs[0]["slot_bytes"] = 6_000_000_000
        self.served.add(self.ip, 100)
        self.clock.now += 480
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])
        self.clock.now += 1
        await self.queue.tick()
        self.assertEqual(self.phases(), ["failed", "running"])

    async def test_unknown_ip_cannot_acknowledge_or_finish_an_asset(self):
        self.bridge._handle_fetch_progress([SLOT, "queued"], "192.0.2.99")
        self.assertEqual(self.record["phase"], "sent")
        self.bridge._handle_fetched([SLOT, "ok"], "192.0.2.99")
        self.assertIn(self.record, self.bridge.fetch_pending[SLOT])
        await self.queue.tick()
        self.assertEqual(self.phases(), ["running", "waiting"])


if __name__ == "__main__":
    unittest.main()
