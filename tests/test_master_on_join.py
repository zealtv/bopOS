#!/usr/bin/env python3
"""A node that joins plays at the dashboard's master from its first sound.

Contract sec 4.1's catch-up rule: a device (re)appearing gets master, which is
idempotent full state. An unbound node has no Seat selector, so the catch-up
used to skip it and its engine kept its own default of 1.0.
"""

import json
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import test_device_control_routing as routing  # noqa: E402
from server import Dashboard  # noqa: E402

NODE_IP = "192.0.2.77"
MANIFEST = json.dumps({"params": [
    {"name": "gain", "type": "float", "default": 0.5}]})


class MasterOnJoinTests(unittest.IsolatedAsyncioTestCase):
    # borrows the routing suite's fake state, sender and bridge wiring
    async def asyncSetUp(self):
        await routing.DeviceControlRoutingTests.asyncSetUp(self)
        self.state.data["master"] = 0.0
        self.state.data["simulation"] = {}
        self.state.devices["unbound-1"] = {
            "uid": "unbound-1", "id": -1, "online": True, "virtual": False,
            "ip": NODE_IP, "params": {},
        }
        self.bridge.set_target("192.0.2.255")
        self.sender.frames.clear()

    asyncTearDown = routing.DeviceControlRoutingTests.asyncTearDown

    def masters(self):
        return [(address, args) for address, args, _dest in self.sender.frames
                if address.endswith("/os/master")]

    def declare(self):
        self.bridge._handle_params([MANIFEST], NODE_IP)

    async def test_unbound_node_gets_master_when_it_declares(self):
        self.declare()
        self.assertEqual(self.masters(), [("/all/os/master", [0.0])])

    async def test_binding_to_a_seat_keeps_the_level(self):
        self.declare()
        self.assertEqual(self.masters(), [("/all/os/master", [0.0])])
        self.sender.frames.clear()
        seat = self.state.seats["0"]
        seat["bound"] = "unbound-1"
        self.state.devices["physical-1"]["online"] = False
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.osc = self.bridge
        dashboard.state = self.state
        dashboard.assign_seat(seat)
        # assigning sends the Seat's identity, never a different level
        self.assertEqual(
            [m for m in self.masters() if m[1] != [0.0]], [])
        self.sender.frames.clear()
        self.state.devices["unbound-1"]["id"] = 0
        self.declare()
        self.assertEqual(self.masters(), [("/0/os/master", [0.0])])

    async def test_unbound_node_outside_live_mode_gets_no_physical_master(self):
        # simulation and Patch Edit own the execution target: a physical
        # node's declaration must not push master into them
        self.state.data["supervisor"] = {"mode": "simulate"}
        self.declare()
        self.assertEqual(self.masters(), [])

    # --- the real join path: the heartbeat, with no params request ---------

    def beat(self, uid="fresh-1", ip="192.0.2.78"):
        self.bridge._handle_heartbeat([uid, -1, "abc1234", 1], ip)

    async def test_a_fresh_unbound_box_gets_master_from_its_first_heartbeat(self):
        # the heartbeat asks an unbound box for no params, so the declaration
        # catch-up above never runs for it on a real join
        self.beat()
        self.assertIn(("/all/os/master", [0.0]), self.masters())

    async def test_master_goes_once_per_appearance_not_per_heartbeat(self):
        self.beat()
        self.sender.frames.clear()
        self.beat()
        self.assertEqual(self.masters(), [])
        self.state.devices["fresh-1"]["online"] = False
        self.beat()
        self.assertIn(("/all/os/master", [0.0]), self.masters())

    async def test_a_physical_box_joining_outside_live_mode_gets_no_master(self):
        self.state.data["supervisor"] = {"mode": "simulate"}
        self.beat()
        self.assertEqual(self.masters(), [])



class ProvisionFlagRefreshTests(unittest.IsolatedAsyncioTestCase):
    """A box flagged "needs bopos update" asks again when `bopos update` restarts it.

    `bopos update` keeps the git rev, so the heartbeat's version doesn't move;
    the engine coming back is the sign the dashboard can see.
    """

    async def asyncSetUp(self):
        await routing.DeviceControlRoutingTests.asyncSetUp(self)
        self.requests = []
        self.bridge.request = lambda uid, member: self.requests.append((uid, member))
        self.state.devices["behind-1"] = {
            "uid": "behind-1", "id": -1, "online": True, "virtual": False,
            "ip": "192.0.2.79", "params": {}, "version": "abc1234", "engine_alive": 1,
            "report": {"provision": {"installed": 1, "required": 2}},
        }

    asyncTearDown = routing.DeviceControlRoutingTests.asyncTearDown

    def beat(self, engine_alive):
        self.bridge._handle_heartbeat(["behind-1", -1, "abc1234", engine_alive], "192.0.2.79")

    async def test_a_flagged_box_whose_engine_returns_is_asked_for_its_report(self):
        self.beat(0)
        self.assertEqual(self.requests, [])
        self.beat(1)
        self.assertEqual(self.requests, [("behind-1", "report")])
        self.beat(1)
        self.assertEqual(self.requests, [("behind-1", "report")], "once per return")

    async def test_a_box_that_isnt_behind_isnt_asked(self):
        for provision in ({"installed": 2, "required": 2}, None):
            with self.subTest(provision=provision):
                self.requests.clear()
                self.state.devices["behind-1"]["report"] = (
                    {"provision": provision} if provision else {})
                self.beat(0)
                self.beat(1)
                self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
