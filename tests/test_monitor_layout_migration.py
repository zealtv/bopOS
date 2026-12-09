#!/usr/bin/env python3
"""The Monitor has no Globals tab; layouts saved while it existed still load.

Event lead moved to the Settings tab (`dashboard-ux-followups/event-lead-to-settings`).
A browser that saved its Monitor layout earlier may name `globals` as the
active tab, in either pane, or in `activeByPane`. `loadLayout` must drop it and
still return every remaining tab exactly once. The real `MONITOR_TABS` and
`loadLayout` source is lifted out of `monitor.js` and run under Node.
"""

import json
import os
import re
import subprocess
import unittest

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
TABS = ["out", "in", "send", "reports", "system", "modules"]


def read(relative):
    with open(os.path.join(REPO, relative), encoding="utf-8") as source:
        return source.read()


def load_layout(saved):
    """Run monitor.js's own loadLayout against a stored value (None = nothing)."""
    source = read("dashboard/static/js/monitor.js")
    start = source.index('  const STORAGE_KEY')
    end = source.index("  const layout = loadLayout();")
    lifted = source[start:end]
    probe = (
        "const store = %s;\n"
        "const localStorage = {getItem: () => store};\n"
        "%s\n"
        "process.stdout.write(JSON.stringify({layout: loadLayout(), tabs: MONITOR_TABS}));"
    ) % (json.dumps(None if saved is None else json.dumps(saved)), lifted)
    done = subprocess.run(["node", "-e", probe], check=True, capture_output=True,
                          text=True, cwd=REPO)
    return json.loads(done.stdout)


class MonitorLayoutMigrationTests(unittest.TestCase):
    def assert_clean(self, layout):
        both = layout["panes"]["left"] + layout["panes"]["right"]
        self.assertEqual(sorted(both), sorted(TABS))
        self.assertNotIn("globals", both)
        self.assertIn(layout["active"], TABS)
        for pane in ("left", "right"):
            chosen = layout["activeByPane"].get(pane)
            if layout["panes"][pane]:
                self.assertIn(chosen, layout["panes"][pane])

    def test_tab_list_has_no_globals(self):
        self.assertEqual(load_layout(None)["tabs"], TABS)
        source = read("dashboard/static/js/monitor.js")
        self.assertNotIn("globals", source.lower())

    def test_fresh_browser_gets_every_tab(self):
        self.assert_clean(load_layout(None)["layout"])

    def test_layout_saved_with_globals_active_and_first(self):
        saved = {"collapsed": False, "active": "globals", "height": 300,
                 "panes": {"left": ["globals"] + TABS, "right": []},
                 "activeByPane": {"left": "globals", "right": None}, "splitRatio": 50}
        layout = load_layout(saved)["layout"]
        self.assert_clean(layout)
        self.assertEqual(layout["active"], "out")
        self.assertEqual(layout["activeByPane"]["left"], layout["panes"]["left"][0])
        self.assertFalse(layout["collapsed"])
        self.assertEqual(layout["height"], 300)

    def test_layout_saved_with_globals_alone_in_a_pane(self):
        saved = {"collapsed": True, "active": "in", "height": 320,
                 "panes": {"left": ["globals"], "right": ["in", "send"]},
                 "activeByPane": {"left": "globals", "right": "in"}, "splitRatio": 40}
        layout = load_layout(saved)["layout"]
        self.assert_clean(layout)
        self.assertEqual(layout["active"], "in")
        self.assertEqual(layout["splitRatio"], 40)

    def test_layout_saved_with_globals_in_the_right_pane(self):
        saved = {"collapsed": True, "active": "out", "height": 320,
                 "panes": {"left": ["out", "in"], "right": ["globals", "system"]},
                 "activeByPane": {"left": "out", "right": "globals"}, "splitRatio": 50}
        layout = load_layout(saved)["layout"]
        self.assert_clean(layout)
        self.assertEqual(layout["activeByPane"]["right"], "system")

    def test_corrupt_storage_still_gives_a_full_layout(self):
        layout = load_layout("not an object")["layout"]
        self.assert_clean(layout)

    def test_event_lead_control_lives_in_settings_only(self):
        html = read("dashboard/static/index.html")
        settings = html[html.index('id="tab-settings"'):html.index('id="tab-show"')]
        self.assertEqual(html.count('id="event-lead-ms"'), 1)
        self.assertIn('id="event-lead-ms"', settings)
        self.assertNotIn("monitor-global-controls", html)
        self.assertNotRegex(html, r"data-monitor-tab=.globals")
        monitor = read("dashboard/static/js/monitor.js")
        self.assertNotIn("event-lead", monitor)
        self.assertNotIn("set_event_lead", monitor)
        self.assertIn("set_event_lead", read("dashboard/static/js/settings-tab.js"))


if __name__ == "__main__":
    unittest.main()
