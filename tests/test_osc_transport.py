#!/usr/bin/env python3
from project_fixture import project_path, data_root
"""Living regressions for Dashboard OSC routing and shutdown containment."""

import asyncio
import errno
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "dashboard"))

from osc_bridge import OSCBridge  # noqa: E402
from server import Dashboard  # noqa: E402
from state import InstallationState  # noqa: E402


class RecordingSender:
    def __init__(self, failure=None):
        self.failure = failure
        self.frames = []
        self.closed = False

    def sendto(self, packet, destination):
        if self.failure is not None:
            raise self.failure
        self.frames.append((packet, destination))

    def close(self):
        self.closed = True


class OscTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = InstallationState(data_root(str(project_path(self.temporary.name))))
        self.events = []
        self.bridge = OSCBridge(
            self.state,
            lambda kind, data=None: self.events.append((kind, data)),
            listen_port=15550,
            send_port=16660,
            target="255.255.255.255",
        )

    async def asyncTearDown(self):
        self.bridge.close()
        await self.state.close()
        self.temporary.cleanup()

    async def test_errno_49_does_not_truncate_first_heartbeat(self):
        failure = OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")
        failing = RecordingSender(failure)
        self.bridge._source_for_peer = lambda _peer: "192.0.2.100"
        self.bridge._new_sender = lambda _source=None: failing

        uid = "b8:27:eb:b4:64:79"
        self.bridge.handle("/hb", [uid, -1, "dbb1bf3", 1, -41], "192.0.2.103")
        self.bridge.send_physical("/all/os/to", [uid, "report"])

        device = self.state.devices[uid]
        self.assertTrue(device["online"])
        self.assertEqual(device["ip"], "192.0.2.103")
        self.assertEqual(device["version"], "dbb1bf3")
        self.assertEqual(device["engine_alive"], 1)
        self.assertIn(uid, self.state.device_registry)
        kinds = [kind for kind, _data in self.events]
        self.assertIn("heartbeat", kinds)
        self.assertIn("device_update", kinds)
        self.assertIn("state", kinds)
        errors = [data for kind, data in self.events
                  if kind == "osc_transport_error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["errno"], errno.EADDRNOTAVAIL)
        self.assertEqual(errors[0]["destination"], "255.255.255.255")
        self.assertNotIn("osc_out", kinds)

    async def test_destination_selects_lan_or_loopback_sender(self):
        loopback = RecordingSender()
        lan = RecordingSender()
        self.bridge.sender = loopback
        self.bridge.lan_sender = lan

        self.bridge.send_physical("/all/os/to", ["physical", "report"])
        self.bridge.set_target("127.0.0.1")
        self.bridge.send("/all/os/master", [0.5])

        self.assertEqual(
            [destination for _packet, destination in lan.frames],
            [("255.255.255.255", 16660)],
        )
        self.assertEqual(
            [destination for _packet, destination in loopback.frames],
            [("127.0.0.1", 16660)],
        )

    async def test_peer_discovery_is_cached_and_failure_rebinds_for_later_send(self):
        sources = iter(("192.0.2.100", "198.51.100.100"))
        probes = []
        senders = {}

        def discover(peer):
            probes.append(peer)
            return next(sources)

        def sender_for(source=None):
            sender = RecordingSender(
                OSError(errno.EADDRNOTAVAIL, "route changed")
                if source == "192.0.2.100" else None)
            senders[source] = sender
            return sender

        self.bridge._source_for_peer = discover
        self.bridge._new_sender = sender_for
        self.bridge.observe_lan_peer("192.0.2.103")
        self.bridge.observe_lan_peer("192.0.2.103")
        self.assertEqual(probes, ["192.0.2.103"])

        self.bridge.send_physical("/all/os/to", ["physical", "report"])
        self.assertEqual(self.bridge.lan_source, "198.51.100.100")
        self.assertEqual(len(senders["198.51.100.100"].frames), 0)

        self.bridge.send_physical("/all/os/to", ["physical", "report"])
        self.assertEqual(
            [destination for _packet, destination
             in senders["198.51.100.100"].frames],
            [("255.255.255.255", 16660)],
        )

    async def test_source_probe_prefers_the_directly_attached_interface(self):
        probe = mock.MagicMock()
        probe.__enter__.return_value = probe
        probe.getsockname.return_value = ("192.0.2.100", 54321)

        with mock.patch("osc_bridge.socket.socket", return_value=probe):
            source = self.bridge._source_for_peer("192.0.2.103")

        self.assertEqual(source, "192.0.2.100")
        probe.setsockopt.assert_called_once_with(
            socket.SOL_SOCKET, socket.SO_DONTROUTE, 1)
        probe.connect.assert_called_once_with(("192.0.2.103", 9))

    async def test_source_probe_falls_back_for_a_routed_venue(self):
        direct = mock.MagicMock()
        direct.__enter__.return_value = direct
        direct.connect.side_effect = OSError(errno.ENETUNREACH, "not directly attached")
        routed = mock.MagicMock()
        routed.__enter__.return_value = routed
        routed.getsockname.return_value = ("198.51.100.100", 54321)

        with mock.patch(
                "osc_bridge.socket.socket", side_effect=(direct, routed)):
            source = self.bridge._source_for_peer("203.0.113.10")

        self.assertEqual(source, "198.51.100.100")
        routed.connect.assert_called_once_with(("203.0.113.10", 9))


class DashboardShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_runs_every_cleanup_stage_after_failures(self):
        dashboard = Dashboard.__new__(Dashboard)
        sleeper = asyncio.create_task(asyncio.sleep(60))
        dashboard.tasks = {sleeper}
        calls = []

        async def failing_supervisor():
            calls.append("supervisor")
            raise OSError(errno.EADDRNOTAVAIL, "send failed")

        class Osc:
            def close(self):
                calls.append("osc")
                raise OSError("close failed")

        class State:
            async def close(self):
                calls.append("state")

        dashboard.stop_supervisor = failing_supervisor
        dashboard.osc = Osc()
        dashboard.state = State()

        await dashboard.stop()

        self.assertTrue(sleeper.cancelled())
        self.assertEqual(calls, ["supervisor", "osc", "state"])

    async def test_already_off_supervisor_emits_no_osc(self):
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.state = type(
            "State", (), {"data": {"supervisor": {"mode": "off"}}})()
        dashboard.sim_process = None
        dashboard.supervisor_generation = 0
        calls = []

        async def terminate():
            calls.append("terminate")

        dashboard.terminate_supervisor_process = terminate
        dashboard.clear_audition_devices = lambda: calls.append("clear")
        dashboard.restore_live_state = lambda: calls.append("restore")

        await dashboard.stop_supervisor()

        self.assertEqual(calls, ["terminate", "clear"])


class DistributionUrlRoutingTests(unittest.TestCase):
    def test_localhost_distribution_url_prefers_direct_lan_source(self):
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.args = SimpleNamespace(public_url=None, port=8080)
        dashboard.state = SimpleNamespace(devices={
            "imani": {"ip": "192.168.0.103"},
        })
        ws = SimpleNamespace(
            url=SimpleNamespace(scheme="ws", hostname="localhost"),
            headers={"host": "localhost:8080"},
        )

        with mock.patch(
                "server.source_for_peer",
                return_value="192.168.0.100") as discover:
            url = dashboard.public_url(ws, "imani")

        self.assertEqual(url, "http://192.168.0.100:8080")
        discover.assert_called_once_with("192.168.0.103")

    @staticmethod
    def _dashboard():
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.args = SimpleNamespace(public_url=None, port=8080)
        dashboard.state = SimpleNamespace(devices={
            "imani": {"ip": "192.168.0.103"},
        })
        return dashboard

    @staticmethod
    def _ws(hostname, host=None):
        return SimpleNamespace(
            url=SimpleNamespace(scheme="ws", hostname=hostname),
            headers={"host": host or f"{hostname}:8080"},
        )

    def test_unspecified_request_address_derives_device_reachable_url(self):
        # A dashboard browsed at 0.0.0.0 (or ::) must not hand that address to a
        # node — the node resolves it as itself and every fetch fails with `err`.
        # Incident 2026-08-17, eiko Maple.
        for hostname, host in (("0.0.0.0", "0.0.0.0:8080"), ("::", "[::]:8080")):
            with self.subTest(hostname=hostname):
                dashboard = self._dashboard()
                with mock.patch(
                        "server.source_for_peer",
                        return_value="192.168.0.100"):
                    url = dashboard.public_url(self._ws(hostname, host), "imani")
                self.assertEqual(url, "http://192.168.0.100:8080")

    def test_loopback_literal_derives_device_reachable_url(self):
        dashboard = self._dashboard()
        with mock.patch("server.source_for_peer", return_value="192.168.0.100"):
            url = dashboard.public_url(self._ws("127.0.0.1"), "imani")
        self.assertEqual(url, "http://192.168.0.100:8080")

    def test_lan_request_address_is_advertised_verbatim(self):
        dashboard = self._dashboard()
        url = dashboard.public_url(self._ws("192.168.0.100"), "imani")
        self.assertEqual(url, "http://192.168.0.100:8080")

    def test_unresolvable_hostname_is_left_alone(self):
        # A venue may reach the dashboard by a name the nodes also resolve, so a
        # non-IP host header is passed through rather than derived.
        dashboard = self._dashboard()
        url = dashboard.public_url(self._ws("studio.local"), "imani")
        self.assertEqual(url, "http://studio.local:8080")

    def test_unspecified_address_without_device_route_names_the_remedy(self):
        dashboard = self._dashboard()
        dashboard.state.devices["imani"] = {}
        with self.assertRaises(ValueError) as caught:
            dashboard.public_url(self._ws("0.0.0.0", "0.0.0.0:8080"), "imani")
        self.assertIn("--public-url", str(caught.exception))


class RunScriptUrlBannerTests(unittest.TestCase):
    def test_run_script_never_advertises_the_bind_address(self):
        script = (REPO / "run.sh").read_text()

        # --port must reach the printed URL; the banner used to hard-code 8080.
        self.assertIn('--port=*) PORT="${arg#--port=}"', script)
        self.assertIn('[ "$prev" = "--port" ] && PORT="$arg"', script)
        # The printed URL is resolved, never the bound wildcard address.
        self.assertNotIn('echo "==> Dashboard on http://0.0.0.0', script)
        self.assertIn("lan_addresses()", script)

    def _banner(self, addresses, port="5580"):
        # Source run.sh (it stops after defining functions) and print the
        # banner for a faked address list, so no dashboard starts.
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; print_banner "$2" "$3"', "_",
             str(REPO / "run.sh"), port, addresses],
            capture_output=True, text=True, check=True)
        return result.stdout

    def test_banner_says_what_to_open_and_how_to_quit(self):
        one = self._banner("192.168.1.20")
        several = self._banner("192.168.1.20\n10.0.0.7")
        none = self._banner("")
        for text in (one, several, none):
            self.assertIn("Ctrl-C to quit", text)
            self.assertNotIn("0.0.0.0", text)
            self.assertLessEqual(len(text.splitlines()), 4, text)
        self.assertIn("open http://192.168.1.20:5580/ (or http://localhost:5580/ on this machine)", one)
        self.assertIn("      http://192.168.1.20:5580/\n      http://10.0.0.7:5580/\n", several)
        self.assertIn("open http://localhost:5580/", none)
        self.assertIn("no LAN address", none)

    def test_banner_follows_the_port(self):
        self.assertIn("http://10.1.1.2:9000/", self._banner("10.1.1.2", "9000"))

    def test_uvicorn_running_line_names_no_address(self):
        import logging
        from server import quiet_running_line
        record = logging.LogRecord(
            "uvicorn.error", logging.INFO, __file__, 1,
            "Uvicorn running on %s://%s:%d (Press CTRL+C to quit)",
            ("http", "0.0.0.0", 5580), None)
        record.color_message = "Uvicorn running on bold (Press CTRL+C to quit)"
        self.assertTrue(quiet_running_line(record))
        self.assertEqual(record.getMessage(), "Uvicorn running")
        self.assertNotIn("color_message", record.__dict__)
        other = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1,
                                  "Started server process [%d]", (1,), None)
        quiet_running_line(other)
        self.assertEqual(other.getMessage(), "Started server process [1]")

    def test_run_script_and_server_share_the_dedicated_default_port(self):
        # 8080 was intercepted locally on a Mac with web content filtering (67/30).
        script = (REPO / "run.sh").read_text()
        with mock.patch.object(sys, "argv", ["server.py"]):
            from server import parse_args
            self.assertEqual(parse_args().port, 5580)
        self.assertIn("\nPORT=5580\n", script)


class MonitorTransportLogTests(unittest.TestCase):
    def test_system_panel_has_bounded_transport_error_log(self):
        monitor = (REPO / "dashboard" / "static" / "js" / "monitor.js").read_text()
        style = (REPO / "dashboard" / "static" / "css" / "style.css").read_text()

        self.assertIn('ws.on("osc_transport_error"', monitor)
        self.assertIn("TRANSPORT_ERROR_LIMIT = 50", monitor)
        self.assertIn("data-monitor-transport-error-log", monitor)
        self.assertIn('role="log" aria-live="polite"', monitor)
        self.assertIn(".monitor-system-error-log", style)


if __name__ == "__main__":
    unittest.main()
