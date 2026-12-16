#!/usr/bin/env python3
"""Regressions for safe retry generations in dashboard fetch bookkeeping."""

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))

import osc_bridge  # noqa: E402
import server  # noqa: E402
from state import patch_badge  # noqa: E402


UID = "02:53:49:4d:00:01"
SLOT = "patch:alpha"


class State:
    def __init__(self):
        self.devices = {
            UID: {
                "uid": UID,
                "id": 4,
                "ip": "192.0.2.4",
                "online": True,
                "fetch": {},
                "distribution": {},
            }
        }
        self.data = {}
        self.saved = 0

    def save_debounced(self):
        self.saved += 1


class FetchGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = State()
        self.events = []
        self.bridge = osc_bridge.OSCBridge(
            self.state,
            lambda kind, data=None: self.events.append((kind, data)),
            15550,
            16660,
            "192.0.2.255",
        )
        self.bridge.send_physical = mock.Mock()
        self.bridge._send_to = mock.Mock(return_value=True)

    def fetch_sends(self):
        """Fetch datagrams sent, broadcast or to the device's own address."""
        return self.bridge.send_physical.call_count + self.bridge._send_to.call_count

    async def asyncTearDown(self):
        self.bridge.close()

    async def test_answer_deadline_distinguishes_sent_from_acknowledged(self):
        device = self.state.devices[UID]
        device["patches"] = []
        desired = {"name": "alpha", "fingerprint": "fp"}
        for phase in ("sent", "queued", "fetching"):
            with self.subTest(phase=phase):
                self.bridge.fetch_pending.clear()
                with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
                    self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                    delay, callback, *args = later.call_args.args
                    self.assertEqual(delay, osc_bridge.FETCH_STALL_SECONDS)
                    if phase != "sent":
                        self.bridge.handle("/os/fetch-progress", [SLOT, phase], "192.0.2.4")
                    callback(*args)
                    self.assertEqual(device["fetch"][SLOT],
                                     "unanswered" if phase == "sent" else phase)
                    self.assertEqual(patch_badge(device, desired),
                                     "unanswered" if phase == "sent" else "switching")
                    self.assertEqual(later.call_args.args[0],
                                     osc_bridge.FETCH_TIMEOUT_SECONDS - delay)
                    # A late acknowledgement restores honest progress.
                    self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
                    self.assertEqual(patch_badge(device, desired), "switching")

    def _dashboard(self):
        """A dashboard around the real bridge; spawned monitors collect in a list."""
        dashboard = server.Dashboard.__new__(server.Dashboard)
        dashboard.state = self.state
        dashboard.osc = self.bridge
        dashboard.selector = lambda _uid: "/4"
        dashboard.broadcast = mock.AsyncMock()
        dashboard.monitors = []
        dashboard.spawn = dashboard.monitors.append
        self.addCleanup(lambda: [m.close() for m in dashboard.monitors
                                 if hasattr(m, "close")])
        self.bridge.fetch_replied = dashboard.fetch_replied
        self.bridge.switch_acknowledged = dashboard.switch_acknowledged
        self.bridge.os_command = mock.Mock()
        self.node_answers = True

        def request(uid, member):
            # The node answers the monitor's follow-up list request, unless a
            # test says its replies are being dropped.
            if self.node_answers and member == "patches":
                self.state.devices[uid]["patches_at"] = time.monotonic()
        self.bridge.request = mock.Mock(side_effect=request)
        return dashboard

    async def _run_monitor(self, dashboard, early_success=False):
        with mock.patch.object(server.asyncio, "sleep", new_callable=mock.AsyncMock) as sleep:
            await dashboard.monitors.pop()
        # A target already seen active ends the monitor after the first wait.
        self.assertEqual(sleep.await_args_list, [
            mock.call(server.PATCH_SWITCH_RECEIPT_SECONDS),
            mock.call(server.PATCH_SWITCH_RECONCILE_SECONDS),
        ][:1 if early_success else 2])

    async def test_unacknowledged_fetch_is_not_a_patch_switch_failure(self):
        """A silent fetch must remain visible after an overlapping switch ends."""
        device = self.state.devices[UID]
        device["patches"] = [{"name": "previous", "active": True}]
        desired = {"name": "alpha", "fingerprint": "fp"}
        dashboard = self._dashboard()

        # Exercise real send bookkeeping and the real switch monitor, without
        # sockets or elapsed wall time. No fetch-progress or fetched arrives.
        with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
            self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
            delay, answer_check, *answer_args = later.call_args.args
            self.assertEqual(delay, osc_bridge.FETCH_STALL_SECONDS)
            dashboard.begin_patch_switch(UID, "alpha")
            await self._run_monitor(dashboard)
            self.bridge.request.assert_has_calls([
                mock.call(UID, "patches"), mock.call(UID, "params"),
                mock.call(UID, "report"),
            ])
            self.assertEqual(device["fetch"][SLOT], "sent")
            # Before the answer deadline the held switch still reads as
            # switching, with no observed-patch reason attached.
            self.assertEqual(patch_badge(device, desired), "switching")
            self.assertEqual(device["patch_switch"]["status"], "waiting")
            self.assertNotIn("reason", device["patch_switch"])
            # At the answer deadline the unanswered fetch must win over the
            # old-active-patch verdict.
            answer_check(*answer_args)
            self.assertEqual(device["fetch"][SLOT], "unanswered")
            self.assertEqual(patch_badge(device, desired), "unanswered",
                             f"Silent fetch blamed on patch: {device.get('patch_switch')}")
            self.assertNotIn("reason", device["patch_switch"])

    async def test_late_acknowledgement_restores_switching_and_a_fresh_window(self):
        device = self.state.devices[UID]
        device["patches"] = [{"name": "previous", "active": True}]
        desired = {"name": "alpha", "fingerprint": "fp"}
        dashboard = self._dashboard()
        for phase in ("queued", "fetching"):
            for deadline_passed in (False, True):
                with self.subTest(phase=phase, deadline_passed=deadline_passed):
                    self.bridge.fetch_pending.clear()
                    device["fetch"] = {}
                    with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
                        self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                        _delay, answer_check, *answer_args = later.call_args.args
                        dashboard.begin_patch_switch(UID, "alpha")
                        await self._run_monitor(dashboard)
                        attempt = device["patch_switch"]
                        self.assertEqual(attempt["status"], "waiting")
                        if deadline_passed:
                            answer_check(*answer_args)
                            self.assertEqual(patch_badge(device, desired), "unanswered")
                        self.assertEqual(dashboard.monitors, [])
                        self.bridge.handle("/os/fetch-progress", [SLOT, phase], "192.0.2.4")
                        self.assertEqual(attempt["status"], "switching")
                        self.assertEqual(patch_badge(device, desired), "switching")
                        # The deferred verdict runs again from scratch: 8 s then 2 s.
                        self.assertEqual(len(dashboard.monitors), 1)
                        await self._run_monitor(dashboard)
                        self.assertEqual(attempt["status"], "failed")
                        self.assertEqual(attempt["reason"],
                                         "Observed active patch 'previous', not 'alpha'.")
                        self.assertEqual(patch_badge(device, desired), "failed")

    async def test_acknowledged_fetch_keeps_the_switch_verdict(self):
        device = self.state.devices[UID]
        desired = {"name": "alpha", "fingerprint": "fp"}
        dashboard = self._dashboard()
        for phase in ("queued", "fetching"):
            for patches, status, reason in (
                    ([{"name": "previous", "active": True}], "failed",
                     "Observed active patch 'previous', not 'alpha'."),
                    ([], "timeout", "Timed out without an attributable patch observation.")):
                with self.subTest(phase=phase, status=status):
                    self.bridge.fetch_pending.clear()
                    device.update(patches=patches, patch_switch=None, fetch={})
                    self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                    self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
                    if phase == "fetching":
                        self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
                    dashboard.begin_patch_switch(UID, "alpha")
                    await self._run_monitor(dashboard)
                    self.assertEqual(device["patch_switch"]["status"], status)
                    self.assertEqual(device["patch_switch"]["reason"], reason)
                    self.assertEqual(patch_badge(device, desired), status)

    async def test_switch_without_a_fetch_keeps_the_switch_verdict(self):
        device = self.state.devices[UID]
        desired = {"name": "alpha", "fingerprint": "fp"}
        dashboard = self._dashboard()
        # Nothing was fetched at all (bytes already on the node), and a fetch
        # whose reply was lost but whose bytes the node inventories.
        for fetched in (False, True):
            for patches, status, reason in (
                    ([{"name": "previous", "active": True},
                      {"name": "alpha", "active": False, "manifest": True,
                       "fingerprint": "fp"}], "failed",
                     "Observed active patch 'previous', not 'alpha'."),
                    ([{"name": "alpha", "active": False, "manifest": True,
                       "fingerprint": "fp"}], "timeout",
                     "Timed out without an attributable patch observation.")):
                with self.subTest(fetched=fetched, status=status):
                    self.bridge.fetch_pending.clear()
                    device.update(patches=patches, patch_switch=None, fetch={})
                    if fetched:
                        self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                    dashboard.begin_patch_switch(UID, "alpha")
                    await self._run_monitor(dashboard)
                    self.assertEqual(device["patch_switch"]["status"], status)
                    self.assertEqual(device["patch_switch"]["reason"], reason)
                    self.assertEqual(patch_badge(device, desired), status)

    async def test_silence_stays_unanswered_past_expiry_but_a_stalled_transfer_does_not(self):
        device = self.state.devices[UID]
        device["patches"] = [{"name": "previous", "active": True}]
        desired = {"name": "alpha", "fingerprint": "fp"}
        dashboard = self._dashboard()
        for acknowledged in (False, True):
            with self.subTest(acknowledged=acknowledged):
                self.bridge.fetch_pending.clear()
                device.update(patch_switch=None, fetch={})
                with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
                    self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                    _delay, answer_check, *answer_args = later.call_args.args
                    if acknowledged:
                        self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
                    dashboard.begin_patch_switch(UID, "alpha")
                    await self._run_monitor(dashboard)
                    answer_check(*answer_args)
                    _delay, expire, *expire_args = later.call_args.args
                    self.assertEqual(expire, self.bridge._expire_fetch)
                    expire(*expire_args)
                self.assertEqual(self.bridge.fetch_pending[SLOT][0]["phase"], "expired")
                if acknowledged:
                    # The switch already failed on an acknowledged transfer.
                    self.assertEqual(device["fetch"][SLOT], "timeout")
                    self.assertEqual(patch_badge(device, desired), "failed")
                else:
                    # A lost fetch is not "switch timed out" because its record expired.
                    self.assertEqual(device["fetch"][SLOT], "unanswered")
                    self.assertEqual(patch_badge(device, desired), "unanswered")
                    self.assertNotIn("reason", device["patch_switch"])
                    # A reply after expiry still ends the silence.
                    self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
                    self.assertEqual(patch_badge(device, desired), "switching")

    async def test_late_terminal_reply_also_gives_the_held_switch_a_fresh_window(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        for expired in (False, True):
            with self.subTest(expired=expired):
                self.bridge.fetch_pending.clear()
                device.update(patches=[{"name": "previous", "active": True}],
                              patch_switch=None, fetch={})
                with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
                    self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                    _delay, answer_check, *answer_args = later.call_args.args
                    dashboard.begin_patch_switch(UID, "alpha")
                    await self._run_monitor(dashboard)
                    answer_check(*answer_args)
                    if expired:
                        _delay, expire, *expire_args = later.call_args.args
                        expire(*expire_args)
                self.assertEqual(device["patch_switch"]["status"], "waiting")
                self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
                self.assertEqual(device["patch_switch"]["status"], "switching")
                self.assertNotEqual(device["fetch"][SLOT], "unanswered")
                await self._run_monitor(dashboard)

    async def test_manual_retry_drops_the_held_switch(self):
        device = self.state.devices[UID]
        device["patches"] = [{"name": "previous", "active": True}]
        dashboard = self._dashboard()
        with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
            self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
            _delay, answer_check, *answer_args = later.call_args.args
            dashboard.begin_patch_switch(UID, "alpha")
            await self._run_monitor(dashboard)
            answer_check(*answer_args)
        stale = device["patch_switch"]
        self.assertEqual(patch_badge(device, {"name": "alpha", "fingerprint": "fp"}),
                         "unanswered")
        dashboard.fleet_generation = 7
        dashboard.fleet_operation = None
        dashboard.fleet_retries = {}
        dashboard.state = SimpleNamespace(
            devices=self.state.devices, data={"fleet_patch": {"name": "alpha"}},
            stage_fleet_patch=mock.Mock(), save_debounced=mock.Mock())
        dashboard.distribution_targets = lambda _uid: [UID]
        dashboard.catalog_patch = mock.AsyncMock(
            return_value={"name": "alpha", "fingerprint": "fp"})
        dashboard.public_url = lambda *_args: "http://host"
        dashboard.converge_fleet_patch = mock.Mock(return_value="converge")
        await dashboard.retry_fleet_patch(UID, None)
        # The retry is a new attempt: the old held switch is gone, and the
        # old generation stays in the queue as an attribution barrier.
        self.assertIsNone(device["patch_switch"])
        self.assertEqual(dashboard.monitors, ["converge"])
        self.assertEqual(len(self.bridge.fetch_pending[SLOT]), 1)
        # A late reply to the old generation can't revive the dropped attempt.
        self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
        self.assertEqual(stale["status"], "waiting")
        self.assertEqual(dashboard.monitors, ["converge"])

    async def _held_switch(self, dashboard):
        """Send a fetch, start its switch, let the monitor hold the verdict."""
        device = self.state.devices[UID]
        device.update(patches=[{"name": "previous", "active": True}],
                      patch_switch=None, fetch={})
        self.bridge.fetch_pending.clear()
        with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
            self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
            _delay, answer_check, *answer_args = later.call_args.args
            dashboard.begin_patch_switch(UID, "alpha")
            await self._run_monitor(dashboard)
        self.assertEqual(device["patch_switch"]["status"], "waiting")
        return device["patch_switch"], (answer_check, answer_args)

    def _retry_dashboard(self, dashboard, active):
        dashboard.fleet_generation = 7
        dashboard.fleet_operation = SimpleNamespace(done=lambda: not active)
        dashboard.fleet_retries = {}
        dashboard.state = SimpleNamespace(
            devices=self.state.devices, data={"fleet_patch": {"name": "alpha"}},
            stage_fleet_patch=mock.Mock(), save_debounced=mock.Mock())
        dashboard.distribution_targets = lambda _uid: [UID]
        dashboard.catalog_patch = mock.AsyncMock(
            return_value={"name": "alpha", "fingerprint": "fp"})
        dashboard.public_url = lambda *_args: "http://host"
        dashboard.converge_fleet_patch = mock.Mock(return_value="converge")

    async def test_a_device_dropping_offline_leaves_the_silence_unanswered(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt, _deadline = await self._held_switch(dashboard)
        self.assertEqual(patch_badge(device, {"name": "alpha", "fingerprint": "fp"}),
                         "switching")
        self.bridge.strand_device_fetches(UID)
        # Back online with nothing ever acknowledged: still silence, with the
        # remedy, never a switching badge that nothing will end.
        self.assertEqual(device["fetch"][SLOT], "unanswered")
        self.assertEqual(patch_badge(device, {"name": "alpha", "fingerprint": "fp"}),
                         "unanswered")
        # A stranded acknowledged transfer is not silence.
        self.bridge.fetch_pending.clear()
        device["fetch"] = {}
        self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
        self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
        self.bridge.strand_device_fetches(UID)
        self.assertEqual(device["fetch"][SLOT], "timeout")
        self.assertEqual(attempt["status"], "waiting")

    async def test_retry_drops_a_held_switch_whatever_the_badge_says(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        await self._held_switch(dashboard)
        device["fetch"][SLOT] = "timeout"  # nothing now says the fetch was silent
        self._retry_dashboard(dashboard, active=False)
        await dashboard.retry_fleet_patch(UID, None)
        self.assertIsNone(device["patch_switch"])

    async def test_retry_during_a_fleet_operation_drops_the_held_switch(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt, (answer_check, answer_args) = await self._held_switch(dashboard)
        answer_check(*answer_args)
        self._retry_dashboard(dashboard, active=True)
        dashboard.osc = SimpleNamespace(fetch=mock.Mock(return_value=True))
        await dashboard.retry_fleet_patch(UID, None)
        dashboard.osc.fetch.assert_called_once_with(
            UID, "http://host/patches/alpha/.manifest.json", SLOT, "fp")
        self.assertIsNone(device["patch_switch"])
        dashboard.fetch_replied(UID, SLOT, attempt["fetch_serial"])
        self.assertEqual(dashboard.monitors, [])

    async def test_only_a_reply_to_the_held_generation_revives_the_switch(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt, _deadline = await self._held_switch(dashboard)
        old = self.bridge.fetch_pending[SLOT][0]
        self.bridge._expire_fetch(SLOT, old)
        # Another generation takes the slot and is acknowledged.
        self.assertTrue(self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp"))
        self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
        self.assertEqual(attempt["status"], "waiting")
        self.assertEqual(dashboard.monitors, [])
        dashboard.fetch_replied(UID, SLOT, old["serial"])
        self.assertEqual(attempt["status"], "switching")
        self.assertEqual(len(dashboard.monitors), 1)

    # --- Stage 3: a switch command the node never acknowledged -----------------

    FP = "ab" * 32  # a node's /os/patches reply only keeps a 64-hex fingerprint
    ALPHA = {"name": "alpha", "active": False, "manifest": True, "fingerprint": FP}
    DESIRED = {"name": "alpha", "fingerprint": FP}

    async def _silent_switch(self, dashboard):
        """The recorded sequence: the node already holds alpha's bytes, so no
        fetch goes out; the switch command and the monitor's list requests get
        no reply, so the only list we hold predates the push."""
        device = self.state.devices[UID]
        self.bridge.fetch_pending.clear()
        device.update(patches=[{"name": "previous", "active": True}, dict(self.ALPHA)],
                      patches_at=time.monotonic() - 100, patch_switch=None, fetch={})
        self.node_answers = False
        dashboard.begin_patch_switch(UID, "alpha")
        await self._run_monitor(dashboard)
        return device["patch_switch"]

    async def test_unacknowledged_switch_command_reads_unanswered_not_failed(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt = await self._silent_switch(dashboard)
        self.assertEqual(attempt["status"], "unanswered")
        self.assertNotIn("reason", attempt)
        self.assertNotIn(SLOT, device["fetch"])  # no fetch was ever sent
        self.assertEqual(patch_badge(device, self.DESIRED), "unanswered")
        self.assertEqual(dashboard.monitors, [])

    async def test_a_fresh_list_showing_the_old_patch_is_still_a_switch_failure(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        await self._silent_switch(dashboard)
        device["patch_switch"] = None
        # Same sequence, but the node answers the list request in the window.
        self.node_answers = True
        dashboard.begin_patch_switch(UID, "alpha")
        await self._run_monitor(dashboard)
        self.assertEqual(device["patch_switch"]["status"], "failed")
        self.assertEqual(device["patch_switch"]["reason"],
                         "Observed active patch 'previous', not 'alpha'.")
        self.assertEqual(patch_badge(device, self.DESIRED), "failed")

    async def test_a_late_list_settles_an_unanswered_switch(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        for active, outcome in (("alpha", None), ("previous", "failed")):
            with self.subTest(active=active):
                attempt = await self._silent_switch(dashboard)
                self.assertEqual(attempt["status"], "unanswered")
                listing = [{"name": "previous", "active": active == "previous"},
                           {"name": "alpha", "active": active == "alpha",
                            "manifest": True, "fingerprint": self.FP}]
                self.bridge.handle("/os/patches", [json.dumps(listing)], "192.0.2.4")
                if outcome is None:
                    self.assertIsNone(device["patch_switch"])
                    self.assertEqual(patch_badge(device, self.DESIRED), "current")
                else:
                    self.assertEqual(device["patch_switch"]["status"], "failed")
                    self.assertEqual(device["patch_switch"]["reason"],
                                     "Observed active patch 'previous', not 'alpha'.")

    async def test_a_late_receipt_gives_the_unanswered_switch_a_normal_window(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt = await self._silent_switch(dashboard)
        self.bridge.handle("/os/rev", ["sha", "model", UID], "192.0.2.4")
        self.assertEqual(attempt["status"], "reconciling")
        self.assertEqual(len(dashboard.monitors), 1)
        # A fresh list that still shows the old patch must not fail it at once.
        listing = [{"name": "previous", "active": True}, dict(self.ALPHA)]
        self.bridge.handle("/os/patches", [json.dumps(listing)], "192.0.2.4")
        self.assertEqual(attempt["status"], "reconciling")
        self.assertEqual(patch_badge(device, self.DESIRED), "switching")
        # The window then ends with the ordinary verdict, receipt in hand.
        await self._run_monitor(dashboard)
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["reason"], "Observed active patch 'previous', not 'alpha'.")

    async def test_update_patch_resends_an_unacknowledged_switch(self):
        device = self.state.devices[UID]
        for active in (False, True):
            with self.subTest(active_fleet_operation=active):
                dashboard = self._dashboard()
                stale = await self._silent_switch(dashboard)
                self.bridge.os_command.reset_mock()
                self._retry_dashboard(dashboard, active=active)
                await dashboard.retry_fleet_patch(UID, None)
                # A new attempt with its own monitor; the old one cannot revive.
                self.bridge.os_command.assert_called_once_with("/4", "patch", ["alpha"])
                fresh = device["patch_switch"]
                self.assertIsNot(fresh, stale)
                self.assertEqual(fresh["status"], "switching")
                self.assertEqual(len(dashboard.monitors), 1)
                dashboard.monitors.pop().close()
                self.bridge.handle("/os/rev", ["sha", "model", UID], "192.0.2.4")
                self.assertEqual(stale["status"], "unanswered")

    async def test_an_unacknowledged_switch_survives_going_offline_and_retries(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt = await self._silent_switch(dashboard)
        device["online"] = False
        self.bridge.strand_device_fetches(UID)
        self.assertEqual(patch_badge(device, self.DESIRED), "unknown")
        device["online"] = True
        self.assertEqual(patch_badge(device, self.DESIRED), "unanswered")
        self._retry_dashboard(dashboard, active=False)
        await dashboard.retry_fleet_patch(UID, None)
        self.assertIsNot(device["patch_switch"], attempt)
        self.assertEqual(device["patch_switch"]["status"], "switching")

    # --- Review 2 ----------------------------------------------------------------

    async def test_a_receipt_without_a_list_since_it_ends_as_timeout_not_a_stale_failure(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        stale = "Observed active patch 'previous', not 'alpha'."
        for case in ("no list at all", "list older than the receipt", "list after the receipt"):
            with self.subTest(case=case):
                self.bridge.fetch_pending.clear()
                device.update(patches=[{"name": "previous", "active": True}, dict(self.ALPHA)],
                              patches_at=time.monotonic() - 100, patch_switch=None, fetch={})
                self.node_answers = False
                dashboard.begin_patch_switch(UID, "alpha")
                attempt = device["patch_switch"]
                self.bridge.handle("/os/rev", ["sha", "model", UID], "192.0.2.4")
                self.assertIn("receipt_at", attempt)
                if case == "list older than the receipt":
                    device["patches_at"] = attempt["at"]
                    attempt["receipt_at"] = attempt["at"] + 1
                if case == "list after the receipt":
                    device["patches_at"] = attempt["receipt_at"] + 1
                await self._run_monitor(dashboard)
                if case == "list after the receipt":
                    self.assertEqual((attempt["status"], attempt["reason"]), ("failed", stale))
                else:
                    self.assertEqual(attempt["status"], "timeout")
                    self.assertEqual(attempt["reason"],
                                     "Timed out without an attributable patch observation.")
                    self.assertEqual(patch_badge(device, self.DESIRED), "timeout")

    async def test_a_late_receipt_after_a_verdict_starts_a_fresh_window(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        for verdict in ("failed", "timeout"):
            for then_active in ("previous", "alpha"):
                with self.subTest(verdict=verdict, then_active=then_active):
                    self.bridge.fetch_pending.clear()
                    device.update(patches=[{"name": "previous", "active": True}, dict(self.ALPHA)],
                                  patches_at=time.monotonic() - 100, patch_switch=None, fetch={})
                    self.node_answers = True
                    dashboard.begin_patch_switch(UID, "alpha")
                    attempt = device["patch_switch"]
                    await self._run_monitor(dashboard)
                    self.assertEqual(attempt["status"], "failed")
                    if verdict == "timeout":
                        attempt.update(status="timeout",
                                       reason="Timed out without an attributable patch observation.")
                    self.node_answers = False
                    self.bridge.handle("/os/rev", ["sha", "model", UID], "192.0.2.4")
                    self.assertEqual(attempt["status"], "reconciling")
                    self.assertNotIn("reason", attempt)
                    self.assertEqual(patch_badge(device, self.DESIRED), "switching")
                    self.assertEqual(len(dashboard.monitors), 1)
                    # The node answers the window's list request this time.
                    self.node_answers = True
                    if then_active == "alpha":
                        device["patches"] = [{"name": "previous", "active": False},
                                             dict(self.ALPHA, active=True)]
                    await self._run_monitor(dashboard, early_success=then_active == "alpha")
                    if then_active == "alpha":
                        self.assertIsNone(device["patch_switch"])
                    else:
                        self.assertEqual(attempt["status"], "failed")

    async def test_freshness_does_not_depend_on_the_wall_clock(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        await self._silent_switch(dashboard)
        device["patch_switch"] = None
        self.node_answers = True
        with mock.patch.object(time, "time", return_value=0.0):  # a clock step back
            dashboard.begin_patch_switch(UID, "alpha")
            await self._run_monitor(dashboard)
        self.assertEqual(device["patch_switch"]["status"], "failed")
        # The same holds for a list that arrives late, through the real handler.
        attempt = await self._silent_switch(dashboard)
        self.assertEqual(attempt["status"], "unanswered")
        listing = [{"name": "previous", "active": True}, dict(self.ALPHA)]
        with mock.patch.object(time, "time", return_value=0.0):
            self.bridge.handle("/os/patches", [json.dumps(listing)], "192.0.2.4")
        self.assertEqual(attempt["status"], "failed")

    async def test_a_refused_switch_receipt_ends_an_unanswered_attempt_as_failed(self):
        device = self.state.devices[UID]
        dashboard = self._dashboard()
        attempt = await self._silent_switch(dashboard)
        self.assertEqual(attempt["status"], "unanswered")
        self.bridge.handle("/os/rev", ["sha", "model", UID, "err", "provision"], "192.0.2.4")
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["receipt_phase"], "provision")
        self.assertNotIn("receipt_at", attempt)
        self.assertEqual(dashboard.monitors, [])
        self.assertEqual(patch_badge(device, self.DESIRED), "failed")

    async def test_answer_deadline_cannot_overwrite_a_completed_fetch(self):
        with mock.patch.object(asyncio.get_running_loop(), "call_later") as later:
            self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
            _delay, callback, *args = later.call_args.args
            callback(*args)
            self.assertEqual(self.state.devices[UID]["fetch"][SLOT], "unanswered")
            self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
            callback(*args)
            self.assertEqual(self.state.devices[UID]["fetch"][SLOT], "ok")

    async def test_expired_generation_does_not_block_retry_or_certify_it(self):
        with mock.patch.object(osc_bridge, "FETCH_TIMEOUT_SECONDS", 60):
            self.assertTrue(self.bridge.fetch(
                UID, "http://host/old", SLOT, "old-fingerprint"))
            old = self.bridge.fetch_pending[SLOT][0]
            self.bridge._expire_fetch(SLOT, old)

            self.assertFalse(self.bridge.fetch_matches(
                UID, SLOT, "old-fingerprint"))
            self.assertTrue(self.bridge.fetch(
                UID, "http://host/new", SLOT, "new-fingerprint"))
            self.assertEqual(self.fetch_sends(), 2)

            # The first terminal after retry is ambiguous. It retires the old
            # tombstone and forces the new bytes to be requested again; it may
            # not certify the new fingerprint.
            self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
            self.assertEqual(self.fetch_sends(), 3)
            self.assertNotIn(SLOT, self.state.devices[UID]["distribution"])
            remaining = list(self.bridge.fetch_pending[SLOT])
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["fingerprint"], "new-fingerprint")

            # Now every possible terminal is for the new bytes, so it is safe
            # to converge the observed distribution fingerprint.
            self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
            self.assertEqual(
                self.state.devices[UID]["distribution"][SLOT],
                "new-fingerprint",
            )
            self.assertNotIn(SLOT, self.bridge.fetch_pending)

    async def test_live_different_generation_still_blocks_and_never_matches(self):
        with mock.patch.object(osc_bridge, "FETCH_TIMEOUT_SECONDS", 60):
            self.assertTrue(self.bridge.fetch(
                UID, "http://host/old", SLOT, "old-fingerprint"))
            self.assertFalse(self.bridge.fetch(
                UID, "http://host/new", SLOT, "new-fingerprint"))
            self.assertFalse(self.bridge.fetch_matches(
                UID, SLOT, "new-fingerprint"))
            self.assertEqual(self.fetch_sends(), 1)

    async def test_live_generation_stranded_by_reboot_does_not_lock_out_retry(self):
        """The reported Finn Jet defect: an acknowledged fetch, then a reboot.

        The node replied `fetching` and then restarted, so no terminal will
        ever arrive. Before the fix this held the slot for the full 1800s
        timeout and `fetch_matches` reported the dead record as in-flight,
        so convergence waited silently and no `/os/fetch` was ever re-sent.
        """
        with mock.patch.object(osc_bridge, "FETCH_TIMEOUT_SECONDS", 1800):
            self.assertTrue(self.bridge.fetch(
                UID, "http://host/bonks", SLOT, "fp"))
            self.bridge.handle("/os/fetch-progress", [SLOT, "queued"], "192.0.2.4")
            self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
            self.assertEqual(self.bridge.fetch_pending[SLOT][0]["phase"], "fetching")

            # The dashboard observes the device drop off the network.
            self.bridge.strand_device_fetches(UID)

            self.assertFalse(self.bridge.fetch_matches(UID, SLOT, "fp"))
            self.assertTrue(self.bridge.fetch(UID, "http://host/bonks", SLOT, "fp"))
            self.assertEqual(self.fetch_sends(), 2)

    async def test_stalled_generation_is_superseded_without_an_offline_edge(self):
        """A lost terminal with no offline transition still has to recover."""
        with mock.patch.object(osc_bridge, "FETCH_TIMEOUT_SECONDS", 1800), \
                mock.patch.object(osc_bridge, "FETCH_STALL_SECONDS", 120):
            self.assertTrue(self.bridge.fetch(
                UID, "http://host/bonks", SLOT, "fp"))
            self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
            record = self.bridge.fetch_pending[SLOT][0]

            # Still progressing: a retry must not disturb it, and the identical
            # generation still coalesces rather than erroring.
            self.assertFalse(self.bridge.fetch(UID, "http://host/bonks", SLOT, "fp"))
            self.assertTrue(self.bridge.fetch_matches(UID, SLOT, "fp"))
            self.assertEqual(self.fetch_sends(), 1)

            record["updated_at"] -= 121
            self.assertFalse(self.bridge.fetch_matches(UID, SLOT, "fp"))
            self.assertTrue(self.bridge.fetch(UID, "http://host/bonks", SLOT, "fp"))
            self.assertEqual(self.fetch_sends(), 2)

    async def test_a_fetch_goes_to_the_devices_own_address_when_known(self):
        device = self.state.devices[UID]
        self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
        address, args, destination, route = self.bridge._send_to.call_args.args
        self.assertEqual((address, args, destination, route),
                         ("/4/os/fetch", ["http://host/alpha", SLOT], ("192.0.2.4", 16660), "physical"))
        self.bridge.send_physical.assert_not_called()
        for change in ({"ip": None}, {"virtual": True}):
            with self.subTest(change=change):
                self.bridge.fetch_pending.clear()
                self.bridge.send_physical.reset_mock()
                device.update({"ip": "192.0.2.4", "virtual": False}, **change)
                self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
                self.bridge.send_physical.assert_called_once_with(
                    "/4/os/fetch", ["http://host/alpha", SLOT])

    async def test_an_unanswered_fetch_is_resent_until_the_node_answers(self):
        with mock.patch.object(osc_bridge, "FETCH_RESEND_DELAYS", (0.01, 0.01, 0.01)):
            self.bridge.fetch(UID, "http://host/alpha", SLOT, "fp")
            await asyncio.sleep(0.1)
            self.assertEqual(self.fetch_sends(), 4)  # the send, then one per delay
            record = self.bridge.fetch_pending[SLOT][0]
            self.assertEqual((record["phase"], record["resends"]), ("sent", 3))
            self.assertTrue(all(call.args[:3] == ("/4/os/fetch", ["http://host/alpha", SLOT],
                                                  ("192.0.2.4", 16660))
                                for call in self.bridge._send_to.call_args_list))

            self.bridge.fetch_pending.clear()
            self.bridge._send_to.reset_mock()
            self.bridge.fetch(UID, "http://host/beta", "patch:beta", "fp2")
            self.bridge.handle("/os/fetch-progress", ["patch:beta", "queued"], "192.0.2.4")
            await asyncio.sleep(0.1)
            self.assertEqual(self.fetch_sends(), 1)  # an answered fetch is never resent

    async def test_progress_refreshes_the_stall_clock(self):
        """A slow multi-file transfer must not be superseded while it reports."""
        with mock.patch.object(osc_bridge, "FETCH_STALL_SECONDS", 120):
            self.bridge.fetch(UID, "http://host/bonks", SLOT, "fp")
            record = self.bridge.fetch_pending[SLOT][0]
            record["updated_at"] -= 121
            self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
            self.assertFalse(self.bridge.fetch(UID, "http://host/bonks", SLOT, "fp"))
            self.assertEqual(self.fetch_sends(), 1)

    async def test_stranded_generation_still_bars_misattribution(self):
        """Superseding must not weaken the invariant the first pass protected."""
        with mock.patch.object(osc_bridge, "FETCH_TIMEOUT_SECONDS", 1800):
            self.bridge.fetch(UID, "http://host/old", SLOT, "old-fp")
            self.bridge.handle("/os/fetch-progress", [SLOT, "fetching"], "192.0.2.4")
            self.bridge.strand_device_fetches(UID)
            self.bridge.fetch(UID, "http://host/new", SLOT, "new-fp")

            # A late receipt from the stranded generation cannot certify the
            # new bytes; it retires the tombstone and forces a re-send.
            self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
            self.assertNotIn(SLOT, self.state.devices[UID]["distribution"])
            self.assertEqual(self.fetch_sends(), 3)

            self.bridge.handle("/os/fetched", [SLOT, "ok"], "192.0.2.4")
            self.assertEqual(
                self.state.devices[UID]["distribution"][SLOT], "new-fp")


    async def _fleet_inventory_recovery(self, first_reply_stale=False, never_current=False,
                                        external_pending=False):
        dashboard = self._dashboard()
        dashboard.fleet_generation = 7
        dashboard.begin_patch_switch = mock.Mock(return_value=None)
        # Restore the real one-outstanding request bookkeeping used in production.
        self.bridge.request = osc_bridge.OSCBridge.request.__get__(self.bridge)
        fingerprint = "a" * 64
        other = "02:53:49:4d:00:02"
        self.state.devices[other] = {
            "uid": other, "online": True, "patches": [
                {"name": "alpha", "manifest": True, "fingerprint": fingerprint}],
        }
        now = [100.0]
        timers, queries = [], []

        def later(delay, callback, *args):
            handle = SimpleNamespace(cancel=mock.Mock())
            timers.append((now[0] + delay, callback, args, handle))
            return handle

        def send(uid, address, *args):
            if not address.endswith("/os/patches"):
                return
            self.assertEqual(uid, UID)
            queries.append(now[0])
            # A first stale reply must not trigger a query on the next tick.
            if ((len(queries) == 1 and not first_reply_stale)
                    or (external_pending and len(queries) == 2)):
                return
            stale = never_current or (first_reply_stale and len(queries) == 1)
            fp = "b" * 64 if stale else fingerprint
            self.bridge._handle_patches([json.dumps([
                {"name": "alpha", "manifest": True, "fingerprint": fp}])],
                self.state.devices[UID]["ip"])

        async def sleep(delay):
            now[0] = round(now[0] + delay, 3)
            self.assertLess(now[0], 202 if never_current else 112,
                            "fleet waited instead of asking again")
            if never_current and now[0] >= 200:
                dashboard.fleet_generation += 1
            self.assertFalse(dashboard.begin_patch_switch.called,
                             "ready box switched before the fleet converged")
            if now[0] == 100.3:
                self.bridge._handle_fetched([SLOT, "ok"], self.state.devices[UID]["ip"])
            if external_pending and now[0] == 104.3:
                self.bridge.request(UID, "patches")
            for timer in list(timers):
                due, callback, args, handle = timer
                if due <= now[0]:
                    timers.remove(timer)
                    if not handle.cancel.called:
                        callback(*args)

        with mock.patch.object(server.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(asyncio.get_running_loop(), "call_later", side_effect=later), \
                mock.patch.object(server.asyncio, "sleep", side_effect=sleep), \
                mock.patch.object(self.bridge, "send_for_uid", side_effect=send):
            await dashboard.converge_fleet_patch(
                "alpha", fingerprint, [UID, other],
                {UID: "http://host", other: "http://host"}, 7)

        elapsed = [round(query - 100.3, 3) for query in queries]
        if never_current:
            self.assertEqual(elapsed, [0, 5, 15, 35, 65, 95])
            dashboard.begin_patch_switch.assert_not_called()
            return
        self.assertEqual(elapsed, [0, 4, 10] if external_pending else [0, 5])
        self.assertLess(now[0] - 100, 11 if external_pending else 6)
        self.assertEqual({call.args[0] for call in dashboard.begin_patch_switch.call_args_list},
                         {UID, other})
        self.assertEqual(list(self.bridge.pending["patches"]), [])

    async def test_fleet_recovers_lost_post_fetch_inventory_before_deadline(self):
        await self._fleet_inventory_recovery()

    async def test_fleet_bounds_requeries_after_stale_inventory_replies(self):
        await self._fleet_inventory_recovery(first_reply_stale=True)

    async def test_fleet_backs_off_when_inventory_never_converges(self):
        await self._fleet_inventory_recovery(first_reply_stale=True, never_current=True)

    async def test_fleet_rearms_interval_when_another_query_is_pending(self):
        await self._fleet_inventory_recovery(first_reply_stale=True, external_pending=True)

    async def test_fleet_does_not_requery_inflight_or_failed_fetches(self):
        for phase in (None, "sent", "queued", "fetching", "unanswered", "err", "timeout"):
            with self.subTest(phase=phase):
                dashboard = self._dashboard()
                dashboard.fleet_generation = 7
                dashboard.begin_patch_switch = mock.Mock()
                self.state.devices[UID]["patches"] = []
                self.state.devices[UID]["fetch"] = {SLOT: phase, "patch:other": "ok"}
                dashboard.osc.fetch = mock.Mock(return_value=True)
                now = [100.0]

                async def sleep(delay):
                    now[0] += delay
                    if now[0] > 112:
                        dashboard.fleet_generation += 1

                with mock.patch.object(server.time, "monotonic", side_effect=lambda: now[0]), \
                        mock.patch.object(server.asyncio, "sleep", side_effect=sleep):
                    await dashboard.converge_fleet_patch(
                        "alpha", "a" * 64, [UID], {UID: "http://host"}, 7)
                dashboard.osc.request.assert_not_called()
                dashboard.begin_patch_switch.assert_not_called()


class FetchVisibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_patch_retries_unanswered_during_fleet_convergence(self):
        for active in (False, True):
            with self.subTest(active_fleet_operation=active):
                dashboard = server.Dashboard.__new__(server.Dashboard)
                dashboard.fleet_generation = 7
                dashboard.state = SimpleNamespace(
                    devices={UID: {"online": True, "patches": [],
                                   "fetch": {SLOT: "unanswered"}}},
                    data={"fleet_patch": {"name": "alpha"}},
                    stage_fleet_patch=mock.Mock(), save_debounced=mock.Mock())
                dashboard.fleet_operation = SimpleNamespace(done=lambda: not active)
                dashboard.fleet_retries = {}
                dashboard.distribution_targets = lambda _uid: [UID]
                dashboard.catalog_patch = mock.AsyncMock(return_value={"name": "alpha", "fingerprint": "fp"})
                dashboard.public_url = lambda *_args: "http://host"
                dashboard.osc = SimpleNamespace(fetch=mock.Mock(return_value=True))
                dashboard.broadcast = mock.AsyncMock()
                dashboard.converge_fleet_patch = mock.Mock(return_value="converge")
                dashboard.spawn = mock.Mock()
                self.assertEqual(patch_badge(dashboard.state.devices[UID],
                                            {"name": "alpha"}), "unanswered")
                await dashboard.retry_fleet_patch(UID, None)
                if active:
                    dashboard.osc.fetch.assert_called_once_with(
                        UID, "http://host/patches/alpha/.manifest.json", SLOT, "fp")
                    dashboard.spawn.assert_not_called()
                else:
                    dashboard.spawn.assert_called_once_with("converge")

    async def test_suppressed_fetch_is_broadcast_as_operator_error(self):
        dashboard = server.Dashboard.__new__(server.Dashboard)
        dashboard.fleet_generation = 7
        dashboard.state = SimpleNamespace(devices={
            UID: {"uid": UID, "id": 4, "online": True, "fetch": {}},
        })
        dashboard.device_patch = lambda _uid, _name: None
        dashboard.begin_patch_switch = mock.Mock()
        dashboard.osc = SimpleNamespace(
            fetch=lambda *_args: False,
            fetch_matches=lambda *_args: False,
        )
        broadcasts = []

        async def broadcast(kind, data=None):
            broadcasts.append((kind, data))

        dashboard.broadcast = broadcast
        with mock.patch.object(server, "FETCH_TIMEOUT_SECONDS", 0):
            await dashboard.converge_fleet_patch(
                "alpha",
                "new-fingerprint",
                [UID],
                {UID: "http://host"},
                7,
            )

        errors = [data for kind, data in broadcasts if kind == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("could not start", errors[0]["message"].lower())
        self.assertIn(UID, errors[0]["message"])


if __name__ == "__main__":
    unittest.main()
