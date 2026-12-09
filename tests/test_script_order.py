#!/usr/bin/env python3
"""The dashboard's helper libraries load before the script that opens the socket.

`dashboard-events.js` opens the socket and renders the first `state` snapshot,
and the event loop can deliver that snapshot during the fetch of any script
that loads after it. Whatever `render()` calls must already exist by then, so
the pure helper libraries sit ahead of `control-surface.js` and
`dashboard-events.js` (`bug-8-snapshot-before-paramspec`). The browser journey
`verify_snapshot_before_libraries.py` proves the behaviour; this pins the order.
"""
import re
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
INDEX = Path(__file__).resolve().parents[1] / "dashboard" / "static" / "index.html"
LIBRARIES = ("paramspec.js", "value-box.js", "precision-field.js", "param-generator.js")


class ScriptOrder(unittest.TestCase):
    def test_libraries_load_before_the_socket_opens(self):
        scripts = re.findall(r'<script src="/js/([^"]+)"', INDEX.read_text(encoding="utf-8"))
        for library in LIBRARIES:
            self.assertIn(library, scripts)
            for later in ("control-surface.js", "dashboard-events.js"):
                self.assertLess(scripts.index(library), scripts.index(later),
                                f"{library} must load before {later}")


if __name__ == "__main__":
    unittest.main()
