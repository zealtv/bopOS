#!/usr/bin/env python3
"""A device that re-declares gets the set the fleet was last sent.

The catch-up method has its own unit tests in test_points_driver; this goes
through its real caller, the params declaration, so reverting the call to the
authored-set resend fails here.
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

NODE_IP = "192.0.2.77"
MANIFEST = json.dumps({"params": [{"name": "gain", "type": "float", "default": 0.5}]})


class PointsCatchupCallerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await routing.DeviceControlRoutingTests.asyncSetUp(self)
        self.state.data["simulation"] = {}
        self.state.data["points"] = {0: {'id': 0, 'x': 1., 'y': 2., 'r': 3., 'falloff': 1}}
        self.state.devices["seated-1"] = {
            "uid": "seated-1", "id": 0, "online": True, "virtual": False,
            "ip": NODE_IP, "params": {},
        }
        self.state.seats["0"]["bound"] = "seated-1"
        self.bridge.set_target("192.0.2.255")
        self.bridge.observed_points.clock = lambda: 100.
        self.sender.frames.clear()

    asyncTearDown = routing.DeviceControlRoutingTests.asyncTearDown

    def point_frames(self):
        return [(address, args) for address, args, _dest in self.sender.frames
                if address == "/pt"]

    async def test_declaring_device_gets_the_observed_set_while_input_drives(self):
        self.bridge.send('/pt', [1, 7, 9., 8., 1., 2], source='input', sender='192.0.2.9')
        before = self.bridge.observed_points.snapshot()
        self.sender.frames.clear()
        self.bridge._handle_params([MANIFEST], NODE_IP)
        self.assertEqual(self.point_frames(), [("/pt", [1, 7, 9., 8., 1., 2])])
        after = self.bridge.observed_points.snapshot()
        self.assertEqual((after['driver'], after['since']), (before['driver'], before['since']))
        self.assertEqual(after['live'], before['live'])

    async def test_declaring_device_gets_the_authored_set_while_seats_drives(self):
        self.bridge._handle_params([MANIFEST], NODE_IP)
        self.assertEqual(self.point_frames(), [("/pt", [1, 0, 1., 2., 3., 1])])


if __name__ == "__main__":
    unittest.main()
