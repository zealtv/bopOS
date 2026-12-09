#!/usr/bin/env python3
"""A fleet's engine descendants must fit inside the dashboard stop budget."""
import asyncio
import json
import os
from pathlib import Path
import signal
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
from tools import audition
from server import Dashboard


def process_table():
    result = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat="],
                            check=True, capture_output=True, text=True)
    return {int(pid): (int(ppid), int(pgid), state)
            for pid, ppid, pgid, state in
            (line.split() for line in result.stdout.splitlines())}


def standin_supervisor(directory, count):
    """Shell engines fork a watchdog into a separate job/process group."""
    engine_script = directory / "engine.sh"
    engine_script.write_text(
        'set -m\nsleep 60 &\necho "$$ $!" > "$1/$2.pids"\nwait\n')
    (directory / "entry.txt").write_text("stand-in engine")
    manifest = directory / "bopos.patch.json"
    manifest.write_text(json.dumps({"engine": "standin", "entrypoint": "entry.txt"}))
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", 0))
    command = shlex.join(["/bin/bash", str(engine_script), str(directory), "{id}"])
    args = ["--devices", str(count), "--bind", "127.0.0.1", "--cmd-port", "0",
            "--target", "127.0.0.1", "--report-port", str(receiver.getsockname()[1]),
            "--manifest", str(manifest), "--patches-dir", str(directory),
            "--engine-command", command, "--audio-backend", "none",
            "--catchup-secs", "60"]
    if count == 1:
        args.append("--edit")
    # A busy host can take 50 ms to launch pgrep. Make that load repeatable,
    # without allocating an audio engine or slowing a single process snapshot.
    run = subprocess.run
    def loaded_run(command, *args, **kwargs):
        started = time.monotonic()
        result = run(command, *args, **kwargs)
        if command[0] == "pgrep":
            time.sleep(max(0, .05 - (time.monotonic() - started)))
        return result
    try:
        with patch.object(subprocess, "run", loaded_run):
            audition.main(args)
    finally:
        receiver.close()


class AuditionShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def check_shutdown(self, count, mode):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            process = subprocess.Popen(
                [sys.executable, __file__, "--standin-supervisor", temporary, str(count)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            owned = set()
            try:
                deadline = time.monotonic() + 4
                while True:
                    files = list(directory.glob("*.pids"))
                    owned = {int(pid) for path in files for pid in path.read_text().split()}
                    if len(owned) == count * 2:
                        break
                    self.assertIsNone(process.poll(), "stand-in supervisor died at startup")
                    self.assertLess(time.monotonic(), deadline, "stand-in startup timed out")
                    await asyncio.sleep(.01)
                table = process_table()
                for path in files:
                    engine, child = map(int, path.read_text().split())
                    self.assertEqual(table[child][0], engine)
                    self.assertNotEqual(table[child][1], table[engine][1])

                dashboard = object.__new__(Dashboard)
                dashboard.supervisor_generation = 0
                dashboard.sim_process = process
                dashboard.state = SimpleNamespace(
                    devices={}, data={"supervisor": {"mode": mode},
                                      "simulation": {"active": True},
                                      "editor": {"active": True}})
                dashboard.editor_input = {}
                dashboard.restore_live_state = Mock()
                started = time.monotonic()
                if mode == "simulate":
                    await dashboard.stop_simulation()
                else:
                    await dashboard.stop_edit()
                elapsed = time.monotonic() - started
                table = process_table()
                survivors = {pid for pid in owned if pid in table and
                             not table[pid][2].startswith("Z")}
                print(f"{mode}: {count} engines + {count} watchdogs; "
                      f"stop={elapsed:.3f}s rc={process.returncode} survivors={len(survivors)}")
                self.assertEqual(survivors, set(), "engines survived leaving audition")
                self.assertEqual(process.returncode, 0, "dashboard killed shutdown early")
                self.assertLess(elapsed, 4.5)
                self.assertEqual(dashboard.supervisor_mode, "off")
            finally:
                # Capture partial startup too, before the supervisor can exit.
                table = process_table()
                pending = {process.pid} if process.poll() is None else set()
                while pending:
                    children = {pid for pid, (parent, _group, _state) in table.items()
                                if parent in pending and pid not in owned}
                    owned.update(children)
                    pending = children
                # Only these fixture PIDs; never touch an operator's engine.
                for path in directory.glob("*.pids"):
                    owned.update(map(int, path.read_text().split()))
                for pid in owned:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stderr.close()

    async def test_leaving_simulation_and_patch_edit_stops_all_engines(self):
        for count, mode in ((53, "simulate"), (1, "edit")):
            with self.subTest(mode=mode):
                await self.check_shutdown(count, mode)


class FailingSnapshotTests(unittest.TestCase):
    """A failing `ps` must not stop the engines from being signalled."""

    def stop_with_snapshot_failing(self, failure):
        rig = audition.AuditionRig.__new__(audition.AuditionRig)
        rig.args = SimpleNamespace(stop_timeout=0.05)
        rig.sock = Mock()
        nodes = []
        for pid in (4101, 4102):
            process = Mock(pid=pid)
            process.poll.return_value = None
            process.wait.side_effect = [subprocess.TimeoutExpired("engine", 0), 0]
            nodes.append(SimpleNamespace(process=process, param_generator=None))
        rig.nodes = nodes
        signals = []
        failing = subprocess.CalledProcessError(1, "ps") if failure == "exit" else OSError("no ps")
        with patch.object(subprocess, "run", side_effect=failing), \
                patch.object(audition.os, "killpg", lambda pid, sig: signals.append((pid, sig))):
            rig.stop()
        return signals, rig

    def test_failed_ps_still_terminates_then_kills_each_engine_group(self):
        for failure in ("exit", "oserror"):
            with self.subTest(failure):
                signals, rig = self.stop_with_snapshot_failing(failure)
                self.assertEqual(signals, [(4101, signal.SIGTERM), (4102, signal.SIGTERM),
                                           (4101, signal.SIGKILL), (4102, signal.SIGKILL)])
                rig.sock.close.assert_called_once()

    def test_unparsable_ps_lines_are_skipped_and_permission_errors_do_not_abort(self):
        listing = subprocess.CompletedProcess([], 0, stdout="10 1 S\nodd line\n11 10 Z\n12 10 S\n")
        with patch.object(subprocess, "run", return_value=listing):
            self.assertEqual(audition.AuditionRig._process_parents(), {10: 1, 12: 10})
        rig = audition.AuditionRig.__new__(audition.AuditionRig)
        rig.args = SimpleNamespace(stop_timeout=0.05)
        rig.sock = Mock()
        process = Mock(pid=4201)
        process.poll.return_value = None
        process.wait.return_value = 0
        rig.nodes = [SimpleNamespace(process=process, param_generator=None)]
        with patch.object(audition.AuditionRig, "_process_parents", return_value={}), \
                patch.object(audition.os, "killpg", side_effect=PermissionError):
            rig.stop()
        rig.sock.close.assert_called_once()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--standin-supervisor":
        standin_supervisor(Path(sys.argv[2]), int(sys.argv[3]))
    else:
        unittest.main()
