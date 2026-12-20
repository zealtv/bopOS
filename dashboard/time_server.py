"""The dashboard's time server: answers NTP client requests so nodes' chrony
can follow the dashboard host's clock on a network with no internet.

Off by default. With serving off nothing binds. When on, one UDP socket on
every interface (UDP 123 unless Settings names another port) answers NTP
mode 3 (client) requests with a mode 4 (server) reply; every other mode is
ignored, so the responder never amplifies or answers control queries.

Timestamps (RFC 5905 §7.3):

- receive: the kernel's arrival time for the datagram (`SO_TIMESTAMP`
  ancillary data from `recvmsg`), so time the packet spent queued before
  Python read it doesn't count; if the kernel gives none, the time recvmsg
  returned.
- transmit: read from the clock after the rest of the reply is packed, then
  written into the last eight bytes just before `sendto`.

The responder asks a clock object for the time it serves: `now_ns()` for
the transmit stamp, `from_wall_ns()` to carry the kernel's wall-clock receive
stamp onto the served timescale. `WallClock` serves the Mac's wall clock
unchanged; `SmoothClock` (Settings → Smooth clock, on by default) serves a
clock of the dashboard's own that slews toward the wall clock at a bounded
rate and never steps.
"""
import errno
import logging
import select
import socket
import struct
import sys
import threading
import time

LOG = logging.getLogger("bopos.time_server")

DEFAULT_PORT = 123
NTP_EPOCH_OFFSET = 2208988800    # seconds from 1900-01-01 to 1970-01-01
PACKET_SIZE = 48
MODE_CLIENT, MODE_SERVER = 3, 4
# chrony's own `local` reference serves stratum 10 with this refid
# (127.127.1.1): a clock that isn't synchronised to anything upstream but is
# still to be followed. A real upstream source with a lower stratum wins.
STRATUM = 10
REFID = bytes((127, 127, 1, 1))
# log2 seconds: 2**-20 s, about 1 µs, the resolution of the wall clock and of
# the kernel's timeval receive stamp.
PRECISION = -20
ROOT_DELAY = 0
# NTP short format (16.16 seconds): about 1 ms, so a client doesn't take the
# server for better than it is.
ROOT_DISPERSION = 1 << 6

if sys.platform == "darwin":
    SO_TIMESTAMP, SCM_TIMESTAMP = 0x0400, 0x02
elif sys.platform.startswith("linux"):
    SO_TIMESTAMP = SCM_TIMESTAMP = 29
else:
    SO_TIMESTAMP = SCM_TIMESTAMP = None
TIMEVAL = struct.Struct("@qi")     # tv_sec, then tv_usec in the next word
ANCILLARY_SIZE = socket.CMSG_SPACE(16)

_HEADER = struct.Struct("!BBbbII4s")
_TIMESTAMP = struct.Struct("!II")


class WallClock:
    """Serves the host's wall clock unchanged."""

    name = "wall"

    def now_ns(self):
        return time.time_ns()

    def from_wall_ns(self, wall_ns):
        return wall_ns


# Smooth clock. The slew is capped at 500 ppm: 0.87 cents of pitch through a
# resampler that follows it, under the ~5 cent smallest change a listener
# hears, and the same order as the crystal tolerance (tens to ~100 ppm) that
# AOO's drift correction already absorbs between any two devices. A 1 s step
# of the wall clock is then absorbed in about 33 minutes (1 s / 500 ppm).
MAX_SLEW_PPM = 500
# A PI loop steers the rate: TAU seconds of proportional time constant and an
# integral term (4 × TAU: critically damped) that learns any steady rate
# difference between the monotonic base and the wall clock, so the gap goes
# to zero instead of settling at drift × TAU.
TAU_S = 30
INTEGRAL_S = 4 * TAU_S
UPDATE_S = 1.0
# The integral learns from at most this much time per update, and the rate
# it learns stays within a twentieth of the cap (25 ppm: wider than any
# steady wall-vs-monotonic difference seen, inside the window where it
# learns). After a sleep or a stall with no updates, one late update can
# then neither wind the integral up nor park the clock off wall time.
MAX_LEARN_DT_S = 2 * UPDATE_S
MAX_FREQUENCY_FRACTION = 20
# A segment slews for at most this long past its anchor, then runs at the
# monotonic rate until the next update: a stall or a sleep mid-slew moves
# the clock at most HOLD × the rate, not the whole stall's worth.
HOLD_NS = 5_000_000_000
_PPB = 1_000_000_000


