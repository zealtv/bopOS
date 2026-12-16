"""Wi-Fi strict validation, stdin helper, redaction and fleet convergence."""
import asyncio
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "python"), str(REPO / "dashboard"), str(REPO / "tools")]
sys.dont_write_bytecode = True
from python import wifi_config as wifi
from server import Dashboard
from osc_bridge import OSCBridge
from state import InstallationState
import simfleet
from pythonosc.osc_message import OscMessage


def request(secret=None):
    return {"networks": [{"ssid": "show", "hidden": True,
                          "enabled": True, "psk": secret}]}


def observed(secret=True):
    return {"managed": True, "active": "show",
            "networks": [{"ssid": "show", "hidden": True, "enabled": True,
                          "secret": secret}], "unmanaged": ["imager-net"]}


def v1_observed(secret=True, country="GB"):
    """What a v1.0.0 node reports: the same object plus its Wi-Fi country."""
    return dict(observed(secret), country=country)


class ValidationTests(unittest.TestCase):
    def test_each_whole_request_rejection(self):
        good = request("x" * 8)
        bad = [None, [], {}, {"country": "GB"}, dict(good, extra=True),
               dict(good, country=[]), dict(good, country=None), dict(good, networks={}),
               dict(good, networks=[]), dict(good, networks=good["networks"] * 2)]
        row = good["networks"][0]
        bad_rows = [{}, None, dict(row, extra=1)]
        for key in row:
            missing = dict(row); missing.pop(key); bad_rows.append(missing)
        for key, values in {"ssid": [None, "", "x" * 33, "é" * 17, "\ud800"],
                            "hidden": [0, 1, None, "true"], "enabled": [0, 1, None, "false", False],
                            "psk": [False, 123, "x" * 7, "x" * 64, "é" * 8, "x" * 7 + "\n", "x" * 7 + "\x7f"]}.items():
            bad_rows.extend(dict(row, **{key: value}) for value in values)
        bad.extend(dict(good, networks=[item]) for item in bad_rows)
        for index, value in enumerate(bad):
            with self.subTest(case=index), self.assertRaises(ValueError):
                wifi.validate(value)

    def test_country_is_optional_and_ignored(self):
        good = request("x" * 8)
        # A v1.0.0 dashboard still sends one; whatever it says, it is dropped.
        for country in ("GB", "AU", "ZZ", "gb", "98", ""):
            with self.subTest(country=country):
                self.assertEqual(wifi.validate(dict(good, country=country)), good)
        self.assertEqual(wifi.validate(good), good)
        self.assertNotIn("country", wifi.metadata(wifi.validate(dict(good, country="AU"))))

    def test_bounds_and_keep_secret(self):
        for size in (8, 63):
            wifi.validate(request(" " * size))
        wifi.validate(dict(request(), networks=[dict(request()["networks"][0], ssid="é" * 16)]), {"é" * 16})
        self.assertEqual(wifi.validate(request(), {"show"}), request())
        with self.assertRaises(ValueError):
            wifi.validate(request(), set())

    def test_projection_drops_secrets_everywhere(self):
        dirty = observed(); dirty["psk"] = "private"; dirty["networks"][0]["psk"] = "private"
        self.assertEqual(wifi.redacted(dirty), observed())
        self.assertEqual(wifi.redacted({"managed": False, "psk": "private"}), {"managed": False})
        self.assertEqual(wifi.clean_list(request("private")), wifi.metadata(request()))
        self.assertEqual(wifi.clean_list({"country": [], "networks": []}), {"networks": []})
        # A country anywhere in an observation is dropped, from a node or a file.
        self.assertEqual(wifi.redacted(v1_observed()), observed())
        self.assertEqual(wifi.redacted(v1_observed(country="98")), observed())
        self.assertEqual(wifi.redacted(dict(observed(), country=["x"])), observed())
        self.assertEqual(wifi.clean_list(dict(request(), country="AU")), wifi.metadata(request()))
        self.assertEqual(wifi.legacy_country(v1_observed(country="AU")), "AU")
        for value in (observed(), v1_observed(country="98"), v1_observed(country="au"),
                      dict(v1_observed(), managed=False), {"managed": False}, None, []):
            self.assertIsNone(wifi.legacy_country(value))
        secret = "wifi-" + uuid.uuid4().hex
        self.assertNotIn(secret, repr(OSCBridge._safe_wifi_args("/os/report", ['{"wifi":{"psk":"' + secret])))
        args = OSCBridge._safe_wifi_args("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(observed()), secret])
        self.assertEqual(len(args), 5)
        self.assertNotIn(secret, repr(args))


class HelperTests(unittest.TestCase):
    def test_receipt_pipe_phases_and_large_redacted_state(self):
        with tempfile.TemporaryDirectory() as root:
            helper = Path(root) / "helper"
            real_popen = subprocess.Popen
            def popen(argv, **kwargs):
                self.assertEqual(argv[:2], ["sudo", "-n"])
                return real_popen(argv[2:], **kwargs)
            cases = [(code, {"managed": False}, phase) for code, phase in
                     ((2, "invalid"), (3, "unavailable"), (1, "failed"), (0, "failed"))]
            large = observed()
            large["unmanaged"] = ["fixture-%05d" % index for index in range(5000)]
            self.assertGreater(len(json.dumps(large)), 65536)
            cases.append((0, large, "applied"))
            for code, state, phase in cases:
                helper.write_text("#!" + sys.executable + "\nimport sys,json\n"
                                  "sys.stdin.readline()\n"
                                  "state=" + repr(state) + "\n"
                                  "print(json.dumps(state), flush=True)\n"
                                  "if state['managed']: sys.stdin.read()\n"
                                  "raise SystemExit(" + str(code) + ")\n")
                helper.chmod(0o755)
                receipts = []
                with self.subTest(phase=phase), \
                        mock.patch.object(wifi, "helper_status", return_value=observed()), \
                        mock.patch.object(wifi.subprocess, "Popen", side_effect=popen):
                    result = wifi.apply(json.dumps(request()), str(helper),
                                        receipt=lambda *args: receipts.append(args))
                self.assertEqual(result[1], phase)
                self.assertEqual(receipts, [result])
                if phase == "applied":
                    self.assertEqual(result[2], large)

    def test_helper_exit_after_the_receipt_reaches_the_node_journal(self):
        # The receipt has gone out by then, so stdout (the node's journal) is the
        # only place a handover failure shows. Only the fixed lines pass.
        with tempfile.TemporaryDirectory() as root:
            helper = Path(root) / "helper"
            real_popen = subprocess.Popen
            def popen(argv, **kwargs):
                return real_popen(argv[2:], **kwargs)
            for code, expected in (
                    (4, "Wi-Fi helper exited 4\nbopos-set-wifi: handover failed; old profile restored\n"),
                    (5, "Wi-Fi helper exited 5\nbopos-set-wifi: replacement inactive after delete\n"),
                    (1, "Wi-Fi helper exited 1\n"),
                    (0, "")):
                notes = {4: "bopos-set-wifi: handover failed; old profile restored",
                         5: "bopos-set-wifi: replacement inactive after delete"}.get(code, "")
                helper.write_text("#!" + sys.executable + "\nimport sys,json\n"
                                  "sys.stdin.readline()\n"
                                  "print(json.dumps(" + repr(observed()) + "), flush=True)\n"
                                  "sys.stdin.read()\n"
                                  "sys.stderr.write('fixture-private-secret\\n" + notes + "\\n')\n"
                                  "raise SystemExit(" + str(code) + ")\n")
                helper.chmod(0o755)
                output = io.StringIO()
                with self.subTest(code=code), contextlib.redirect_stdout(output), \
                        mock.patch.object(wifi, "helper_status", return_value=observed()), \
                        mock.patch.object(wifi.subprocess, "Popen", side_effect=popen):
                    result = wifi.apply(json.dumps(request()), str(helper), receipt=lambda *args: None)
                self.assertEqual(result[:2], ("ok", "applied"))
                self.assertEqual(output.getvalue(), expected)

    def test_actual_fake_executable_stdin_no_arguments_and_node_receipt(self):
        # Use a subprocess, rather than mocking its result, to verify the seam.
        import test_log_config as node_fixture
        node = node_fixture.bopos
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            secret = "wifi-" + uuid.uuid4().hex
            helper = root / "fake-helper"
            capture = root / "stdin.json"
            activated = root / "activated"
            helper.write_text("#!" + sys.executable + "\nimport sys,json\n"
                              "from pathlib import Path\n"
                              "state=" + repr(observed()) + "\n"
                              "if sys.argv[1:] != ['--status']:\n"
                              " assert sys.argv[1:]==[]\n"
                              " value=json.loads(sys.stdin.readline())\n"
                              " Path(" + repr(str(capture)) + ").write_text(json.dumps(value))\n"
                              "print(json.dumps(state), flush=True)\n"
                              "if sys.argv[1:] != ['--status']:\n"
                              " sys.stdin.read()\n"
                              " Path(" + repr(str(activated)) + ").touch()\n")
            helper.chmod(0o755)
            real_run = subprocess.run
            real_popen = subprocess.Popen
            calls = []
            def run(argv, **kwargs):
                calls.append(list(argv))
                return real_run(argv[2:], **kwargs)
            def popen(argv, **kwargs):
                if argv[:2] == ["sudo", "-n"]:
                    calls.append(list(argv))
                    argv = argv[2:]
                return real_popen(argv, **kwargs)
            reply = node_fixture.ReplySocket()
            sendto = reply.sendto
            def receipt_sent(*args):
                self.assertTrue(capture.exists())
                self.assertFalse(activated.exists())
                return sendto(*args)
            reply.sendto = receipt_sent
            output = io.StringIO()
            with mock.patch.object(node.wifi_config.subprocess, "run", side_effect=run), \
                    mock.patch.object(node.wifi_config.subprocess, "Popen", side_effect=popen), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                # Node calls its module directly; inject only the executable path.
                apply = node.wifi_config.apply
                state = SimpleNamespace(uid="node-a")
                reported = []
                def report_after_activation(*args):
                    # The outcome report waits for the helper to activate.
                    self.assertTrue(activated.exists())
                    reported.append(args)
                with mock.patch.object(node.wifi_config, "apply", side_effect=lambda payload, **kw: apply(payload, str(helper), **kw)), \
                        mock.patch.object(node, "report_reply", side_effect=report_after_activation):
                    self.assertTrue(node.apply_wifi_config(json.dumps(request(secret)), reply, "192.0.2.1", state))
            self.assertEqual(reported, [(reply, "192.0.2.1", state)])
            self.assertEqual(calls, [["sudo", "-n", str(helper), "--status"], ["sudo", "-n", str(helper)]])
            self.assertEqual(json.loads(capture.read_text()), request(secret))
            self.assertNotIn(secret, output.getvalue() + repr(reply.calls))
            self.assertEqual(reply.calls[0][0][2:5], ["node-a", "ok", "applied"])
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["activated", "fake-helper", "stdin.json"])
            reply = node_fixture.ReplySocket()
            with mock.patch.object(node.wifi_config, "helper_status", return_value=observed()), \
                    mock.patch.object(node, "active_patch_path", return_value=None), \
                    mock.patch.object(node, "audio_report", return_value={}), \
                    mock.patch.object(node, "BOPOS_DIR", str(root)):
                node.report_reply(reply, "192.0.2.1", node_fixture.Node(str(root)))
            report = json.loads(reply.calls[0][0][2])
            self.assertEqual(report["wifi"], observed())
            self.assertNotIn(secret, repr(reply.calls))

    def test_outcome_report_follows_only_an_applied_push(self):
        import test_log_config as node_fixture
        node = node_fixture.bopos
        state = SimpleNamespace(uid="node-a")
        for result in (("ok", "applied", observed()), ("err", "invalid", {"managed": False}),
                       ("err", "failed", observed())):
            with self.subTest(result=result[:2]), \
                    mock.patch.object(node, "development_allowed", return_value=True), \
                    mock.patch.object(node.wifi_config, "apply", return_value=result), \
                    mock.patch.object(node, "report_reply") as reported:
                node.apply_wifi_config("{}", "reply", "192.0.2.1", state)
                self.assertEqual(reported.call_count, 1 if result[0] == "ok" else 0)

    def test_outcome_report_runs_under_the_admin_lock(self):
        # A second push takes the lock to activate; a report read after that
        # would show its half-applied state.
        import test_log_config as node_fixture
        node = node_fixture.bopos
        state = SimpleNamespace(uid="node-a")
        held = []
        def report(*_args):
            held.append(node.admin_lock.locked())
        with mock.patch.object(node, "development_allowed", return_value=True), \
                mock.patch.object(node.wifi_config, "apply", return_value=("ok", "applied", observed())), \
                mock.patch.object(node, "report_reply", side_effect=report):
            self.assertTrue(node.apply_wifi_config("{}", "reply", "192.0.2.1", state))
        self.assertEqual(held, [True])
        self.assertFalse(node.admin_lock.locked())

    def test_outcome_report_that_cannot_be_sent_is_dropped_not_raised(self):
        # The push can take the link down, so the host may be unreachable.
        import test_log_config as node_fixture
        node = node_fixture.bopos
        state = SimpleNamespace(uid="node-a")
        output = io.StringIO()
        with mock.patch.object(node, "development_allowed", return_value=True), \
                mock.patch.object(node.wifi_config, "apply", return_value=("ok", "applied", observed())), \
                mock.patch.object(node, "report_reply", side_effect=OSError(101, "Network is unreachable")), \
                contextlib.redirect_stdout(output):
            self.assertTrue(node.apply_wifi_config("{}", "reply", "192.0.2.1", state))
        self.assertIn("Network is unreachable", output.getvalue())
        self.assertFalse(node.admin_lock.locked())

    def test_helper_phases_and_no_secret_missing_keep(self):
        for code, phase in ((0, "applied"), (2, "invalid"), (3, "unavailable"), (1, "failed")):
            with mock.patch.object(wifi, "helper_status", return_value=observed()), \
                    mock.patch.object(wifi.subprocess, "run", return_value=SimpleNamespace(returncode=code, stdout=json.dumps(observed()))):
                result = wifi.apply(json.dumps(request()))
            self.assertEqual(result[:2], ("ok" if code == 0 else "err", phase))
        with mock.patch.object(wifi, "helper_status", return_value=observed(False)), mock.patch.object(wifi.subprocess, "run") as run:
            self.assertEqual(wifi.apply(json.dumps(request()))[:2], ("err", "invalid"))
            run.assert_not_called()
        with mock.patch.object(wifi, "helper_status", return_value={"managed": False}):
            self.assertEqual(wifi.apply(json.dumps(request()))[:2], ("err", "unavailable"))
        with mock.patch.object(wifi.subprocess, "run", side_effect=OSError):
            self.assertEqual(wifi.helper_status(), {"managed": False})

    def test_installed_helper_seam_strict_and_unavailable(self):
        environment = dict(os.environ, PYTHONPATH=str(REPO / "python"))
        for args, payload, code in ((["--status"], "", 0), ([], json.dumps(request("x" * 8)), 3),
                                    ([], "{}", 2), (["secret-arg"], "", 2), ([], " " * 65537, 2)):
            result = subprocess.run([sys.executable, str(REPO / "systemd/bopos-set-wifi"), *args],
                                    input=payload, capture_output=True, text=True, env=environment)
            self.assertEqual(result.returncode, code)
            self.assertEqual(json.loads(result.stdout), {"managed": False})
            self.assertEqual(result.stderr, "bopos-set-wifi status: Unavailable\n"
                             if args == ["--status"] else "")


class FleetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        args = SimpleNamespace(data_dir=self.temp.name, devices_file=None, listen_port=0,
                               send_port=0, osc_target="255.255.255.255", public_url="http://localhost",
                               assets_dir=str(REPO / "assets"), patches_dir=str(REPO / "patches"))
        self.dashboard = Dashboard(args)
        self.events = []
        self.dashboard.osc.broadcast = lambda kind, data=None: self.events.append((kind, copy.deepcopy(data)))
        self.dashboard.osc._sender_for = lambda destination: SimpleNamespace(sendto=lambda packet, target: self.frames.append(packet))
        self.frames = []
        device = self.dashboard.state._runtime_device("node-a")
        device.update(online=True, ip="192.0.2.1", report={"wifi": observed(False)})
        self.dashboard.state.devices["node-a"] = device
        self.messages = []
        async def send_json(message): self.messages.append(message)
        self.ws = SimpleNamespace(send_json=send_json)
        # WebSocket objects are hashable (SimpleNamespace isn't).
        self.ws = type("WS", (), {"send_json": staticmethod(send_json)})()

    async def asyncTearDown(self):
        self.dashboard.osc.close()
        await self.dashboard.state.close()

    async def test_confirmation_redaction_files_and_changed_keep(self):
        dash = self.dashboard
        secret = "wifi-" + uuid.uuid4().hex
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret)}}, self.ws)
        self.assertEqual(self.messages[-1], {"type": "wifi_confirm", "data": {"passphrases": 1}})
        self.assertEqual(self.frames, [])
        self.assertFalse(Path(dash.wifi_secrets.path).exists())
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        sent = json.loads(OscMessage(self.frames[-1]).params[2])
        self.assertEqual(sent, request(secret))
        self.assertEqual(Path(dash.wifi_secrets.path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(Path(dash.wifi_secrets.path).read_text())["secrets"], {"show": secret})
        dash.state._write_json(dash.state.site_path("test"), dash.state.site_document())
        public = await dash.public_state()
        self.assertEqual(public["devices"]["node-a"]["wifi_sync"], "sending…")
        self.assertNotIn(secret, json.dumps(public) + json.dumps(self.messages) + json.dumps(self.events))
        for file in Path(self.temp.name).rglob("*"):
            if file.is_file() and file != Path(dash.wifi_secrets.path):
                self.assertNotIn(secret, file.read_text())
        dirty = observed(); dirty["networks"][0]["psk"] = secret
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(dirty)], "192.0.2.1")
        self.assertNotIn(secret, json.dumps(self.events))
        self.assertEqual((await dash.public_device(dash.state.devices["node-a"]))["wifi_sync"], "in sync")
        self.messages.clear(); self.frames.clear()
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request()}}, self.ws)
        self.assertNotIn("wifi_confirm", [message["type"] for message in self.messages])
        self.assertIsNone(json.loads(OscMessage(self.frames[-1]).params[2])["networks"][0]["psk"])
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(observed())], "192.0.2.1")
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret + "2")}}, self.ws)
        self.assertEqual(self.messages[-1]["type"], "wifi_confirm")
        reloaded = InstallationState(self.temp.name)
        self.assertEqual(reloaded.data["wifi"], wifi.metadata(request()))
        await reloaded.close()

    async def test_chips_timeout_and_public_report_redaction(self):
        dash = self.dashboard; device = dash.state.devices["node-a"]
        dash.state.data["wifi"] = wifi.metadata(request())
        self.assertEqual(dash.wifi_sync(device), "needs passphrase")
        device["report"]["wifi"] = {"managed": False}
        self.assertEqual(dash.wifi_sync(device), "no Wi-Fi")
        device["report"]["wifi"] = observed()
        self.assertEqual(dash.wifi_sync(device), "in sync")
        # The country follows the router, not the push: it never counts (Bob, 2026-11-24).
        device["report"]["wifi"]["country"] = "AU"
        self.assertEqual(dash.wifi_sync(device), "in sync")
        device["report"]["wifi"]["networks"][0]["enabled"] = not device["report"]["wifi"]["networks"][0]["enabled"]
        self.assertEqual(dash.wifi_sync(device), "differs")
        device["report"]["wifi"] = observed()
        dash.osc.set_wifi_config("node-a", request())
        dash.osc._expire_wifi_apply("node-a")
        self.assertEqual(dash.wifi_sync(device), "error")
        secret = "wifi-" + uuid.uuid4().hex
        report = {"uid": "node-a", "wifi": dict(observed(), psk=secret)}
        dash.osc.handle("/os/report", [json.dumps(report)], "192.0.2.1")
        self.assertNotIn(secret, json.dumps(self.events) + json.dumps(await dash.public_state()))
        dash.state._write_json(dash.state.site_path("venue"), dash.state.site_document())
        dash.state.data["wifi"] = {"networks": []}
        dash.state.select_site("venue")
        self.assertEqual(dash.state.data["wifi"], {"networks": []})

    async def test_a_report_after_a_timed_out_push_replaces_the_timeout_receipt(self):
        # Field report, 2026-12-09: boxes whose reports listed exactly the
        # dashboard's networks still read "error" from an earlier push's timeout.
        dash = self.dashboard; device = dash.state.devices["node-a"]
        dash.state.data["wifi"] = wifi.metadata(request())
        dash.osc.set_wifi_config("node-a", request())
        dash.osc._expire_wifi_apply("node-a")
        # A real timeout with no report since still reads as an error.
        self.assertEqual(dash.wifi_sync(device), "error")
        self.report(observed())
        self.assertEqual(dash.wifi_sync(device), "in sync")
        self.assertEqual((await dash.public_device(device))["wifi_sync"], "in sync")
        # A later report that differs reads as differing, not as the old error.
        dash.osc.set_wifi_config("node-a", request())
        dash.osc._expire_wifi_apply("node-a")
        differing = observed()
        differing["networks"][0]["enabled"] = not differing["networks"][0]["enabled"]
        self.report(differing)
        self.assertEqual(dash.wifi_sync(device), "differs")
        # A report without Wi-Fi settles nothing about the timed-out push.
        dash.osc.set_wifi_config("node-a", request())
        dash.osc._expire_wifi_apply("node-a")
        dash.osc.handle("/os/report", [json.dumps({"uid": "node-a"})], "192.0.2.1")
        self.assertEqual(dash.wifi_sync(device), "error")

    def live_adoption(self):
        """Node-a is on an Imager profile; push a list that adopts that network."""
        dash = self.dashboard; device = dash.state.devices["node-a"]
        imager = {"managed": True, "active": "imager-net", "networks": [], "unmanaged": ["imager-net"]}
        adopted = {"managed": True, "active": "imager-net", "unmanaged": [],
                   "networks": [{"ssid": "imager-net", "hidden": False, "enabled": True, "secret": True}]}
        device["report"]["wifi"] = imager
        dash.state.data["wifi"] = {"networks": [{"ssid": "imager-net", "hidden": False, "enabled": True}]}
        dash.osc.set_wifi_config("node-a", {"networks": [dict(dash.state.data["wifi"]["networks"][0], psk=None)]})
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(adopted)], "192.0.2.1")
        return device, imager, adopted

    def report(self, wifi):
        self.dashboard.osc.handle("/os/report", [json.dumps({"uid": "node-a", "wifi": wifi})], "192.0.2.1")

    async def test_receipt_for_a_live_handover_is_not_shown_in_sync_until_the_node_reports(self):
        dash = self.dashboard
        device, imager, adopted = self.live_adoption()
        self.assertEqual(dash.wifi_sync(device), "joining…")
        self.assertEqual((await dash.public_device(device))["wifi_sync"], "joining…")
        # A report the dashboard asked for mid-handover (say, on the box coming
        # back online) can predate the helper's delete: it settles nothing.
        dash.osc.request("node-a", "report")
        self.report(dict(imager, networks=adopted["networks"]))
        self.assertEqual(dash.wifi_sync(device), "joining…")
        # The node's own outcome report, adopted profile gone: the handover took.
        self.report(adopted)
        self.assertEqual(dash.wifi_sync(device), "in sync")
        self.assertNotIn("wifi_handover", device)
        self.assertEqual(dash.osc._wifi_handover_timeouts, {})

    async def test_outcome_report_with_the_old_profile_kept_shows_kept_old_network(self):
        dash = self.dashboard
        device, imager, adopted = self.live_adoption()
        self.report(dict(imager, networks=adopted["networks"]))
        self.assertEqual(dash.wifi_sync(device), "kept old network")
        self.assertEqual(dash.osc._wifi_handover_timeouts, {})
        # It holds until the old profile goes, or the next push.
        self.report(dict(imager, networks=adopted["networks"]))
        self.assertEqual(dash.wifi_sync(device), "kept old network")
        dash.osc.set_wifi_config("node-a", {"networks": []})
        self.assertNotIn("wifi_handover", device)

    async def test_no_report_after_a_live_handover_shows_no_report_and_asks_again(self):
        dash = self.dashboard
        device, imager, adopted = self.live_adoption()
        self.frames.clear()
        dash.osc._expire_wifi_handover("node-a")
        self.assertEqual(dash.wifi_sync(device), "no report")
        self.assertEqual([OscMessage(frame).params[1:2] for frame in self.frames], [["report"]])
        # Past the wait, even an asked-for report is the outcome.
        self.report(dict(imager, networks=adopted["networks"]))
        self.assertEqual(dash.wifi_sync(device), "kept old network")
        self.report(adopted)
        self.assertEqual(dash.wifi_sync(device), "in sync")

    async def test_a_box_back_online_after_a_handover_is_asked_for_a_report(self):
        # Power-cycled after the switch: its heartbeat returns, no outcome report.
        dash = self.dashboard
        device, imager, adopted = self.live_adoption()
        dash.osc._expire_wifi_handover("node-a")
        dash.osc.pending["report"].clear()
        # Same version as before: only the return from offline can be the cue.
        device.update(online=False, version="abc1234")
        self.frames.clear()
        dash.osc.handle("/hb", ["node-a", -1, "abc1234", 1], "192.0.2.1")
        self.assertTrue(dash.state.devices["node-a"]["online"])
        self.assertIn(["node-a", "report"], [OscMessage(frame).params[:2] for frame in self.frames])
        self.report(adopted)
        self.assertEqual(dash.wifi_sync(device), "in sync")

    async def test_a_push_that_does_not_move_the_live_link_is_in_sync_on_its_receipt(self):
        dash = self.dashboard; device = dash.state.devices["node-a"]
        dash.state.data["wifi"] = wifi.metadata(request())
        device["report"]["wifi"] = observed()  # on owned "show"; "imager-net" is saved, unlisted
        dash.osc.set_wifi_config("node-a", request())
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(observed())], "192.0.2.1")
        self.assertEqual(dash.wifi_sync(device), "in sync")
        self.assertNotIn("wifi_handover", device)

    def wifi_requests(self):
        for message in map(OscMessage, self.frames):
            if message.params[1:2] == ["wifi-config"]:
                yield message.params[0], json.loads(message.params[2])

    async def test_v1_node_gets_the_country_it_reported_and_a_new_node_none(self):
        dash = self.dashboard
        legacy = copy.deepcopy(dash.state.devices["node-a"])
        legacy["uid"], legacy["ip"] = "node-b", "192.0.2.2"
        dash.state.devices["node-b"] = legacy
        # node-a reports as a current node (no country); node-b as a v1.0.0 node.
        dash.osc.handle("/os/report", [json.dumps({"uid": "node-a", "wifi": observed(False)})], "192.0.2.1")
        dash.osc.handle("/os/report", [json.dumps({"uid": "node-b", "wifi": v1_observed(False, "AU")})], "192.0.2.2")
        self.assertIsNone(dash.osc.legacy_wifi_country("node-a"))
        self.assertEqual(dash.osc.legacy_wifi_country("node-b"), "AU")
        # The country never reaches the UI state or a stored file.
        public = await dash.public_state()
        self.assertNotIn("country", json.dumps(public))
        secret = "wifi-" + uuid.uuid4().hex
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret)}}, self.ws)
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        sent = {uid: plan for uid, plan in self.wifi_requests()}
        self.assertEqual(sent["node-a"], request(secret))
        self.assertEqual(sent["node-b"], dict(request(secret), country="AU"))
        self.assertNotIn("country", dash.state.data["wifi"])
        # A v1.0.0 receipt carries the country it kept; a later report without one
        # (the node was updated) stops the echo.
        dash.osc.handle("/os/wifi-config", ["node-b", "ok", "applied", json.dumps(v1_observed(country="AU"))], "192.0.2.2")
        self.assertEqual(dash.osc.legacy_wifi_country("node-b"), "AU")
        self.assertNotIn("country", dash.state.devices["node-b"]["report"]["wifi"])
        dash.osc.handle("/os/report", [json.dumps({"uid": "node-b", "wifi": observed()})], "192.0.2.2")
        self.assertIsNone(dash.osc.legacy_wifi_country("node-b"))
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(observed())], "192.0.2.1")
        self.frames.clear()
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request()}}, self.ws)
        sent = [plan for _, plan in self.wifi_requests()]
        self.assertEqual(len(sent), 2)
        self.assertTrue(all("country" not in plan for plan in sent))

    def add_legacy_node(self):
        dash = self.dashboard
        legacy = copy.deepcopy(dash.state.devices["node-a"])
        legacy["uid"], legacy["ip"] = "node-b", "192.0.2.2"
        dash.state.devices["node-b"] = legacy
        return dash.osc

    async def test_a_receipt_alone_teaches_a_v1_nodes_country(self):
        # No report came first: only the /os/wifi-config receipt can set it.
        osc = self.add_legacy_node()
        self.assertIsNone(osc.legacy_wifi_country("node-b"))
        osc.handle("/os/wifi-config", ["node-b", "ok", "applied", json.dumps(v1_observed(country="AU"))], "192.0.2.2")
        self.assertEqual(osc.legacy_wifi_country("node-b"), "AU")

    async def test_an_unmanaged_receipt_clears_the_remembered_country(self):
        # The report said AU; a receipt that says the node has no Wi-Fi
        # management leaves nothing to echo, and the node isn't pushed anyway.
        osc = self.add_legacy_node()
        osc.handle("/os/report", [json.dumps({"uid": "node-b", "wifi": v1_observed(country="AU")})], "192.0.2.2")
        self.assertEqual(osc.legacy_wifi_country("node-b"), "AU")
        osc.handle("/os/wifi-config", ["node-b", "err", "invalid", json.dumps({"managed": False})], "192.0.2.2")
        self.assertIsNone(osc.legacy_wifi_country("node-b"))
        self.assertEqual(self.dashboard.state.devices["node-b"]["report"]["wifi"], {"managed": False})

    async def test_a_report_without_a_uid_is_matched_to_the_device_at_that_address(self):
        osc = self.add_legacy_node()
        osc.handle("/os/report", [json.dumps({"wifi": v1_observed(country="AU")})], "192.0.2.2")
        self.assertEqual(osc.legacy_wifi_country("node-b"), "AU")
        self.assertIsNone(osc.legacy_wifi_country("node-a"))

    async def test_files_that_carry_a_country_still_load_without_it_in_memory(self):
        dash = self.dashboard
        row = {"ssid": "show", "hidden": True, "enabled": True}
        document = dash.state.durable()
        document["wifi"] = {"country": "AU", "networks": [row]}
        dash.state._write_json(dash.state.path, document)
        reloaded = InstallationState(self.temp.name)
        self.addAsyncCleanup(reloaded.close)
        self.assertEqual(reloaded.data["wifi"], {"networks": [row]})
        # Nothing the dashboard publishes carries a country or the old picker's list.
        dash.state.data["wifi"] = reloaded.data["wifi"]
        public = await dash.public_state()
        self.assertEqual(public["wifi"], {"networks": [row]})
        self.assertNotIn("wifi_countries", public)

    async def test_a_file_carrying_a_country_still_carries_it_after_a_save(self):
        dash = self.dashboard
        row = {"ssid": "show", "hidden": True, "enabled": True}
        dash.state.save()
        document = dash.state.durable()
        document["wifi"] = {"country": "AU", "networks": [row]}
        dash.state._write_json(dash.state.path, document)
        reloaded = InstallationState(self.temp.name)
        self.addAsyncCleanup(reloaded.close)
        # Even after the list is edited, the file's own country is written back.
        reloaded.data["wifi"] = {"networks": [dict(row, enabled=False)]}
        reloaded.save()
        stored = json.loads(Path(reloaded.path).read_text())["wifi"]
        self.assertEqual(stored, {"country": "AU", "networks": [dict(row, enabled=False)]})

    async def test_a_file_carrying_no_country_gets_the_placeholder_on_a_save(self):
        dash = self.dashboard
        row = {"ssid": "show", "hidden": True, "enabled": True}
        for carried in ({"networks": [row]}, {"country": "au", "networks": [row]},
                        {"country": 44, "networks": [row]}):
            with self.subTest(carried=carried):
                dash.state.save()
                document = dash.state.durable()
                document["wifi"] = carried
                dash.state._write_json(dash.state.path, document)
                reloaded = InstallationState(self.temp.name)
                reloaded.save()
                stored = json.loads(Path(reloaded.path).read_text())["wifi"]
                await reloaded.close()
                self.assertEqual(stored, {"country": "GB", "networks": [row]})

    async def test_a_v1_dashboard_reads_a_file_this_build_writes_with_its_networks(self):
        # The model is v1.0.0's own clean_list (below): it needs a stored country.
        dash = self.dashboard
        row = {"ssid": "show", "hidden": True, "enabled": True}
        dash.state.data["wifi"] = {"networks": [row]}
        dash.state.save()
        stored = json.loads(Path(dash.state.path).read_text())["wifi"]
        self.assertEqual(stored, {"country": "GB", "networks": [row]})
        self.assertEqual(self.v1_clean_list(stored), stored)
        # ... and a list this build holds in memory, without it, is what v1.0.0 loses.
        self.assertEqual(self.v1_clean_list(dash.state.data["wifi"]), {"country": "GB", "networks": []})

    @staticmethod
    def v1_clean_list(value):
        """The part of v1.0.0's wifi_config.clean_list that matters here (COUNTRIES cut to two codes)."""
        countries = {"GB", "AU"}
        if not isinstance(value, dict) or not isinstance(value.get("country"), str) or value.get("country") not in countries:
            return {"country": "GB", "networks": []}
        rows = value.get("networks")
        if not isinstance(rows, list):
            return {"country": "GB", "networks": []}
        cleaned = []
        for row in rows:
            cleaned.append({"ssid": row["ssid"], "hidden": row["hidden"], "enabled": row["enabled"]})
        return {"country": value["country"], "networks": cleaned}

    async def test_changed_secret_survives_restart_until_acknowledged(self):
        dash = self.dashboard
        device = dash.state.devices["node-a"]
        device.update(online=False, report={"wifi": observed()})
        secret = "wifi-" + uuid.uuid4().hex
        # Offline changes save without transmitting; later sends still warn.
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret)}}, self.ws)
        from wifi_secrets import WifiSecrets
        reloaded = WifiSecrets(self.temp.name)
        self.assertEqual(reloaded.pending, {"node-a": {"show"}})
        dash.wifi_secrets = reloaded
        device["online"] = True
        self.assertEqual(dash.wifi_sync(device), "differs")
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request()}}, self.ws)
        self.assertEqual(self.messages[-1]["type"], "wifi_confirm")
        self.assertFalse(self.frames)
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        self.assertEqual(json.loads(OscMessage(self.frames[-1]).params[2]), request(secret))
        dash.osc.handle("/os/wifi-config", ["node-a", "ok", "applied", json.dumps(observed())], "192.0.2.1")
        self.assertEqual(WifiSecrets(self.temp.name).pending, {})

    async def test_confirmation_cannot_be_bypassed_and_same_network_is_counted_once(self):
        dash = self.dashboard
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        self.assertFalse(self.frames)
        secret = "wifi-" + uuid.uuid4().hex
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret)}}, self.ws)
        device = copy.deepcopy(dash.state.devices["node-a"])
        device["uid"] = "node-b"
        dash.state.devices["node-b"] = device
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        confirmations = [message for message in self.messages if message["type"] == "wifi_confirm"]
        self.assertEqual(confirmations, [{"type": "wifi_confirm", "data": {"passphrases": 1}}])
        self.assertEqual(len(self.frames), 2)

    async def test_invalid_secret_file_is_preserved_and_blocks_send(self):
        dash = self.dashboard
        from wifi_secrets import WifiSecrets
        path = Path(dash.wifi_secrets.path)
        path.parent.mkdir()
        path.write_text("broken")
        dash.wifi_secrets = WifiSecrets(self.temp.name)
        secret = "wifi-" + uuid.uuid4().hex
        await dash.handle_ws({"type": "set_wifi_networks", "data": {"config": request(secret)}}, self.ws)
        await dash.handle_ws({"type": "send_wifi_networks", "data": {"confirmed": True}}, self.ws)
        self.assertEqual(path.read_text(), "broken")
        self.assertFalse(self.frames)
        self.assertEqual(self.messages[-1]["type"], "error")


