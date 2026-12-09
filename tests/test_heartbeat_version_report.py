#!/usr/bin/env python3
"""The dashboard asks a node for a report when its heartbeat version changes.

A node updated by hand (`bopos update`) restarts quickly enough that the
dashboard never marks it offline, and it sends no report unasked. Its
heartbeat carries the new revision, so that change is the dashboard's cue to
ask once. A first heartbeat already asks, and an unchanged version never does.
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


class HeartbeatVersionReportTests(unittest.IsolatedAsyncioTestCase):
    # borrows the routing suite's fake state, sender and bridge wiring
    async def asyncSetUp(self):
        await routing.DeviceControlRoutingTests.asyncSetUp(self)
        self.state.data["simulation"] = {}
        self.bridge.set_target("192.0.2.255")
        self.sender.frames.clear()

    asyncTearDown = routing.DeviceControlRoutingTests.asyncTearDown

    def report_requests(self):
        return [frame for frame in self.sender.frames
                if frame[0] == "/all/os/to" and frame[1] == ["new-1", "report"]]

    def heartbeat(self, version):
        self.bridge.handle("/hb", ["new-1", -1, version, 1], NODE_IP)

    def answer(self):
        # the node's report arrives, which ends the pending request
        self.bridge.pending["report"].clear()
        self.sender.frames.clear()

    async def test_a_first_heartbeat_asks_once(self):
        self.heartbeat("abc1234")
        self.assertEqual(len(self.report_requests()), 1)

    async def test_an_unchanged_version_never_asks_again(self):
        self.heartbeat("abc1234")
        self.answer()
        for _ in range(3):
            self.heartbeat("abc1234")
        self.assertEqual(self.report_requests(), [])

    async def test_a_changed_version_asks_once_not_on_every_beat(self):
        self.heartbeat("abc1234")
        self.answer()
        self.heartbeat("def5678")
        self.assertEqual(len(self.report_requests()), 1)
        self.answer()
        self.heartbeat("def5678")
        self.heartbeat("def5678")
        self.assertEqual(self.report_requests(), [])
        self.assertEqual(self.state.devices["new-1"]["version"], "def5678")


if __name__ == "__main__":
    unittest.main()