def monotonic_ns():
    """The smooth clock's base: CLOCK_MONOTONIC, which never steps and, on
    macOS, keeps counting while the host sleeps (time.monotonic doesn't)."""
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


class SmoothClock:
    """The dashboard's own timescale: monotonic time plus an offset that
    slews toward wall time at no more than MAX_SLEW_PPM, so a follower never
    sees a step. Starts at wall time.

    The offset is one linear segment, (anchor, offset at anchor, rate in
    ppb), replaced whole by `update()` at the point where the old one ends,
    so the served time is continuous across updates. `now_ns()` reads one
    clock and that tuple: it sits between the transmit stamp and `sendto`."""

    name = "smooth"

    def __init__(self, wall=time.time_ns, mono=monotonic_ns, max_ppm=MAX_SLEW_PPM,
                 tau_s=TAU_S, integral_s=INTEGRAL_S):
        self.wall, self.mono = wall, mono
        self.max_ppb = max_ppm * 1000
        self.tau_s, self.integral_s = tau_s, integral_s
        self.frequency_ppb = 0.0
        self.last_update = None
        m = mono()
        self.segment = (m, wall() - m, 0)

    def now_ns(self):
        m = self.mono()
        anchor, offset, rate = self.segment
        return m + offset + min(m - anchor, HOLD_NS) * rate // _PPB

    def offset_at(self, m):
        anchor, offset, rate = self.segment
        return offset + min(m - anchor, HOLD_NS) * rate // _PPB

    def from_wall_ns(self, wall_ns):
        """A wall-clock instant (the kernel's receive stamp) on this timescale."""
        return wall_ns + self.gap_ns()

    def gap_ns(self):
        """Served time minus wall time, now: negative when the smooth clock is behind.
        The two clocks are read back to back, before any arithmetic, so the
        time spent computing doesn't land between them as a bias."""
        m = self.mono()
        w = self.wall()
        return m + self.offset_at(m) - w

    def update(self):
        """Steer toward wall time from here on; call about once a second."""
        m, w = self.mono(), self.wall()
        offset = self.offset_at(m)
        error = (w - m) - offset           # ns the served clock is behind wall time
        dt = 0.0 if self.last_update is None else min((m - self.last_update) / _PPB, MAX_LEARN_DT_S)
        self.last_update = m
        proportional = error / self.tau_s  # ns per s, which is ppb
        if abs(proportional) < self.max_ppb / 10:
            # Learn only near lock, so absorbing a big step at the full rate
            # doesn't wind up the integral and overshoot afterwards.
            self.frequency_ppb += error * dt / (self.tau_s * self.integral_s)
            limit = self.max_ppb / MAX_FREQUENCY_FRACTION
            self.frequency_ppb = max(-limit, min(limit, self.frequency_ppb))
        rate = proportional + self.frequency_ppb
        rate = int(max(-self.max_ppb, min(self.max_ppb, rate)))
        self.segment = (m, offset, rate)
        return rate


def ntp_timestamp(unix_ns):
    """Unix nanoseconds as an NTP 64-bit timestamp (era 0), as (seconds, fraction)."""
    seconds, nanoseconds = divmod(unix_ns, 1_000_000_000)
    return (seconds + NTP_EPOCH_OFFSET) & 0xFFFFFFFF, (nanoseconds << 32) // 1_000_000_000


def unix_ns(seconds, fraction):
    """An NTP 64-bit timestamp (era 0) as Unix nanoseconds."""
    return (seconds - NTP_EPOCH_OFFSET) * 1_000_000_000 + (fraction * 1_000_000_000 >> 32)


