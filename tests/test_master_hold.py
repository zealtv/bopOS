#!/usr/bin/env python3
"""A node keeps the last master it heard and gives it to every engine start.

Contract sec 4.1/4.2: master is idempotent full state. An engine starts at its
own 1.0, so a master heard before the engine was listening, or before a patch
push or crash restarted it, used to be lost until the next master change. The
node now holds the latest master, stores it across reboots (a box set up over
the network boots without one at that level), and gives it to every new
engine: in the launch run context from the store, and on engine-ready replay
for each new engine instance (Pd never asks /config, so a restart between two
heartbeats has to be told apart by instance). With nothing stored, the engine
keeps its own 1.0.

Browser-free / node-protocol: imports bopos with pyOSC3's server/client faked,
like tests/test_engine_ready_replay.py, and builds a real NodeState over a
temporary BOPOS_DIR.
"""

import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / "python"
if str(PYTHON) not in sys.path:
    sys.path.insert(0, str(PYTHON))

import pyOSC3  # noqa: E402


class FakeServer:
    def __init__(self, _target):
        self.handlers = {}

    def addMsgHandler(self, address, callback):
        self.handlers[address] = callback

    def close(self):
        pass


class FakeClient:
    def connect(self, _target):
        pass

    def send(self, _message):
        pass


pyOSC3.OSCServer = FakeServer
pyOSC3.OSCClient = FakeClient
ORIGINAL_ARGV = sys.argv
sys.argv = ["bopos.py", "unknown"]

import bopos  # noqa: E402
import master_term  # noqa: E402
import runcontext  # noqa: E402
from store import Store  # noqa: E402

sys.argv = ORIGINAL_ARGV


class EngineClient:
    """The bopos->engine client: refuses while the engine is down, else records."""

    def __init__(self):
        self.refuse = False
        self.sent = []

    def connect(self, _target):
        pass

    def send(self, message):
        if self.refuse:
            raise pyOSC3.OSCClientError("while sending: [Errno 111] Connection refused")
        self.sent.append(pyOSC3.decodeOSC(message.getBinary()))


class ReplySocket:
    def sendto(self, _data, _target):
        pass


def packet(address, *args):
    message = pyOSC3.OSCMessage(address)
    for value in args:
        message.append(value)
    return message.getBinary()


class MasterHoldTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.client = EngineClient()
        client_patch = mock.patch.object(bopos, "client", self.client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        io_patch = mock.patch.object(bopos, "node_io", return_value=mock.Mock())
        io_patch.start()
        self.addCleanup(io_patch.stop)
        with bopos.param_replay_lock:
            bopos.latest_static_params.clear()
        # the store waits for master to stand still; keep the tests quick
        quiet = mock.patch.object(bopos, "MASTER_STORE_SECONDS", 0.05)
        quiet.start()
        self.addCleanup(quiet.stop)

    def store(self):
        return Store(os.path.join(self.root.name, "state", "store"))

    def stored(self):
        return self.store().get(master_term.STORE_KEY)

    def boot(self):
        """A node process starting over this test's state directory."""
        with mock.patch.object(bopos, "BOPOS_DIR", self.root.name):
            return bopos.NodeState()

    def hear(self, state, *args, selector="all"):
        return bopos.handle_lan_datagram(
            packet(f"/{selector}/os/master", *args), ("192.0.2.10", 4000),
            ReplySocket(), state)

    def settle(self, state):
        """Wait out the store's quiet period, however often it re-arms."""
        for _ in range(100):
            timer = state.master_flush
            if timer is None:
                return
            timer.join(5)
        self.fail("the master store never settled")

    def masters(self):
        # the engine port carries float32; compare at the six digits sent
        return [round(message[2], 6) for message in self.client.sent
                if message[0] == "/os/master"]

    def tick(self, state, delivered, alive=1, instance=("100", 1)):
        """One heartbeat's look at an engine run identified by `instance`."""
        self.client.sent.clear()
        with mock.patch.object(bopos, "engine_alive", return_value=alive), \
                mock.patch.object(bopos.engine_service, "instance", return_value=instance):
            return bopos.engine_context_tick(state, delivered)

    # --- every new engine gets the held master --------------------------------

    def test_a_master_heard_while_the_engine_is_down_reaches_it_at_start(self):
        state = self.boot()
        self.client.refuse = True
        self.assertTrue(self.hear(state, 0.0))
        self.assertEqual(self.client.sent, [])
        self.client.refuse = False
        delivered, _retry = self.tick(state, None)
        self.assertEqual(self.masters(), [0.0])
        self.assertEqual(delivered, ("100", 1))

    def test_a_restart_between_two_heartbeats_still_gets_master(self):
        # Pd never asks /config, and a push of the active patch, an audio
        # apply or Restart engine can stop and start it between two beats
        # that both see it alive: only the new instance tells them apart.
        state = self.boot()
        self.hear(state, 0.25)
        delivered, _ = self.tick(state, None, instance=("100", 1))
        self.assertEqual(self.masters(), [0.25])
        delivered, _ = self.tick(state, delivered, instance=("100", 1))
        self.assertEqual(self.masters(), [], "the same run is told once")
        delivered, _ = self.tick(state, delivered, instance=("207", 2))
        self.assertEqual(self.masters(), [0.25])
        self.assertEqual(delivered, ("207", 2))

    def test_a_refused_delivery_is_retried_soon_not_a_beat_later(self):
        state = self.boot()
        self.hear(state, 0.4)
        self.client.refuse = True
        delivered, retry = self.tick(state, None)
        self.assertIsNone(delivered)
        self.assertEqual(retry, bopos.CONTEXT_RETRY_SECONDS)
        self.assertLess(retry, 2.0)
        self.client.refuse = False
        delivered, retry = self.tick(state, delivered)
        self.assertEqual(self.masters(), [0.4])
        self.assertIsNone(retry)

    def test_an_unreadable_instance_delivers_once_until_the_engine_goes_down(self):
        state = self.boot()
        self.hear(state, 0.5)
        delivered, _ = self.tick(state, None, instance=None)
        self.assertEqual(self.masters(), [0.5])
        delivered, _ = self.tick(state, delivered, instance=None)
        self.assertEqual(self.masters(), [])
        delivered, _ = self.tick(state, delivered, alive=0, instance=None)
        self.assertIsNone(delivered)
        self.tick(state, delivered, instance=None)
        self.assertEqual(self.masters(), [0.5])

    def test_config_still_answers_with_the_held_master(self):
        # SuperCollider's reference patch asks /config; so will Pd once it does
        state = self.boot()
        self.hear(state, 0.6)
        self.client.sent.clear()
        with mock.patch.object(bopos, "node_state", state):
            bopos.config_callback()
        self.assertEqual(self.masters(), [0.6])

    def test_with_nothing_held_the_engine_keeps_its_own_level(self):
        state = self.boot()
        self.assertIsNone(state.master)
        self.tick(state, None)
        self.assertEqual(self.masters(), [])
        with mock.patch.object(bopos, "node_state", state):
            bopos.config_callback()
        self.assertEqual(self.masters(), [])

    # --- the launch context carries the stored master -------------------------

    def test_every_node_driven_engine_start_stores_the_latest_master_first(self):
        # the launcher reads the store, so a master still waiting out its
        # quiet period must be written before the engine is started
        state = self.boot()
        seen = []
        with mock.patch.object(bopos, "MASTER_STORE_SECONDS", 60), \
                mock.patch.object(bopos, "node_state", state), \
                mock.patch.object(bopos, "run_command",
                                  side_effect=lambda argv: seen.append(
                                      (argv[-2], self.stored())) or 0):
            self.hear(state, 0.35)
            self.assertEqual(self.stored(), [])
            bopos.start_engine()
            self.hear(state, 0.15)
            bopos.restart_engine_callback()
        self.assertEqual(seen, [("start", [0.35]), ("restart", [0.15])])

    def test_the_launch_context_carries_the_stored_master(self):
        self.store().put(master_term.STORE_KEY, [0.3])
        self.assertEqual(runcontext.resolve_master(self.root.name), 0.3)
        context = runcontext.generate("demo", repo_dir=self.root.name)
        self.assertEqual(context["master"], 0.3)
        with mock.patch.object(runcontext, "generate", return_value=context), \
                mock.patch("sys.argv", ["runcontext.py", "demo"]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            runcontext.main()
        self.assertIn("BOPOS_MASTER='0.3'", out.getvalue().splitlines())

    def test_with_nothing_stored_the_launch_context_has_no_master(self):
        self.assertIsNone(runcontext.resolve_master(self.root.name))
        for damaged in (["loud"], [1.5], [True]):
            with self.subTest(stored=damaged):
                self.store().put(master_term.STORE_KEY, damaged)
                self.assertIsNone(runcontext.resolve_master(self.root.name))

    def test_the_launcher_sends_master_to_pd_and_exports_it_to_other_engines(self):
        script = (REPO / "bash" / "run" / "engine.sh").read_text()
        pd_line = next(line for line in script.splitlines() if line.lstrip().startswith("pd -nogui"))
        self.assertIn("$MASTER_SEND\"", pd_line)
        self.assertIn('MASTER_SEND="; bopos-master $BOPOS_MASTER"', script)
        self.assertIn('if [ -n "$BOPOS_MASTER" ]', script)
        other = next(line for line in script.splitlines() if '"$ENGINE" "$PATCH_PATH' in line)
        self.assertIn('BOPOS_MASTER="$BOPOS_MASTER"', other)

    # --- storing ----------------------------------------------------------------

    def test_the_last_master_survives_a_reboot(self):
        state = self.boot()
        self.hear(state, 0.3)
        self.settle(state)
        self.assertEqual(self.stored(), [0.3])
        rebooted = self.boot()
        self.assertEqual(rebooted.master, 0.3)
        self.tick(rebooted, None)
        self.assertEqual(self.masters(), [0.3])

    def test_shutdown_and_reboot_store_a_master_still_settling(self):
        for callback in (bopos.shutdown_callback, bopos.reboot_callback):
            with self.subTest(callback=callback.__name__):
                state = self.boot()
                with mock.patch.object(bopos, "MASTER_STORE_SECONDS", 60), \
                        mock.patch.object(bopos, "node_state", state), \
                        mock.patch.object(bopos, "request_power_action", return_value=True):
                    self.hear(state, 0.8)
                    self.hear(state, 0.05)
                    callback()
                self.assertEqual(self.stored(), [0.05])
                self.assertIsNone(state.master_flush)

    def test_a_damaged_stored_master_is_ignored(self):
        for stored in (["loud"], [1.5], [-0.1], [True], [float("nan")], []):
            with self.subTest(stored=stored):
                self.store().put(master_term.STORE_KEY, stored)
                self.assertIsNone(self.boot().master)

    def test_a_fader_drag_writes_once_it_stands_still(self):
        state = self.boot()
        with mock.patch.object(state.store, "put", wraps=state.store.put) as put:
            for value in (0.9, 0.7, 0.5, 0.2):
                self.hear(state, value)
            self.settle(state)
        self.assertEqual(put.call_args_list, [mock.call(master_term.STORE_KEY, [0.2])])
        self.assertEqual(self.stored(), [0.2])

    def test_a_steady_stream_writes_nothing_until_it_stops(self):
        state = self.boot()
        with mock.patch.object(state.store, "put", wraps=state.store.put) as put:
            for step in range(8):
                self.hear(state, step / 10)
                time.sleep(bopos.MASTER_STORE_SECONDS / 2)
            put.assert_not_called()
            self.settle(state)
        self.assertEqual(put.call_args_list, [mock.call(master_term.STORE_KEY, [0.7])])

    def test_the_flush_timer_is_started_before_anyone_can_see_it(self):
        # settle() and flush_master() read master_flush; an unstarted timer
        # there makes join() raise "cannot join thread before it is started".
        state = self.boot()
        seen_unstarted = []
        real_timer = threading.Timer

        class WatchedTimer(real_timer):
            def start(inner):
                seen_unstarted.append(getattr(state, "master_flush", None) is inner)
                super().start()

        with mock.patch.object(bopos.threading, "Timer", WatchedTimer):
            self.hear(state, 0.4)
        self.settle(state)
        self.assertEqual(seen_unstarted, [False])

    def test_a_repeated_master_writes_nothing(self):
        # the dashboard re-asserts master whenever a box appears
        self.store().put(master_term.STORE_KEY, [0.6])
        state = self.boot()
        with mock.patch.object(state.store, "put") as put:
            self.hear(state, 0.6)
            self.settle(state)
        put.assert_not_called()

    def test_the_store_write_never_holds_up_the_lan_thread(self):
        state = self.boot()
        writing, release = threading.Event(), threading.Event()
        real_put = state.store.put

        def slow_put(key, values):
            writing.set()
            release.wait(5)
            return real_put(key, values)

        with mock.patch.object(state.store, "put", side_effect=slow_put):
            self.hear(state, 0.4)
            writer = threading.Thread(target=bopos.flush_master, args=(state,))
            writer.start()
            self.assertTrue(writing.wait(5))
            started = time.monotonic()
            self.hear(state, 0.45)
            self.assertLess(time.monotonic() - started, 0.2)
            release.set()
            writer.join(5)
            self.settle(state)
        self.assertEqual(self.stored(), [0.45])

    # --- what counts as a master ------------------------------------------------

    def test_an_out_of_range_master_is_held_clipped_as_the_engine_plays_it(self):
        state = self.boot()
        for value, held in ((1.5, 1.0), (-1.0, 0.0), (0.5, 0.5)):
            with self.subTest(value=value):
                self.hear(state, value)
                self.assertEqual(state.master, held)
        for value in (float("nan"), float("inf"), "half"):
            with self.subTest(value=value):
                self.hear(state, value)
                self.assertEqual(state.master, 0.5)
        self.settle(state)
        self.assertEqual(self.stored(), [0.5])

    def test_a_master_for_another_seat_is_not_held(self):
        state = self.boot()
        state.id = 3
        self.hear(state, 0.1, selector="4")
        self.assertIsNone(state.master)
        self.assertTrue(self.hear(state, 0.1, selector="3"))
        self.assertEqual(state.master, 0.1)

    def test_a_patch_storing_its_own_master_key_doesnt_touch_the_framework_one(self):
        state = self.boot()
        self.hear(state, 0.2)
        self.settle(state)
        with mock.patch.object(bopos, "node_state", state):
            bopos.store_callback(args=["master", 0.05])
        self.assertEqual(self.store().get("master"), [0.05])
        self.assertEqual(self.boot().master, 0.2)


if __name__ == "__main__":
    unittest.main()
