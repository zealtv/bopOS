from project_fixture import project_path, data_root
"""Durable tests for the shared live parameter replay and automation."""

import copy
import asyncio
import json
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "python", ROOT / "dashboard"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

import manifest  # noqa: E402
import live_params  # noqa: E402
from osc_bridge import OSCBridge  # noqa: E402
from python.paramgen import GeneratorEngine, parse_message  # noqa: E402
from server import Dashboard  # noqa: E402
from state import InstallationState  # noqa: E402


class LiveParameterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bopos-live-params-")
        self.root = Path(self.temp.name)
        self.patches = self.root / "patches"
        self.alpha = self.make_patch("alpha", [
            {"name": "gain", "kind": "float", "min": 0, "max": 1},
            {"name": "count", "kind": "int", "min": 0, "max": 8},
            {"name": "gate", "kind": "toggle"},
            {"name": "mode", "kind": "enum", "options": ["dry", "wet"]},
            {"name": "voice", "kind": "text"},
            {"name": "wobble", "kind": "float", "min": 0, "max": 1},
        ])
        self.make_patch("beta", [
            {"name": "gain", "kind": "float", "min": -1, "max": 1},
        ])
        self.state = InstallationState(data_root(str(project_path(self.root))))
        self.state.data["seats"] = {
            "1": self.seat(1, "one"),
            "2": self.seat(2, "two"),
            "3": self.seat(3, "three"),
        }
        self.state.data["groups"] = {
            "2": {"id": 2, "name": "Pair B"},
            "1": {"id": 1, "name": "Pair A"},
        }
        self.state.seats["1"]["groups"] = [1, 2]
        self.state.seats["2"]["groups"] = [1, 2]
        self.state.data["device_registry"] = {
            uid: {"uid": uid, "alias": uid, "device_enabled": True}
            for uid in ("one", "two", "three")
        }
        self.state.data["devices"] = {
            uid: self.state._runtime_device(uid) for uid in ("one", "two", "three")
        }
        for uid, device in self.state.devices.items():
            seat = self.state.seat_for_uid(uid)
            device["id"] = seat["id"]
        self.state.data["fleet_patch"] = {"name": "alpha", "fingerprint": "sha256:x"}
        self.sent = []
        self.broadcasts = []
        self.osc = OSCBridge(self.state, lambda *_args: None, 0, 0, "127.0.0.1")
        self.osc.send = lambda address, args=(): self.sent.append(
            (address, copy.deepcopy(list(args))))
        self.dashboard = Dashboard.__new__(Dashboard)
        self.dashboard.state = self.state
        self.dashboard.osc = self.osc
        self.dashboard.patches_dir = str(self.patches)

        async def broadcast(kind, data=None):
            self.broadcasts.append((kind, copy.deepcopy(data)))

        self.dashboard.broadcast = broadcast
        self.saved = 0
        real_save = self.state.save

        def counted_save():
            self.saved += 1
            real_save()

        self.state.save = counted_save


    def tearDown(self):
        self.temp.cleanup()


    @staticmethod
    def seat(seat_id, uid):
        return {
            "id": seat_id, "name": uid, "positions": [], "params": {},
            "groups": [], "bound": uid,
        }


    def make_patch(self, name, params):
        path = self.patches / name
        path.mkdir(parents=True)
        (path / "main.bin").write_bytes(b"engine")
        written, error = manifest.write_atomic(path, {
            "engine": "test", "entrypoint": "main.bin", "params": params,
        })
        self.assertIsNone(error)
        return written


    def test_replay_derives_fade_expiry_and_preserves_generator_timestamps(self):
        seat = self.state.seats["1"]
        seat["params"].update(gain=0.8, count=7, wobble=0.4)
        old = time.time() - 2
        lfo_sent = time.time() - 100
        self.osc.automation["1"] = {
            "gain": {"args": [0.8, "100ms"], "kind": "fade",
                     "from": 0.1, "sent_at": old},
            "count": {"args": ["loop", 1, "1s", 7, "1s"], "kind": "loop",
                      "sent_at": lfo_sent},
            "wobble": {"args": ["lfo", "sine", 0, 1, "4s"], "kind": "lfo",
                       "sent_at": lfo_sent, "phase_at_send_ms": 125},
        }
        before = copy.deepcopy(self.osc.automation)

        self.dashboard.replay_live_params_for_seat(seat)

        messages = dict(self.sent)
        self.assertEqual(messages["/1/p/gain"], [0.8])
        self.assertEqual(messages["/1/p/count"], ["loop", 1, "1s", 7, "1s"])
        self.assertEqual(messages["/1/p/wobble"], ["lfo", "sine", 0, 1, "4s"])
        self.assertEqual(self.osc.automation, before)


    def test_stop_estimate_writes_one_canonical_durable_value(self):
        seat = self.state.seats["1"]
        declaration = self.dashboard.live_param_declaration("gain", "alpha")
        self.osc.automation["1"] = {
            "gain": {"args": [1, "1s"], "kind": "fade",
                     "from": 0, "sent_at": 100.0}}

        changed = self.dashboard.store_stopped_automation(
            [seat], declaration, now=100.3333333)

        self.assertTrue(changed)
        self.assertEqual(self.saved, 1)
        self.assertEqual(seat["params"]["gain"], 0.333333)
        self.assertEqual(self.state.devices["one"]["params"]["gain"], 0.333333)

    async def test_failed_load_stop_rolls_back_and_reports_error_without_sending(self):
        path = project_path(self.root / "broken-data")
        original = b"broken installation JSON"
        path.write_bytes(original)
        failed_state = InstallationState(data_root(str(path)))
        self.assertTrue(failed_state._load_invalid)
        # Runtime targets may still exist in a failed-load session.
        failed_state.data["seats"] = self.state.seats
        failed_state.data["devices"] = self.state.devices
        failed_state.data["groups"] = self.state.data["groups"]
        failed_state.data["fleet_patch"] = self.state.data["fleet_patch"]
        self.state = failed_state
        self.dashboard.state = failed_state
        self.osc.state = failed_state
        self.dashboard.supervisor_lock = asyncio.Lock()
        self.state.devices["sim-1"] = {
            "uid": "sim-1", "virtual": True, "seat_id": 1, "params": {"gain": 0.4}}
        self.state.seats["1"]["params"] = {"gain": 0.2, "voice": "keep"}
        self.state.seats["2"].pop("params")
        self.state.devices["one"]["params"] = {"gain": 0.3}
        self.osc.automation = {
            str(seat_id): {"gain": {"args": [1, "1s"], "kind": "fade",
                                   "from": 0, "sent_at": 100.0}}
            for seat_id in (1, 2)
        }
        before_seats = copy.deepcopy(self.state.seats)
        before_devices = copy.deepcopy(self.state.devices)
        before_automation = copy.deepcopy(self.osc.automation)
        ws = mock.Mock(send_json=mock.AsyncMock())
        with mock.patch("server.time.time", return_value=100.5):
            await self.dashboard.handle_ws({"type": "set_live_automation", "data": {
                "scope": "group", "id": 1, "name": "gain",
                "args": [{"type": "s", "value": "stop"}],
            }}, ws)
        self.assertEqual(self.state.seats, before_seats)
        self.assertEqual(self.state.devices, before_devices)
        self.assertEqual(self.osc.automation, before_automation)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.broadcasts, [])
        self.assertEqual(path.read_bytes(), original)
        ws.send_json.assert_awaited_once_with({
            "type": "error", "data": {
                "message": "Could not save the stopped parameter; no command was sent."}})
        # The handler returned normally; another request on this socket works.
        self.dashboard.osc.probe = mock.Mock(return_value=(True, None))
        await self.dashboard.handle_ws({"type": "monitor_probe", "data": {
            "uid": "one", "name": "patches"}}, ws)
        self.assertEqual(ws.send_json.await_count, 2)

    def test_stop_save_errors_restore_editor_shared_params(self):
        params = {"gain": 0.2}
        self.state.data["editor"] = {"params": params}
        target = {"id": 0, "automation_key": "editor", "editor": True,
                  "bound": None, "params": params}
        self.osc.automation["editor"] = {
            "gain": {"args": [1, "1s"], "kind": "fade", "from": 0,
                     "sent_at": 100.0}}
        declaration = self.dashboard.live_param_declaration("gain", "alpha")
        for error in (OSError("disk unavailable"), TypeError("bad value"),
                      ValueError("invalid value")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(self.state, "save", side_effect=error):
                    with self.assertRaises(type(error)):
                        self.dashboard.store_stopped_automation(
                            [target], declaration, now=100.5)
                self.assertIs(target["params"], params)
                self.assertIs(self.state.data["editor"]["params"], params)
                self.assertEqual(params, {"gain": 0.2})


    def test_fade_takeover_origin_matches_node_live_value(self):
        """The dashboard mirror must take over where the node generator is."""
        declaration = self.dashboard.live_param_declaration("gain", "alpha")

        for label, initial_args, elapsed_s in (
                ("static", [0.2], 0.25),
                ("mid-fade", [1.0, "1s"], 0.25),
                ("mid-lfo", ["lfo", "sine", 0.0, 1.0, "1s"], 0.25)):
            with self.subTest(label=label):
                node_now_ns = [100_000_000_000]
                node = GeneratorEngine(
                    lambda *_args: None, None, now_ns=lambda: node_now_ns[0])
                seat = self.seat(1, "one")
                seat["params"]["gain"] = 0.2
                self.osc.automation.clear()
                try:
                    node.apply("gain", parse_message([0.2], "f"), declaration)
                    with mock.patch(
                            "osc_bridge.time.monotonic_ns",
                            return_value=node_now_ns[0]):
                        self.osc.record_param_for(
                            [seat], "gain", initial_args, sent_at=1000.0,
                            persist=False, broadcast=False)
                    node.apply(
                        "gain", parse_message(initial_args, "f"), declaration)
                    node_now_ns[0] += int(elapsed_s * 1_000_000_000)
                    expected = node.current_value("gain")

                    with mock.patch(
                            "osc_bridge.time.monotonic_ns",
                            return_value=node_now_ns[0]):
                        self.osc.record_param_for(
                            [seat], "gain", [0.8, "1s"],
                            sent_at=1000.0 + elapsed_s,
                            persist=False, broadcast=False)

                    self.assertAlmostEqual(
                        self.osc.automation["1"]["gain"]["from"],
                        expected, places=6)
                finally:
                    node.close()


    # --- bug-3-free-lfo-estimate: a free LFO's held value is unknown --------

    FREE_SINE = ["lfo", "sine", 0.0, 1.0, "20s", "free"]
    SYNC_SINE = ["lfo", "sine", 0.0, 1.0, "20s"]

    def run_generator(self, args, sent_at=100.0, seats=None):
        seats = seats or [self.state.seats["1"]]
        # A synchronised LFO records the leader's phase at send time; pin it
        # so the estimate is a fixed number.
        with mock.patch("osc_bridge.time.monotonic_ns", return_value=0):
            self.osc.record_param_for(
                seats, "gain", args, sent_at=sent_at,
                persist=False, broadcast=False)

    def stop(self, now=105.0, seats=None):
        seats = seats or [self.state.seats["1"]]
        declaration = self.dashboard.live_param_declaration("gain", "alpha")
        return self.dashboard.store_stopped_automation(seats, declaration, now=now)

    def test_stop_of_a_free_lfo_stores_unknown_not_an_estimate(self):
        seat = self.state.seats["1"]
        seat["params"]["gain"] = 0.2
        self.run_generator(self.FREE_SINE)

        self.assertTrue(self.stop())

        self.assertIn("gain", seat["params"])
        self.assertIsNone(seat["params"]["gain"])
        self.assertIs(live_params.is_unknown(seat, "gain"), True)
        self.assertIn("gain", self.state.devices["one"]["params"])
        self.assertIsNone(self.state.devices["one"]["params"]["gain"])
        self.assertEqual(self.saved, 1)

    def test_stop_of_free_sample_and_hold_and_drift_stores_unknown(self):
        for shape in ("sh", "drift"):
            with self.subTest(shape=shape):
                seat = self.state.seats["1"]
                seat["params"]["gain"] = 0.2
                self.run_generator(["lfo", shape, 0.0, 1.0, "2s", "free"])
                self.stop()
                self.assertIsNone(seat["params"]["gain"])
                self.assertIn("gain", seat["params"])

    def test_stop_of_a_synchronised_lfo_still_stores_the_estimate(self):
        seat = self.state.seats["1"]
        seat["params"]["gain"] = 0.2
        self.run_generator(self.SYNC_SINE)

        self.stop(now=110.0)

        # Half a 20 s period into a 0-1 sine is its crest.
        self.assertAlmostEqual(seat["params"]["gain"], 1.0, places=2)

    def test_stop_of_a_fade_from_a_known_value_stores_the_estimate(self):
        seat = self.state.seats["1"]
        seat["params"]["gain"] = 0.0
        self.run_generator([1.0, "10s"])
        self.stop(now=105.0)
        self.assertAlmostEqual(seat["params"]["gain"], 0.5, places=3)

    def test_unknown_survives_the_project_file(self):
        seat = self.state.seats["1"]
        self.run_generator(self.FREE_SINE)
        self.stop()
        self.state.save()

        document = json.loads(project_path(self.root).read_text())
        stored = document["seats"]["1"]
        # An explicit null in the file, not a missing key.
        self.assertIn("gain", stored["params"])
        self.assertIsNone(stored["params"]["gain"])
        # And the loader keeps it: a seat read back from the file is still unknown.
        loaded = self.state.clean_seat(stored)
        self.assertIs(live_params.is_unknown(loaded, "gain"), True)

    def stopped_free_lfo(self):
        seat = self.state.seats["1"]
        seat["params"]["gain"] = 0.2
        self.run_generator(self.FREE_SINE)
        self.stop()
        self.assertTrue(live_params.is_unknown(seat, "gain"))
        # The wire command: it also ends the dashboard's record of the
        # generator, as it does in a running dashboard.
        with mock.patch("osc_bridge.time.monotonic_ns", return_value=0):
            self.osc.set_param_for([seat], 1, "gain", ["stop"])
        self.assertTrue(live_params.is_unknown(seat, "gain"))
        self.assertNotIn("gain", self.osc.automation.get("1", {}))
        return seat

    async def test_setting_the_parameter_clears_unknown(self):
        seat = self.stopped_free_lfo()
        self.dashboard.supervisor_lock = asyncio.Lock()
        ws = mock.Mock(send_json=mock.AsyncMock())

        await self.dashboard.handle_ws({"type": "set_live_param", "data": {
            "scope": "seat", "id": 1, "name": "gain", "value": 0.7}}, ws)

        self.assertEqual(seat["params"]["gain"], 0.7)
        self.assertEqual(self.state.devices["one"]["params"]["gain"], 0.7)

    def test_a_group_write_clears_unknown(self):
        seat = self.stopped_free_lfo()
        self.state.set_group_param(1, "gain", 0.4)
        self.assertEqual(seat["params"]["gain"], 0.4)

    def test_a_fade_destination_clears_unknown_and_the_fade_starts_unknown(self):
        seat = self.stopped_free_lfo()

        self.run_generator([1.0, "8s"], sent_at=200.0)

        self.assertEqual(seat["params"]["gain"], 1.0)
        entry = self.osc.automation["1"]["gain"]
        self.assertIsNone(entry["from"])
        self.assertIs(entry["from_unknown"], True)

    def test_a_fade_over_a_running_free_lfo_starts_unknown(self):
        seat = self.state.seats["1"]
        seat["params"]["gain"] = 0.2
        self.run_generator(self.FREE_SINE)

        self.run_generator([1.0, "8s"], sent_at=105.0)

        entry = self.osc.automation["1"]["gain"]
        self.assertIsNone(entry["from"])
        self.assertIs(entry["from_unknown"], True)

    def test_a_fade_with_an_explicit_origin_is_known(self):
        self.stopped_free_lfo()
        self.run_generator([0.25, 1.0, "8s"], sent_at=200.0)
        entry = self.osc.automation["1"]["gain"]
        self.assertEqual(entry["from"], 0.25)
        self.assertNotIn("from_unknown", entry)

    def test_a_fade_from_a_known_value_is_not_marked_unknown(self):
        self.state.seats["1"]["params"]["gain"] = 0.2
        self.run_generator([1.0, "8s"], sent_at=200.0)
        entry = self.osc.automation["1"]["gain"]
        self.assertEqual(entry["from"], 0.2)
        self.assertNotIn("from_unknown", entry)

    def test_stopping_a_fade_from_unknown_stays_unknown_until_it_completes(self):
        seat = self.stopped_free_lfo()
        self.run_generator([1.0, "8s"], sent_at=200.0)

        self.stop(now=204.0)
        self.assertIsNone(seat["params"]["gain"])

        # A fade that finished holds its destination, which every device holds.
        self.run_generator([0.5, "8s"], sent_at=300.0)
        self.stop(now=320.0)
        self.assertEqual(seat["params"]["gain"], 0.5)

    def test_a_new_generator_clears_unknown(self):
        for args in (self.SYNC_SINE, self.FREE_SINE, ["loop", 0, "1s", 1, "1s"]):
            with self.subTest(args=args):
                seat = self.stopped_free_lfo()
                self.run_generator(args, sent_at=200.0)
                self.assertFalse(live_params.is_unknown(seat, "gain"))
                self.assertNotIn("gain", seat["params"])
                self.assertNotIn("gain", self.state.devices["one"]["params"])

    def test_a_stopped_free_lfo_is_not_replayed_to_a_declaring_device(self):
        seat = self.stopped_free_lfo()
        seat["params"]["wobble"] = 0.3
        device = self.state.devices["one"]
        declarations = self.dashboard.live_control_declarations("alpha")
        self.sent.clear()

        self.osc._replay_declared_params(device, declarations, [], "127.0.0.1")

        addresses = [address for address, _args in self.sent]
        self.assertNotIn("/1/p/gain", addresses)
        # Everything else is still caught up, master included.
        self.assertIn("/1/p/wobble", addresses)
        self.assertIn("/1/os/master", addresses)
        # The marker is not turned into a default on the way past.
        self.assertIsNone(seat["params"]["gain"])
        self.assertIn("gain", seat["params"])

    def test_replay_live_params_sends_nothing_for_unknown(self):
        seat = self.stopped_free_lfo()
        seat["params"]["wobble"] = 0.3
        self.sent.clear()

        self.dashboard.replay_live_params_for_seat(seat)

        addresses = [address for address, _args in self.sent]
        self.assertNotIn("/1/p/gain", addresses)
        self.assertIn("/1/p/wobble", addresses)

    def test_stop_command_survives_argument_canonicalization(self):
        declaration = self.dashboard.live_param_declaration("gain", "alpha")

        self.assertEqual(
            live_params.canonicalize_args(declaration, ["stop"]),
            ["stop"])