def kernel_receive_ns(ancillary):
    """The SO_TIMESTAMP arrival time in `recvmsg` ancillary data, in Unix ns, or None."""
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == SCM_TIMESTAMP and len(data) >= TIMEVAL.size:
            seconds, microseconds = TIMEVAL.unpack_from(data)
            return seconds * 1_000_000_000 + microseconds * 1_000
    return None


def reply_for(request, receive_ns, reference_ns):
    """The reply to one request, transmit timestamp still zero, or None to ignore it.

    Answers mode 3 only, in the client's version (1–4), echoing its poll and
    carrying its transmit timestamp back as the originate timestamp."""
    if len(request) < PACKET_SIZE:
        return None
    first = request[0]
    version, mode = (first >> 3) & 0x7, first & 0x7
    if mode != MODE_CLIENT or not 1 <= version <= 4:
        return None
    poll = struct.unpack_from("!b", request, 2)[0]
    reply = bytearray(PACKET_SIZE)
    _HEADER.pack_into(reply, 0, (0 << 6) | (version << 3) | MODE_SERVER, STRATUM, poll,
                      PRECISION, ROOT_DELAY, ROOT_DISPERSION, REFID)
    _TIMESTAMP.pack_into(reply, 16, *ntp_timestamp(reference_ns))
    reply[24:32] = request[40:48]
    _TIMESTAMP.pack_into(reply, 32, *ntp_timestamp(receive_ns))
    return reply


class Responder:
    """One NTP socket, answered on its own thread so a busy event loop can't
    delay a reply between its transmit stamp and the send."""

    def __init__(self, clock=None):
        self.clock = clock or WallClock()
        self.sock = None
        self.thread = None
        self.wake = None
        self.port = None
        self.kernel_stamps = False
        self.replies = 0
        self.last_reply_at = None

    @property
    def running(self):
        return self.sock is not None

    def start(self, port, host="0.0.0.0"):
        """Bind and start answering. Raises OSError when the port can't be bound."""
        if self.running:
            raise RuntimeError("the time server is already running")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((host, port))
            self.kernel_stamps = enable_kernel_stamps(sock)
        except BaseException:
            sock.close()
            raise
        wake_read, wake_write = socket.socketpair()
        self.sock, self.wake = sock, (wake_read, wake_write)
        self.port = sock.getsockname()[1]
        self.replies, self.last_reply_at = 0, None
        self.thread = threading.Thread(target=self._serve, args=(sock, wake_read),
                                       name="bopos-time-server", daemon=True)
        self.thread.start()
        LOG.info("Serving time on UDP %s (%s receive stamps)", self.port,
                 "kernel" if self.kernel_stamps else "user-space")
        return self.port

    def stop(self):
        if not self.running:
            return
        sock, (wake_read, wake_write), thread = self.sock, self.wake, self.thread
        self.sock = self.wake = self.thread = None
        try:
            wake_write.send(b"\0")
        except OSError:
            pass
        thread.join(timeout=2.0)
        for item in (sock, wake_read, wake_write):
            item.close()
        LOG.info("Stopped serving time on UDP %s", self.port)

    def _serve(self, sock, wake):
        while True:
            try:
                ready, _, _ = select.select((sock, wake), (), ())
            except (OSError, ValueError):
                return
            if wake in ready:
                return
            try:
                self.answer(sock)
            except OSError as error:
                # A send to an unreachable client, or an ICMP error surfacing
                # on the socket: drop that one request and keep serving.
                LOG.debug("time request dropped: %s", error)
            except Exception:
                LOG.exception("time request failed")

    def answer(self, sock):
        request, ancillary, _flags, client = sock.recvmsg(PACKET_SIZE + 512, ANCILLARY_SIZE)
        wall_ns = kernel_receive_ns(ancillary)
        if wall_ns is None:
            wall_ns = time.time_ns()
        clock = self.clock
        receive_ns = clock.from_wall_ns(wall_ns)
        reply = reply_for(request, receive_ns, receive_ns)
        if reply is None:
            return False
        _TIMESTAMP.pack_into(reply, 40, *ntp_timestamp(clock.now_ns()))
        sock.sendto(reply, client)
        self.replies += 1
        self.last_reply_at = time.time()
        return True


