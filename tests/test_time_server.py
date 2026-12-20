"""The dashboard's NTP responder (dashboard/time_server.py), answered over a
real loopback socket on an ephemeral port by a small Python NTP client."""
import asyncio
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT))
import time_server
import workspace


def request(version=4, mode=3, transmit_ns=None, poll=6):
    packet = bytearray(48)
    packet[0] = (version << 3) | mode
    packet[2] = poll & 0xFF
    struct.pack_into("!II", packet, 40, *time_server.ntp_timestamp(
        transmit_ns if transmit_ns is not None else time.time_ns()))
    return bytes(packet)


def stamp(reply, offset):
    return time_server.unix_ns(*struct.unpack_from("!II", reply, offset))


class Client:
    def __init__(self, port):
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(2.0)

    def ask(self, packet):
        self.sock.sendto(packet, ("127.0.0.1", self.port))
        return self.sock.recvfrom(1024)[0]

    def silent(self, packet, wait=0.3):
        self.sock.settimeout(wait)
        self.sock.sendto(packet, ("127.0.0.1", self.port))
        try:
            self.sock.recvfrom(1024)
        except socket.timeout:
            return True
        finally:
            self.sock.settimeout(2.0)
        return False

    def close(self):
        self.sock.close()


class OffsetClock:
    """A served timescale a fixed distance from wall time, to show the
    responder takes both stamps from its clock object."""
    name = "offset"

    def __init__(self, offset_ns):
        self.offset_ns = offset_ns

    def now_ns(self):
        return time.time_ns() + self.offset_ns

    def from_wall_ns(self, wall_ns):
        return wall_ns + self.offset_ns


class ResponderTests(unittest.TestCase):
    def start(self, clock=None):
        responder = time_server.Responder(clock)
        port = responder.start(0, "127.0.0.1")
        self.addCleanup(responder.stop)
        client = Client(port)
        self.addCleanup(client.close)
        return responder, client

    def test_a_client_request_gets_a_server_reply_with_wall_time(self):
        responder, client = self.start()
        t1 = time.time_ns()
        packet = request(version=4, transmit_ns=t1, poll=3)
        reply = client.ask(packet)
        t4 = time.time_ns()
        self.assertEqual(len(reply), 48)
        self.assertEqual(reply[0] & 0x7, 4)                     # mode: server
        self.assertEqual((reply[0] >> 3) & 0x7, 4)              # the client's version
        self.assertEqual(reply[0] >> 6, 0)                      # leap: no warning, synchronised
        # Literals, not the module's constants: these are what make chrony
        # accept the server (review L1). Stratum 16 would mean unsynchronised.
        self.assertEqual(reply[1], 10)                          # stratum
        self.assertEqual(struct.unpack_from("!b", reply, 2)[0], 3)   # poll echoed
        self.assertEqual(struct.unpack_from("!b", reply, 3)[0], -20)  # precision, 2**-20 s
        self.assertEqual(struct.unpack_from("!I", reply, 4)[0], 0)    # root delay
        self.assertEqual(struct.unpack_from("!I", reply, 8)[0], 64)   # root dispersion, ~1 ms in 16.16
        self.assertEqual(reply[12:16], bytes((127, 127, 1, 1)))       # refid, a local clock
        self.assertEqual(reply[24:32], packet[40:48])           # originate = our transmit
        t2, t3 = stamp(reply, 32), stamp(reply, 40)
        self.assertLessEqual(t1 - 1000, t2)
        self.assertLessEqual(t2, t3)
        self.assertLessEqual(t3, t4 + 1000)
        self.assertNotEqual(stamp(reply, 16), 0)                # a reference time, so clients accept it
        self.assertEqual(responder.replies, 1)

    def test_version_three_clients_get_a_version_three_reply(self):
        _, client = self.start()
        reply = client.ask(request(version=3))
        self.assertEqual((reply[0] >> 3) & 0x7, 3)

    def test_other_modes_short_packets_and_bad_versions_get_no_reply(self):
        responder, client = self.start()
        for packet in (request(mode=1), request(mode=4), request(mode=6), request(mode=7),
                       request(version=0), request(version=5), request(version=7), b"\x23" * 20):
            with self.subTest(first=packet[0], length=len(packet)):
                self.assertTrue(client.silent(packet))
        # still serving afterwards
        self.assertEqual(client.ask(request())[0] & 0x7, 4)
        self.assertEqual(responder.replies, 1)

    def test_the_receive_stamp_comes_from_the_kernel(self):
        responder, client = self.start()
        if time_server.SO_TIMESTAMP is None:
            self.skipTest("no SO_TIMESTAMP on this platform")
        self.assertTrue(responder.kernel_stamps)
        # Hold the serving thread back from reading the datagram for 200 ms
        # after it arrives: a stamp taken on read would be 200 ms late, the
        # kernel's isn't.
        real = responder.answer

        def late(sock):
            time.sleep(0.2)
            return real(sock)
        with mock.patch.object(responder, "answer", late):
            t1 = time.time_ns()
            reply = client.ask(request(transmit_ns=t1))
        t2, t3 = stamp(reply, 32), stamp(reply, 40)
        self.assertLess(t2 - t1, 100_000_000)
        self.assertGreater(t3 - t2, 150_000_000)

    def test_both_stamps_come_from_the_clock_object(self):
        offset = 3_600 * 1_000_000_000
        _, client = self.start(OffsetClock(offset))
        t1 = time.time_ns()
        reply = client.ask(request(transmit_ns=t1))
        for field in (32, 40):
            self.assertAlmostEqual((stamp(reply, field) - t1) / 1e9, 3600, delta=0.5)

    def test_stop_releases_the_port(self):
        responder = time_server.Responder()
        port = responder.start(0, "127.0.0.1")
        responder.stop()
        self.assertFalse(responder.running)
        again = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            again.bind(("127.0.0.1", port))
        finally:
            again.close()