class SimulatorTests(unittest.TestCase):
    def test_simulated_receipts_reports_logs_and_unmanaged_adoption(self):
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(report_port=5550); fleet.start_monotonic = 0; fleet.tty = False
        frames = []
        fleet.sock = SimpleNamespace(sendto=lambda packet, target: frames.append(OscMessage(packet)))
        device = simfleet.Device("node-a", "sim", 0, "abc")
        secret = "wifi-" + uuid.uuid4().hex
        logs = io.StringIO()
        with contextlib.redirect_stdout(logs):
            fleet.uid_admin(device, "wifi-config", [json.dumps(request(secret))], ("127.0.0.1", 5550))
            self.assertEqual(frames[-2].params[:3], ["node-a", "ok", "applied"])
            self.assertEqual(frames[-1].address, "/os/report")  # the outcome, after the receipt
            self.assertEqual(json.loads(frames[-1].params[0])["wifi"], device.wifi)
            fleet.uid_admin(device, "wifi-config", [json.dumps(request())], ("127.0.0.1", 5550))
            self.assertEqual(frames[-2].params[:3], ["node-a", "ok", "applied"])
            adopt = request(); adopt["networks"][0]["ssid"] = "imager-net"
            fleet.uid_admin(device, "wifi-config", [json.dumps(adopt)], ("127.0.0.1", 5550))
            self.assertEqual(device.wifi["unmanaged"], [])
            fleet.send_report(device, ("127.0.0.1", 5550))
        self.assertNotIn(secret, logs.getvalue() + repr(vars(device)) + repr([frame.params for frame in frames]))
        before = len(frames)
        fleet.uid_admin(device, "wifi-config", [json.dumps(request())], ("127.0.0.1", 5550))
        self.assertEqual(frames[-1].params[1:3], ["err", "invalid"])
        self.assertEqual(len(frames), before + 1)  # a refused push sends no report
        wired = simfleet.Device("node-b", "wired", 1, "abc", wired=True)
        fleet.uid_admin(wired, "wifi-config", [json.dumps(request(secret))], ("127.0.0.1", 5550))
        self.assertEqual(frames[-1].params[1:3], ["err", "unavailable"])

    def test_simulated_node_accepts_a_request_with_or_without_a_country_and_reports_none(self):
        fleet = simfleet.SimFleet.__new__(simfleet.SimFleet)
        fleet.args = SimpleNamespace(report_port=5550); fleet.start_monotonic = 0; fleet.tty = False
        frames = []
        fleet.sock = SimpleNamespace(sendto=lambda packet, target: frames.append(OscMessage(packet)))
        device = simfleet.Device("node-a", "sim", 0, "abc")
        self.assertNotIn("country", device.wifi)
        with contextlib.redirect_stdout(io.StringIO()):
            for extra in ({}, {"country": "AU"}, {"country": "ZZ"}):
                fleet.uid_admin(device, "wifi-config", [json.dumps(dict(request("x" * 8), **extra))],
                                ("127.0.0.1", 5550))
                self.assertEqual(frames[-2].params[1:3], ["ok", "applied"])
                self.assertNotIn("country", device.wifi)
                self.assertNotIn("country", json.loads(frames[-2].params[3]))


if __name__ == "__main__":
    unittest.main()
