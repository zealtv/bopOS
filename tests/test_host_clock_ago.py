#!/usr/bin/env python3
"""bug-2-clock-skew-automation: "N s ago" text measures host timestamps
against host time (ws.js HostClock), not a browser clock that may differ.

Browser-free: `ago` is cut out of dashboard.js and run in Node."""

import json
import os
import re
import subprocess
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
STATIC = os.path.join(REPO, "dashboard", "static", "js")


def run_ago(epoch, browser_skew_ms, with_host_clock=True):
    with open(os.path.join(STATIC, "dashboard.js"), encoding="utf-8") as handle:
        source = handle.read()
    match = re.search(r"^function ago\(epoch\) \{.*?^\}", source,
                      re.S | re.M)
    assert match, "dashboard.js no longer defines ago(epoch)"
    script = """
global.window = global;
const hostMs = 1700000000000;
const realNow = Date.now;
Date.now = () => hostMs + %(skew)d;           // the browser's skewed clock
if (%(hostClock)s) window.HostClock = {now: () => Date.now() - %(skew)d};
%(ago)s
process.stdout.write(JSON.stringify(ago(%(epoch)r)));
""" % {"skew": browser_skew_ms, "ago": match.group(0), "epoch": epoch,
       "hostClock": "true" if with_host_clock else "false"}
    result = subprocess.run(["node", "-e", script], check=True,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


class AgoUsesHostTimeTests(unittest.TestCase):
    seen = 1700000000 - 90   # host last saw the device 90 s before "now"

    def test_skewed_browser_clock_does_not_change_the_age(self):
        for skew in (60000, 2500, -60000):
            self.assertEqual(run_ago(self.seen, skew), "1m ago", skew)

    def test_without_a_host_clock_it_falls_back_to_the_browser_clock(self):
        self.assertEqual(run_ago(self.seen, 0, with_host_clock=False), "1m ago")
        self.assertEqual(run_ago(self.seen, 60000, with_host_clock=False),
                         "2m ago")


if __name__ == "__main__":
    unittest.main()
