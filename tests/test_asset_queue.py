"""The asset-send queue: turns, skips, outcomes, stalls, cancel, retry."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "python", ROOT / "dashboard"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
import asset_queue
from asset_queue import AssetQueue
from served_bytes import ServedBytes

SLOT, FP, MB = "kc", "fp-new", 1_000_000
ITEM = {"name": SLOT, "fingerprint": FP, "bytes": 300 * MB}


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def device(n, **extra):
    return dict({"uid": f"u{n}", "id": n, "ip": f"10.0.0.{n}", "online": True,
                 "assets": [], "fetch": {}}, **extra)


class FakeOsc:
    def __init__(self, state):
        self.state, self.calls, self.result, self.matches = state, [], True, False

    def fetch(self, uid, uri, slot, fingerprint):
        self.calls.append((uid, uri, slot, fingerprint))
        if self.result:
            self.state.devices[uid].setdefault("fetch", {})[slot] = "sent"
        return self.result

    def fetch_matches(self, uid, slot, fingerprint):
        return self.matches


class QueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = Clock()
        self.served = ServedBytes(clock=self.clock)
        self.state = SimpleNamespace(devices={f"u{n}": device(n) for n in (1, 2, 3)})
        self.osc = FakeOsc(self.state)
        self.published = []
        self.limit = 1
        self.refused = {}

        async def publish(snapshot):
            self.published.append(snapshot)

        self.queue = AssetQueue(self.state, self.osc, self.served, publish,
                                lambda uid: self.refused.get(uid),
                                lambda: self.limit, clock=self.clock)

    def add(self, *uids, item=ITEM):
        self.queue.enqueue(list(uids), item, {u: "http://dash:5580" for u in uids})

    def states(self):
        return {j["uid"]: j["state"] for j in self.queue.jobs}

    def finish(self, uid, phase="ok"):
        self.state.devices[uid]["fetch"][SLOT] = phase
        if phase == "ok":
            self.state.devices[uid].setdefault("distribution", {})[SLOT] = FP

    async def test_one_job_runs_at_a_time_by_default(self):
        self.add("u1", "u2", "u3")
        await self.queue.tick()
        self.assertEqual(self.states(), {"u1": "running", "u2": "waiting", "u3": "waiting"})
        self.assertEqual(len(self.osc.calls), 1)
        self.finish("u1")
        await self.queue.tick()
        self.assertEqual(self.states(), {"u1": "done", "u2": "running", "u3": "waiting"})

    async def test_up_to_n_run_at_once_and_n_is_clamped(self):
        self.add("u1", "u2", "u3")
        self.limit = 2
        await self.queue.tick()
        self.assertEqual(sorted(self.states().values()), ["running", "running", "waiting"])
        self.limit = 99
        self.assertEqual(self.queue.snapshot()["concurrency"], 4)
        self.limit = 0
        self.assertEqual(self.queue.snapshot()["concurrency"], 1)

    async def test_a_device_never_runs_two_jobs(self):
        self.add("u1")
        self.queue.enqueue(["u1"], dict(ITEM, name="other"), {"u1": "http://d"})
        self.limit = 4
        await self.queue.tick()
        self.assertEqual([j["state"] for j in self.queue.jobs], ["running", "waiting"])

    async def test_same_device_and_slot_is_not_queued_twice(self):
        self.add("u1")
        self.add("u1")
        self.assertEqual(len(self.queue.jobs), 1)

    async def test_skips_offline_unassigned_and_current_without_using_a_turn(self):
        self.state.devices["u1"]["online"] = False
        self.refused["u1"] = "offline"
        self.state.devices["u2"]["assets"] = [{"name": SLOT, "fingerprint": FP}]
        self.add("u1", "u2", "u3")
        await self.queue.tick()
        self.assertEqual(self.states(), {"u1": "skipped", "u2": "skipped", "u3": "running"})
        reasons = {j["uid"]: j["reason"] for j in self.queue.jobs}
        self.assertEqual((reasons["u1"], reasons["u2"]), ("offline", "already current"))
        self.assertEqual([c[0] for c in self.osc.calls], ["u3"])

    async def test_stale_device_is_sent_and_its_total_is_unknown(self):
        self.state.devices["u1"]["assets"] = [{"name": SLOT, "fingerprint": "old"}]
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")
        self.assertIsNone(self.queue.jobs[0]["bytes_total"])

    async def test_total_is_the_slot_size_only_when_the_slot_is_absent(self):
        self.state.devices["u2"]["assets"] = None   # inventory unknown
        self.limit = 4
        self.add("u1", "u2")
        await self.queue.tick()
        totals = {j["uid"]: j["bytes_total"] for j in self.queue.jobs}
        self.assertEqual(totals, {"u1": 300 * MB, "u2": None})

    async def test_missing_ip_reports_the_missing_address(self):
        self.state.devices["u1"].pop("ip")
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertEqual(self.queue.jobs[0]["error"], "The device has no IP address.")
        self.assertEqual(self.osc.calls, [])

    async def test_unresolved_fetch_refusal_explains_restart_before_retry(self):
        self.osc.result = False
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertEqual(self.queue.jobs[0]["error"],
                         "An earlier fetch on this device is unresolved. "
                         "Restart the dashboard before retrying.")

    async def test_fetch_goes_to_the_slots_manifest_url(self):
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.osc.calls[0][1], "http://dash:5580/assets/kc/.manifest.json")

    async def test_bytes_sent_follow_the_served_count_and_reset_per_job(self):
        self.served.add("10.0.0.1", 99)   # left over from an earlier job
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["bytes_sent"], 0)
        self.served.add("10.0.0.1", 50 * MB)
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["bytes_sent"], 50 * MB)
        self.assertEqual(self.published[-1]["jobs"][0]["bytes_sent"], 50 * MB)

    async def test_time_splits_into_flowing_and_quiet_seconds(self):
        self.add("u1")
        await self.queue.tick()                       # launched at t=1000
        job = self.queue.jobs[0]
        self.assertEqual((job["flowing_s"], job["quiet_s"]), (0, 0))
        self.clock.now += 30                          # checking files: no bytes
        await self.queue.tick()
        self.served.add("10.0.0.1", 10 * MB)
        self.clock.now += 20                          # bytes arrived
        await self.queue.tick()
        with self.assertLogs("bopos.dashboard", "INFO") as logs:
            self.served._transfers["10.0.0.1"] = {object()}   # a response still open
            self.clock.now += 5
            await self.queue.tick()
            self.served._transfers["10.0.0.1"] = set()
            self.clock.now += 7                       # verifying after the last byte
            self.finish("u1")
            await self.queue.tick()
        self.assertEqual(job["state"], "done")
        self.assertEqual((job["flowing_s"], job["quiet_s"]), (25, 37))
        self.assertEqual(self.published[-1]["jobs"][0]["quiet_s"], 37)
        self.assertIn("25s flowing, 37s quiet", logs.output[-1])

    async def test_a_job_not_yet_started_has_no_timing(self):
        self.add("u1", "u2")
        await self.queue.tick()
        self.assertIsNone(self.queue.jobs[1]["flowing_s"])

    async def test_unchanged_queue_publishes_nothing(self):
        self.add("u1")
        await self.queue.tick()
        count = len(self.published)
        await self.queue.tick()
        self.assertEqual(len(self.published), count)

    async def test_error_timeout_and_offline_fail_the_job_and_the_queue_moves_on(self):
        self.add("u1", "u2", "u3")
        await self.queue.tick()
        self.finish("u1", "err")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertEqual(self.queue.jobs[1]["state"], "running")
        self.finish("u2", "timeout")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[1]["state"], "running")
        self.clock.now += 200
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[1]["state"], "failed")
        self.state.devices["u3"]["online"] = False
        self.clock.now += 200
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[2]["state"], "failed")
        self.assertIn("offline", self.queue.jobs[2]["error"])

    async def test_stall_is_measured_from_the_last_activity(self):
        self.add("u1")
        await self.queue.tick()
        self.clock.now += 100
        self.served.add("10.0.0.1", 10)        # activity at +100
        await self.queue.tick()
        self.clock.now += 100                   # 200 after start, 100 after activity
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")
        self.clock.now += 40
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.assertIn("No data", self.queue.jobs[0]["error"])

    async def test_phase_change_counts_as_activity(self):
        self.add("u1")
        await self.queue.tick()
        self.clock.now += 100
        self.state.devices["u1"]["fetch"][SLOT] = "fetching"
        await self.queue.tick()
        self.clock.now += 100
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")

    async def test_hashing_allowance_before_the_first_byte(self):
        item = dict(ITEM, bytes=4_000_000_000)    # 4 GB: +240 s to hash
        self.add("u1", item=item)
        await self.queue.tick()
        self.clock.now += 200
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")
        self.clock.now += 161
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")

    async def test_stall_applies_per_job_not_to_the_queue(self):
        self.limit = 2
        self.add("u1", "u2")
        await self.queue.tick()
        for _ in range(3):
            self.clock.now += 50
            self.served.add("10.0.0.2", 1)
            await self.queue.tick()
        self.assertEqual(self.states(), {"u1": "failed", "u2": "running"})

    async def test_late_ok_turns_a_failed_job_done(self):
        self.add("u1", "u2")
        await self.queue.tick()
        self.clock.now += 200
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.finish("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "done")
        self.assertIsNone(self.queue.jobs[0]["error"])

    async def test_late_ok_does_not_revive_a_job_that_never_started(self):
        self.osc.result = False
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")
        self.state.devices["u1"]["fetch"][SLOT] = "ok"
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "failed")

    async def test_a_transfer_already_in_flight_with_the_same_bytes_is_followed(self):
        self.osc.result, self.osc.matches = False, True
        self.state.devices["u1"]["fetch"][SLOT] = "fetching"
        self.add("u1")
        await self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["state"], "running")

    async def test_cancel_removes_waiting_jobs_and_the_running_one_finishes(self):
        self.add("u1", "u2", "u3")
        await self.queue.tick()
        self.queue.cancel_remaining()
        self.assertEqual(self.states(), {"u1": "running"})
        self.finish("u1")
        await self.queue.tick()
        self.assertEqual(self.states(), {"u1": "done"})
        self.assertEqual(len(self.osc.calls), 1)
        self.assertTrue(self.queue.snapshot()["finished"])

    async def test_retry_puts_a_failed_job_back_at_the_end_and_only_failed_ones(self):
        self.add("u1", "u2")
        await self.queue.tick()
        self.assertFalse(self.queue.retry(self.queue.jobs[0]["id"]))   # running
        self.finish("u1", "err")
        await self.queue.tick()
        self.assertTrue(self.queue.retry(self.queue.jobs[0]["id"]))
        self.assertEqual([(j["uid"], j["state"]) for j in self.queue.jobs],
                         [("u2", "running"), ("u1", "waiting")])
        self.finish("u2")
        await self.queue.tick()
        self.assertEqual(self.states()["u1"], "running")
        self.assertEqual(len(self.osc.calls), 3)

    async def test_dismiss_refuses_while_active_and_clears_when_finished(self):
        self.add("u1")
        await self.queue.tick()
        self.assertFalse(self.queue.dismiss())
        self.finish("u1")
        await self.queue.tick()
        self.assertTrue(self.queue.dismiss())
        self.assertEqual(self.queue.snapshot()["jobs"], [])

    async def test_a_send_after_a_finished_queue_starts_a_fresh_one(self):
        self.add("u1")
        await self.queue.tick()
        self.finish("u1")
        await self.queue.tick()
        self.add("u2")
        self.assertEqual([j["uid"] for j in self.queue.jobs], ["u2"])

    async def test_snapshot_shape(self):
        self.add("u1")
        snap = self.queue.snapshot()
        self.assertEqual(set(snap), {"jobs", "running", "finished", "concurrency"})
        self.assertEqual(set(snap["jobs"][0]), set(asset_queue.PUBLIC_FIELDS))
        self.assertTrue(snap["running"] and not snap["finished"])


class DashboardAssetSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import server
        self.tmp = tempfile.TemporaryDirectory(prefix="bopos-aq-")
        root = Path(self.tmp.name)
        (root / "assets" / SLOT).mkdir(parents=True)
        (root / "assets" / SLOT / "a.bin").write_bytes(b"x" * 10)
        (root / "patches").mkdir()
        argv = ["server.py", "--data-dir", self.tmp.name, "--assets-dir", str(root / "assets"),
                "--patches-dir", str(root / "patches"), "--public-url", "http://dash:5580"]
        with mock.patch.object(sys, "argv", argv):
            self.dash = server.Dashboard(server.parse_args())
        self.addCleanup(self.tmp.cleanup)
        self.errors = []
        self.dash.ws_error = mock.AsyncMock(
            side_effect=lambda ws, message: self.errors.append(message))
        for n in (1, 2):
            self.dash.state.devices[f"u{n}"] = device(n, hostname=f"box{n}")
        self.dash.selector = lambda uid: {"u1": 1, "u2": 2}.get(uid)   # assigned seats
        self.dash.broadcast = mock.AsyncMock()
        self.catalog = await self.dash.catalog()

    async def send(self, uid, **data):
        await self.dash.send_asset(uid, SLOT, data, self.catalog, None)

    async def test_all_queues_every_eligible_device_and_none_for_virtual_or_offline(self):
        self.dash.state.devices["v"] = device(9, virtual=True)
        self.dash.state.devices["u2"]["online"] = False
        await self.send("all")
        self.assertEqual([j["uid"] for j in self.dash.asset_queue.jobs], ["u1"])
        self.assertEqual(self.errors, [])

    async def test_single_ineligible_device_is_refused(self):
        self.dash.state.devices["u2"]["online"] = False
        await self.send("u2")
        self.assertEqual(self.dash.asset_queue.jobs, [])
        self.assertIn("one online, assigned", self.errors[0])

    async def test_active_slot_needs_one_confirmation_naming_the_devices(self):
        for uid in ("u1", "u2"):
            self.dash.state.devices[uid]["active_asset_slots"] = [SLOT]
        await self.send("all")
        self.assertEqual(self.dash.asset_queue.jobs, [])
        self.assertIn("box1, box2", self.errors[0])
        await self.send("all", confirmed_active=True)
        self.assertEqual(len(self.dash.asset_queue.jobs), 2)

    async def test_active_slot_on_a_current_device_needs_no_confirmation(self):
        current = [{"name": SLOT, "fingerprint": self.catalog["assets"][0]["fingerprint"]}]
        self.dash.state.devices["u1"].update(active_asset_slots=[SLOT], assets=current)
        await self.send("u1")
        self.assertEqual(self.errors, [])
        self.assertEqual(len(self.dash.asset_queue.jobs), 1)

    async def test_unknown_slot_is_refused(self):
        await self.dash.send_asset("u1", "nope", {}, self.catalog, None)
        self.assertIn("not in the host catalog", self.errors[0])

    async def test_concurrency_setting_is_validated_persisted_and_published(self):
        handler = self.dash._ws_set_asset_send_concurrency
        for bad in (0, 5, "2", True, None):
            await handler("set_asset_send_concurrency", {"value": bad}, None)
        self.assertEqual(len(self.errors), 5)
        self.assertEqual(self.dash.state.data["asset_send_concurrency"], 1)
        await handler("set_asset_send_concurrency", {"value": 3}, None)
        self.assertEqual(self.dash.state.data["asset_send_concurrency"], 3)
        self.assertEqual(self.dash.state.durable()["asset_send_concurrency"], 3)
        self.assertEqual(self.dash.asset_queue.snapshot()["concurrency"], 3)


if __name__ == "__main__":
    unittest.main()