class TimestampTests(unittest.TestCase):
    def test_ntp_timestamps_round_trip_to_within_a_nanosecond(self):
        for value in (0, 1_766_000_000_123_456_789, 1_000_000_000_999_999_999):
            self.assertLessEqual(abs(time_server.unix_ns(*time_server.ntp_timestamp(value)) - value), 1)

    def test_the_unix_epoch_is_ntp_second_2208988800(self):
        self.assertEqual(time_server.ntp_timestamp(0), (2208988800, 0))

    def test_kernel_receive_stamp_reads_a_timeval(self):
        data = time_server.TIMEVAL.pack(1_766_000_000, 250_000) + b"\0" * 4
        ancillary = [(socket.SOL_SOCKET, time_server.SCM_TIMESTAMP, data)]
        if time_server.SCM_TIMESTAMP is None:
            self.skipTest("no SO_TIMESTAMP on this platform")
        self.assertEqual(time_server.kernel_receive_ns(ancillary), 1_766_000_000_250_000_000)
        self.assertIsNone(time_server.kernel_receive_ns([]))


class SettingsTests(unittest.TestCase):
    def test_defaults_are_serving_off_on_port_123_with_smooth_clock_on(self):
        self.assertEqual(time_server.settings_from({}), {"serve": False, "port": 123, "smooth": True})

    def test_malformed_entries_fall_back_to_defaults(self):
        for stored in ("on", {"serve": "yes", "port": 0, "smooth": "no"}, {"serve": 1, "port": 70000},
                       {"port": True, "smooth": 0}, {"port": 12.5}):
            with self.subTest(stored=stored):
                self.assertEqual(time_server.settings_from({"time_server": stored}),
                                 {"serve": False, "port": 123, "smooth": True})
        self.assertEqual(time_server.settings_from(
            {"time_server": {"serve": True, "port": 11123, "smooth": False}}),
            {"serve": True, "port": 11123, "smooth": False})

    def test_serving_off_binds_nothing(self):
        server = time_server.TimeServer({"serve": False, "port": 123})
        with mock.patch.object(time_server.socket, "socket") as made:
            server.apply()
        made.assert_not_called()
        self.assertEqual(server.snapshot()["status"], "off")

    def test_a_port_that_cannot_be_bound_is_reported_not_raised(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        holder.bind(("127.0.0.1", 0))
        self.addCleanup(holder.close)
        port = holder.getsockname()[1]
        server = time_server.TimeServer({"serve": True, "port": port}, host="127.0.0.1")
        self.addCleanup(server.close)
        server.apply()
        snapshot = server.snapshot()
        self.assertEqual(snapshot["status"], "error")
        self.assertTrue(snapshot["serve"])
        self.assertIn(f"UDP port {port}", snapshot["error"])
        self.assertIn("Another program is using it", snapshot["error"])
        holder.close()
        server.apply()
        self.assertEqual(server.snapshot()["status"], "serving")
        self.assertIsNone(server.snapshot()["error"])


class FakeClocks:
    """Wall and monotonic clocks that move only when told."""

    def __init__(self):
        self.mono_ns, self.wall_ns = 10**12, 1_766_000_000 * 10**9
        self.drift_ppb = 0
        self.mono_reads = self.wall_reads = 0

    def mono(self):
        self.mono_reads += 1
        return self.mono_ns

    def wall(self):
        self.wall_reads += 1
        return self.wall_ns

    def advance(self, ns):
        self.mono_ns += ns
        self.wall_ns += ns + ns * self.drift_ppb // 10**9


class SmoothClockTests(unittest.TestCase):
    def setUp(self):
        self.clocks = FakeClocks()
        self.clock = time_server.SmoothClock(wall=self.clocks.wall, mono=self.clocks.mono)

    def run_for(self, seconds, step_ns=10**9):
        """Tick once a second; return the served rate of each second, in ppb
        over nominal, and check no update moves the served time."""
        rates, previous = [], self.clock.now_ns()
        for _ in range(seconds):
            before = self.clock.now_ns()
            self.clock.update()
            self.assertEqual(self.clock.now_ns(), before, "an update stepped the served time")
            self.clocks.advance(step_ns)
            now = self.clock.now_ns()
            rates.append((now - previous - step_ns) * 10**9 // step_ns)
            previous = now
        return rates

    def test_it_starts_at_wall_time(self):
        self.assertEqual(self.clock.now_ns(), self.clocks.wall_ns)
        self.assertEqual(self.clock.gap_ns(), 0)

    def test_a_wall_step_ahead_is_absorbed_at_no_more_than_500_ppm(self):
        self.clocks.wall_ns += 10**9
        rates = self.run_for(1800)
        self.assertLessEqual(max(rates), 500_000)
        self.assertGreater(min(rates), -1_000_000_000)       # served time always moves forward
        # 1800 s at 500 ppm absorbs 0.9 s of the step and no more.
        self.assertAlmostEqual(self.clock.gap_ns() / 1e6, -100, delta=1)
        rates = self.run_for(600)
        self.assertLess(abs(self.clock.gap_ns()), 200_000)   # within 0.2 ms after about 40 min
        self.assertLessEqual(max(rates), 500_000)

    def test_a_wall_step_back_is_absorbed_at_no_more_than_500_ppm_and_time_keeps_moving_forward(self):
        self.clocks.wall_ns -= 10**9
        rates = self.run_for(2400)
        self.assertGreaterEqual(min(rates), -500_000)
        self.assertLess(abs(self.clock.gap_ns()), 200_000)

    def test_a_steady_rate_difference_is_learned_so_the_gap_closes(self):
        self.clocks.drift_ppb = 20_000                       # wall runs 20 ppm fast
        self.run_for(900)
        self.assertLess(abs(self.clock.gap_ns()), 2_000)
        self.assertAlmostEqual(self.clock.frequency_ppb, 20_000, delta=200)

    def test_a_late_update_never_moves_faster_than_the_cap(self):
        self.clocks.wall_ns += 10**9
        self.clock.update()
        before = self.clock.now_ns()
        self.clocks.advance(60 * 10**9)                      # the loop stalled for a minute
        self.assertLessEqual(self.clock.now_ns() - before - 60 * 10**9, 60 * 500_000)

    def test_a_long_sleep_at_rest_does_not_park_the_clock_off_wall_time(self):
        # Review M1: at rest with a 1 µs gap (clock granularity), the Mac
        # sleeps 8 h: no updates, monotonic keeps counting, and the Mac's own
        # time sync corrects the wall clock by 1.2 ms as it wakes (inside the
        # window where the integral learns). The first update after waking
        # must not wind the integral up and park the clock off wall time.
        self.run_for(120)
        self.clocks.wall_ns += 1_000
        self.clock.update()
        self.clocks.advance(8 * 3600 * 10**9)
        self.clocks.wall_ns += 1_200_000
        self.run_for(2 * 3600)
        self.assertLess(abs(self.clock.gap_ns()), 200_000)
        self.assertLessEqual(abs(self.clock.frequency_ppb), 25_000)

    def test_a_stall_mid_slew_moves_the_clock_only_a_few_seconds_worth(self):
        # Review M2: slewing toward a +1 s wall step, then 8 h with no update.
        # The clock may slew only HOLD (5 s) past the last update, then runs
        # at the monotonic rate: it wakes where it left off, not hours ahead.
        self.clocks.wall_ns += 10**9
        self.run_for(60)
        before = self.clock.gap_ns()
        self.clocks.advance(8 * 3600 * 10**9)
        moved = self.clock.gap_ns() - before
        self.assertGreaterEqual(moved, 0)
        self.assertLessEqual(moved, 5 * 500_000)            # HOLD × the cap, in ns
        self.assertLess(self.clock.gap_ns(), 0)              # still behind, never overshot
        self.run_for(3600)
        self.assertLess(abs(self.clock.gap_ns()), 200_000)

    def test_the_gap_reads_both_clocks_before_computing(self):
        # Review L4: time spent computing the offset must not fall between the
        # monotonic and wall reads, or the gap and every receive stamp carry it.
        real = self.clock.offset_at

        def slow(m):
            self.clocks.advance(20_000)                      # 20 µs of arithmetic
            return real(m)
        with mock.patch.object(self.clock, "offset_at", slow):
            self.assertEqual(self.clock.gap_ns(), 0)
            stamp_ns = self.clocks.wall_ns
            self.assertEqual(self.clock.from_wall_ns(stamp_ns), stamp_ns)

    def test_now_reads_one_clock_and_nothing_else(self):
        self.clocks.mono_reads = self.clocks.wall_reads = 0
        self.clock.now_ns()
        self.assertEqual((self.clocks.mono_reads, self.clocks.wall_reads), (1, 0))

    def test_a_wall_stamp_maps_by_the_current_gap(self):
        self.clocks.wall_ns += 10**9
        self.run_for(10)
        gap = self.clock.gap_ns()
        self.assertLess(gap, -900_000_000)
        stamp = self.clocks.wall_ns - 250_000
        self.assertEqual(self.clock.from_wall_ns(stamp), stamp + gap)

    def test_the_responder_serves_the_smooth_timescale(self):
        # A real smooth clock one second behind wall time, as just after the
        # wall clock stepped ahead: both stamps the client gets are on it.
        clock = time_server.SmoothClock()
        anchor, offset, _ = clock.segment
        clock.segment = (anchor, offset - 10**9, 0)
        responder = time_server.Responder(clock)
        port = responder.start(0, "127.0.0.1")
        self.addCleanup(responder.stop)
        client = Client(port)
        self.addCleanup(client.close)
        t1 = time.time_ns()
        reply = client.ask(request(transmit_ns=t1))
        for field in (32, 40):
            self.assertAlmostEqual((stamp(reply, field) - t1) / 1e9, -1.0, delta=0.05)


class DashboardSettingTests(unittest.TestCase):
    """The ws `set_time_server` handler: saved in the host settings file,
    beside the workspace choice, then applied."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / "bopos.host.json"
        self.settings.write_text(json.dumps({"workspace": "/Volumes/Show/workspace",
                                             "chosen": "2026-12-15"}))
        import ws_handlers
        self.dash = ws_handlers.WSHandlers()
        self.dash.workspace_paths = SimpleNamespace(host_settings=str(self.settings))
        self.dash.time_server = time_server.TimeServer(
            time_server.settings_from(workspace.read_host_settings(str(self.settings))),
            host="127.0.0.1")
        self.addCleanup(self.dash.time_server.close)
        self.dash.time_server_lock = asyncio.Lock()
        self.errors, self.broadcasts = [], []

        async def ws_error(ws, message):
            self.errors.append(message)

        async def broadcast(kind, data=None, **_):
            self.broadcasts.append(kind)
        self.dash.ws_error, self.dash.broadcast = ws_error, broadcast

    def send(self, data):
        handler = self.dash._ws_set_time_server
        asyncio.run(handler("set_time_server", data, None))

    def test_turning_it_on_saves_beside_the_workspace_and_binds(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        self.send({"serve": True, "port": port})
        self.assertEqual(self.errors, [])
        self.assertEqual(json.loads(self.settings.read_text()),
                         {"workspace": "/Volumes/Show/workspace", "chosen": "2026-12-15",
                          "time_server": {"serve": True, "port": port, "smooth": True}})
        self.assertEqual(self.dash.time_server.snapshot()["bound_port"], port)
        client = Client(port)
        self.addCleanup(client.close)
        self.assertEqual(client.ask(request())[0] & 0x7, 4)
        self.send({"serve": False})
        self.assertEqual(self.dash.time_server.snapshot()["status"], "off")
        self.assertEqual(json.loads(self.settings.read_text())["time_server"],
                         {"serve": False, "port": port, "smooth": True})
        self.assertEqual(self.broadcasts, ["state", "state"])

    def test_smooth_clock_switches_the_served_clock_without_rebinding(self):
        server = self.dash.time_server
        self.assertIsInstance(server.responder.clock, time_server.SmoothClock)
        with mock.patch.object(server, "apply") as rebound:
            self.send({"smooth": False})
            self.assertIsInstance(server.responder.clock, time_server.WallClock)
            self.assertIsNone(server.snapshot()["gap_ns"])
            self.send({"smooth": True})
        rebound.assert_not_called()
        self.assertIsInstance(server.responder.clock, time_server.SmoothClock)
        self.assertLess(abs(server.snapshot()["gap_ns"]), 5_000_000)   # a fresh one starts at wall time
        self.assertEqual(json.loads(self.settings.read_text())["time_server"]["smooth"], True)

    def test_the_status_request_answers_the_asking_page_only(self):
        sent = []

        class Page:
            async def send_json(self, message):
                sent.append(message)
        asyncio.run(self.dash._ws_time_server_status("time_server_status", {}, Page()))
        self.assertEqual([message["type"] for message in sent], ["time_server_status"])
        self.assertIn("gap_ns", sent[0]["data"])
        self.assertEqual(self.broadcasts, [])

    def open_gap(self, ns):
        clock = self.dash.time_server.responder.clock
        anchor, offset, rate = clock.segment
        clock.segment = (anchor, offset + ns, rate)
        return clock

    def test_turning_serving_on_starts_the_clock_afresh_at_wall_time(self):
        # Review M3: a wall step while serving was off left the smooth clock
        # 2 s behind; the first client after serving goes on must not get it.
        port = self.free_port()
        self.send({"port": port})
        old = self.open_gap(-2 * 10**9)
        self.send({"serve": True})
        self.assertIsNot(self.dash.time_server.responder.clock, old)
        self.assertLess(abs(self.dash.time_server.snapshot()["gap_ns"]), 5_000_000)

    def test_a_port_change_or_bind_retry_keeps_the_clock_clients_follow(self):
        self.send({"serve": True, "port": self.free_port()})
        followed = self.open_gap(-2 * 10**9)
        self.send({"port": self.free_port()})
        self.assertIs(self.dash.time_server.responder.clock, followed)
        holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        holder.bind(("127.0.0.1", 0))
        self.addCleanup(holder.close)
        self.send({"port": holder.getsockname()[1]})
        self.assertEqual(self.dash.time_server.snapshot()["status"], "error")
        self.send({"port": holder.getsockname()[1]})          # the same choice retries
        self.assertIs(self.dash.time_server.responder.clock, followed)
        self.assertLess(self.dash.time_server.snapshot()["gap_ns"], -1_900_000_000)

    def free_port(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        return port

    def test_two_changes_in_flight_both_survive(self):
        # Review L3: two pages' messages arriving together. Each used to copy
        # the settings before the other's save, so one change vanished.
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        handler = self.dash._ws_set_time_server

        async def both():
            await asyncio.gather(handler("set_time_server", {"serve": True, "port": port}, None),
                                 handler("set_time_server", {"smooth": False}, None))
        asyncio.run(both())
        want = {"serve": True, "port": port, "smooth": False}
        self.assertEqual(self.dash.time_server.settings, want)
        self.assertEqual(json.loads(self.settings.read_text())["time_server"], want)
        self.assertEqual(self.dash.time_server.snapshot()["status"], "serving")

    def test_bad_values_are_refused_and_nothing_is_saved(self):
        before = self.settings.read_text()
        for data in ({"serve": "on"}, {"port": 0}, {"port": 65536}, {"port": "123"}, {"port": True},
                     {"smooth": 1}):
            with self.subTest(data=data):
                self.send(data)
        self.assertEqual(len(self.errors), 6)
        self.assertEqual(self.settings.read_text(), before)
        self.assertEqual(self.dash.time_server.snapshot()["status"], "off")


class DashboardStartTests(unittest.IsolatedAsyncioTestCase):
    """Review L2: the dashboard's own start-up path, with a saved choice to
    serve time, a port another program holds, and the 1 Hz steering task."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.settings = self.root / "bopos.host.json"
        self.dash = None

    async def asyncTearDown(self):
        if self.dash is not None:
            await self.dash.stop()

    def free_udp_port(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        return port

    async def start(self, saved):
        from argparse import Namespace
        import server
        self.settings.write_text(json.dumps({"time_server": saved}))
        root = str(self.root)
        paths = workspace.resolve(data_dir=root, patches_dir=root, assets_dir=root,
                                  host_settings=str(self.settings))
        args = Namespace(data_dir=root, devices_file=None, projects_dir=None,
                         listen_port=0, send_port=self.free_udp_port(), osc_target="127.0.0.1",
                         input_port=0, oscquery_port=0, no_oscquery_mdns=True, stream_port=0,
                         assets_dir=root, patches_dir=root, workspace_paths=paths)
        self.dash = server.Dashboard(args)
        await self.dash.start()
        return self.dash

    async def test_a_saved_choice_to_serve_binds_at_start(self):
        port = self.free_udp_port()
        dash = await self.start({"serve": True, "port": port, "smooth": True})
        self.assertEqual(dash.time_server.snapshot()["status"], "serving")
        client = Client(port)
        self.addCleanup(client.close)
        reply = await asyncio.to_thread(client.ask, request())
        self.assertEqual(reply[0] & 0x7, 4)

    async def test_a_held_port_at_start_leaves_the_dashboard_running(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        holder.bind(("0.0.0.0", 0))
        self.addCleanup(holder.close)
        port = holder.getsockname()[1]
        dash = await self.start({"serve": True, "port": port})
        snapshot = dash.time_server.snapshot()
        self.assertEqual(snapshot["status"], "error")
        self.assertIn(f"UDP port {port}", snapshot["error"])
        self.assertTrue(snapshot["serve"])
        self.assertEqual((await dash.public_state())["time_server"]["status"], "error")

    async def test_serving_off_at_start_binds_nothing(self):
        dash = await self.start({"serve": False, "port": self.free_udp_port()})
        self.assertFalse(dash.time_server.responder.running)

    async def test_start_steers_the_smooth_clock_about_once_a_second(self):
        ticks = []
        with mock.patch.object(time_server, "UPDATE_S", 0.02), \
                mock.patch.object(time_server.TimeServer, "tick", lambda server: ticks.append(1)):
            await self.start({"serve": False})
            await asyncio.sleep(0.3)
        self.assertGreaterEqual(len(ticks), 5)


if __name__ == "__main__":
    unittest.main()