def enable_kernel_stamps(sock):
    """Ask the kernel to stamp each datagram's arrival; False where it can't."""
    if SO_TIMESTAMP is None:
        return False
    try:
        sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMP, 1)
    except OSError:
        return False
    return True


# Settings, kept under "time_server" in the host settings file (workspace.py).
SETTINGS_KEY = "time_server"
# Serving starts off (nothing binds); Smooth clock starts on, so that when an
# operator turns serving on, nodes follow a clock that never steps
# (Bob, 2026-12-20).
DEFAULTS = {"serve": False, "port": DEFAULT_PORT, "smooth": True}


def valid_port(value):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535


def settings_from(document):
    """The time-server settings in a host settings document; defaults for
    anything missing or malformed, so a bad entry never stops the dashboard."""
    stored = document.get(SETTINGS_KEY) if isinstance(document, dict) else None
    stored = stored if isinstance(stored, dict) else {}
    settings = dict(DEFAULTS)
    if isinstance(stored.get("serve"), bool):
        settings["serve"] = stored["serve"]
    if valid_port(stored.get("port")):
        settings["port"] = stored["port"]
    if isinstance(stored.get("smooth"), bool):
        settings["smooth"] = stored["smooth"]
    return settings


class TimeServer:
    """The setting and the responder together: what Settings shows and changes."""

    def __init__(self, settings, host="0.0.0.0", smooth_clock=SmoothClock):
        self.settings = {**DEFAULTS, **settings}
        self.make_smooth = smooth_clock
        self.responder = Responder(self.chosen_clock())
        self.host = host
        self.error = None

    def chosen_clock(self):
        """A fresh smooth clock (it starts at wall time) or the wall clock."""
        return self.make_smooth() if self.settings["smooth"] else WallClock()

    def apply_clock(self):
        """Serve the clock the settings choose. Turning Smooth clock off serves
        wall time from the next reply, a step of whatever the gap was; turning
        it on starts a smooth clock at wall time, so no step."""
        if self.settings["smooth"] != isinstance(self.responder.clock, SmoothClock):
            self.responder.clock = self.chosen_clock()

    def renew_clock(self):
        """Start the served clock afresh at wall time. For serving turning on:
        no client follows yet, so a gap built up while off (a wall step the
        smooth clock was still absorbing) needn't be served."""
        self.responder.clock = self.chosen_clock()

    def tick(self):
        """Steer the smooth clock; the dashboard calls this every UPDATE_S."""
        clock = self.responder.clock
        if isinstance(clock, SmoothClock):
            clock.update()

    def apply(self):
        """Bind or release to match the settings. A port that can't be bound
        leaves serving on in the settings and says why in `error`."""
        self.responder.stop()
        self.error = None
        if not self.settings["serve"]:
            return
        try:
            self.responder.start(self.settings["port"], self.host)
        except (OSError, OverflowError) as error:
            reason = getattr(error, "strerror", None) or str(error)
            self.error = (f"Could not listen on UDP port {self.settings['port']}: {reason}. "
                          + port_hint(self.settings["port"], error))
            LOG.error("Time server: %s", self.error)

    def close(self):
        self.responder.stop()

    def snapshot(self):
        responder = self.responder
        status = "serving" if responder.running else ("error" if self.error else "off")
        return {"serve": self.settings["serve"], "port": self.settings["port"],
                "status": status, "error": self.error,
                "bound_port": responder.port if responder.running else None,
                "kernel_stamps": responder.kernel_stamps if responder.running else None,
                "replies": responder.replies if responder.running else 0,
                "last_reply_at": responder.last_reply_at if responder.running else None,
                "clock": responder.clock.name, "smooth": self.settings["smooth"],
                "gap_ns": responder.clock.gap_ns() if isinstance(responder.clock, SmoothClock) else None}


def port_hint(port, error):
    code = getattr(error, "errno", None)
    if code == errno.EADDRINUSE:
        return "Another program is using it; choose another port or stop that program."
    if code == errno.EACCES:
        return "This user may not bind it; choose a port above 1023."
    return ""
