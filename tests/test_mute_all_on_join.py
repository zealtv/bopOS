#!/usr/bin/env python3
"""A node that joins while MUTE ALL is on stays silent from its first sound.

Mute acts in bopos.py through the sound card's mixer, below the engine, and a
node boots with MUTE ALL off (it isn't persisted). Contract sec 4 makes
`/all/os/mute` an idempotent broadcast, so the dashboard re-sends it when a
physical node appears while MUTE ALL is on: on the first heartbeat, with no
Seat needed. It never sends the unmuted value on a join (`muted` isn't
durable, so a restarted dashboard would unmute a muted fleet).
"""

import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_device_control_routing as routing  # noqa: E402

NODE_IP = "192.0.2.77"
LIVE_TARGET = ("192.0.2.255", 6660)
HEARTBEAT = ["new-1", -1, "abc1234", 1]


class MuteAllOnJoinTests(unittest.IsolatedAsyncioTestCase):
    # borrows the routing suite's fake state, sender and bridge wiring
    async def asyncSetUp(self):
        await routing.DeviceControlRoutingTests.asyncSetUp(self)
        self.state.data["simulation"] = {}
        self.state.data["muted"] = True
        self.bridge.set_target("192.0.2.255")
        self.sender.frames.clear()

    asyncTearDown = routing.DeviceControlRoutingTests.asyncTearDown

    def mutes(self):
        return [frame for frame in self.sender.frames
                if frame[0].endswith("/os/mute")]

    def enabled_replays(self):
        return [frame for frame in self.sender.frames
                if frame[0] == "/all/os/to" and frame[1][1:2] == ["enabled"]]

    def heartbeat(self, args=None, ip=NODE_IP):
        self.bridge.handle("/hb", list(args or HEARTBEAT), ip)

    async def test_unbound_node_gets_mute_all_on_its_first_heartbeat(self):
        self.heartbeat()
        self.assertEqual(self.mutes(), [("/all/os/mute", [1], LIVE_TARGET)])

    async def test_seat_bound_node_gets_mute_all_when_it_reappears(self):
        self.state.devices["physical-1"]["online"] = False
        self.heartbeat(["physical-1", 4, "abc1234", 1], "192.0.2.4")
        self.assertEqual(self.mutes(), [("/all/os/mute", [1], LIVE_TARGET)])

    async def test_unmuted_dashboard_sends_no_unmute_on_a_join(self):
        # `muted` isn't durable and starts False, so after a dashboard
        # restart a join-time 0 would unmute a fleet the operator had muted.
        # Positive control: the same join with MUTE ALL on sends the 1, and
        # the heartbeat really ran (node online, enabled replay sent).
        self.state.data["muted"] = False
        self.heartbeat()
        self.assertTrue(self.state.devices["new-1"]["online"])
        self.assertEqual(len(self.enabled_replays()), 1)
        self.assertEqual(self.mutes(), [])
        self.state.devices.pop("new-1")
        self.state.data["muted"] = True
        self.sender.frames.clear()
        self.heartbeat()
        self.assertEqual(self.mutes(), [("/all/os/mute", [1], LIVE_TARGET)])

    async def test_fresh_dashboard_state_never_unmutes_a_first_seen_fleet(self):
        # the restart case: state reloaded with no `muted` key at all, and
        # a Seat-bound node and an unbound one both appear
        del self.state.data["muted"]
        self.state.devices["physical-1"]["online"] = False
        self.heartbeat(["physical-1", 4, "abc1234", 1], "192.0.2.4")
        self.heartbeat()
        self.assertTrue(self.state.devices["physical-1"]["online"])
        self.assertTrue(self.state.devices["new-1"]["online"])
        self.assertEqual(len(self.enabled_replays()), 2)
        self.assertEqual(self.mutes(), [])

    async def test_later_heartbeats_from_an_online_node_send_no_more(self):
        self.heartbeat()
        self.heartbeat()
        self.heartbeat()
        self.assertEqual(self.mutes(), [("/all/os/mute", [1], LIVE_TARGET)])

    async def test_physical_node_in_other_modes_gets_no_physical_mute(self):
        # Simulation and Patch Edit own the execution target. The positive
        # control: the same heartbeat in Live sends the mute, and in each
        # mode the heartbeat was really handled (the node came online and its
        # persistent enabled state was replayed), so an empty list can't be
        # a heartbeat that never ran.
        for mode, target in (("simulate", "127.0.0.1"), ("edit", "127.0.0.1")):
            with self.subTest(mode=mode):
                self.state.devices.pop("new-1", None)
                self.state.data["supervisor"] = {"mode": mode}
                self.bridge.set_target(target)
                self.sender.frames.clear()
                self.heartbeat()
                self.assertTrue(self.state.devices["new-1"]["online"])
                self.assertEqual(len(self.enabled_replays()), 1)
                self.assertEqual(self.mutes(), [])
        self.state.devices.pop("new-1", None)
        self.state.data["supervisor"] = {"mode": "off"}
        self.bridge.set_target("192.0.2.255")
        self.sender.frames.clear()
        self.heartbeat()
        self.assertEqual(self.mutes(), [("/all/os/mute", [1], LIVE_TARGET)])


if __name__ == "__main__":
    unittest.main()
